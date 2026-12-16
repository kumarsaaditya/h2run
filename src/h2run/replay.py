"""Verify and replay an exported run on Hoffman2."""

from collections import deque
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import shutil
import tarfile
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile
from zlib import error as CompressionError

from .bundle import BundleError, load_run_receipt, read_bundle_receipt, source_receipt
from .controlled import ReplayPlan, apply_replay_plan
from .inputs import check_input_mapping
from .snapshot import stream_sha256
from .submission import allocate_run_directory, is_run_id, run_directory, submit_snapshot


def _check_link(name: str, links: dict[str, str]) -> None:
    resolved = list(PurePosixPath(name).parent.parts)
    pending = deque(PurePosixPath(links[name]).parts)
    traversed = 1
    while pending:
        part = pending.popleft()
        if part == "..":
            if not resolved:
                raise BundleError(f"Source archive link escapes its directory: {name!r}")
            resolved.pop()
            continue

        target = links.get("/".join([*resolved, part]))
        if target is None:
            resolved.append(part)
            continue

        # Linux limits a path lookup to 40 symbolic link traversals.
        traversed += 1
        if traversed > 40:
            raise BundleError(f"Source archive link cannot be resolved: {name!r}")
        pending.extendleft(reversed(PurePosixPath(target).parts))


def _verify_source(archive: Path, receipt: dict, *, preview_script: bool = False) -> bytes:
    with archive.open("rb") as stream:
        if stream_sha256(stream) != receipt["source_sha256"]:
            raise BundleError("The bundled source archive failed SHA-256 verification.")

    try:
        with tarfile.open(archive, mode="r:gz") as contents:
            members = {}
            links = {}
            for member in contents:
                name = member.name
                path = PurePosixPath(name)
                if (
                    not path.parts or path.is_absolute() or ".." in path.parts
                    or path.as_posix() != name or "\x00" in name or name in members
                    or member.type not in (tarfile.REGTYPE, tarfile.AREGTYPE, tarfile.DIRTYPE, tarfile.SYMTYPE)
                    or (member.mode & 0o7000)
                    or member.pax_headers.keys() - {"comment", "path", "linkpath", "hdrcharset", "mtime"}
                ):
                    raise BundleError(f"Unsafe entry in the source archive: {name!r}")
                members[name] = member
                if member.issym():
                    target = member.linkname
                    if not target or PurePosixPath(target).is_absolute() or "\x00" in target:
                        raise BundleError(f"Unsafe link in the source archive: {name!r}")
                    links[name] = target

            if contents.pax_headers.get("comment") != receipt["git_commit"]:
                raise BundleError("The source archive Git revision differs from the receipt.")
            for name in members:
                for parent in PurePosixPath(name).parents:
                    ancestor = members.get(parent.as_posix())
                    if ancestor is not None and not ancestor.isdir():
                        raise BundleError(f"Source archive entry has a non-directory parent: {name!r}")
            for name in links:
                _check_link(name, links)

            script = members.get(receipt["job_script"])
            if script is None or not script.isfile():
                raise BundleError("The receipt job script must be a regular file in the source archive.")
            with contents.extractfile(script) as source:
                if preview_script:
                    script_data = source.read()
                    digest = sha256(script_data).hexdigest()
                else:
                    script_data = b""
                    digest = stream_sha256(source)
            if digest != receipt["job_script_sha256"]:
                raise BundleError("The bundled job script failed SHA-256 verification.")
            return script_data
    except (tarfile.TarError, EOFError, CompressionError) as error:
        raise BundleError("The bundled source archive could not be read.") from error


@dataclass(frozen=True)
class PreparedReplay:
    parent_run_id: str
    receipt: dict
    parameters: dict[str, str]
    parameter_change: dict | None
    input_sha256: dict[str, str]


def _copy_snapshot(reference: str, archive: Path) -> dict:
    if is_run_id(reference):
        receipt = load_run_receipt(reference)
        shutil.copyfile(run_directory(reference) / "source.tar.gz", archive)
        return receipt

    try:
        with ZipFile(reference) as bundle:
            receipt = read_bundle_receipt(bundle)
            with bundle.open("source.tar.gz") as source, archive.open("xb") as output:
                shutil.copyfileobj(source, output, length=1024 * 1024)
    except (BadZipFile, ValueError, RuntimeError, CompressionError) as error:
        raise BundleError("The run bundle could not be read.") from error
    return receipt


def prepare_replay(
    reference: str, destination: Path, *, plan: ReplayPlan | None = None,
    input_paths: dict[str, str] | None = None,
) -> PreparedReplay:
    """Prepare a verified copy of the archived snapshot and choose its parameters."""
    destination.mkdir(mode=0o700)
    archive = destination / "source.tar.gz"
    run = _copy_snapshot(reference, archive)
    input_sha256 = run.get("input_sha256", {})
    check_input_mapping(input_paths or {}, input_sha256)
    receipt = source_receipt(run)
    _verify_source(archive, receipt)

    parameters = run["parameters"]
    change = None
    if plan is not None:
        parameters, change = apply_replay_plan(plan, run)

    (destination / "receipt.json").write_text(
        json.dumps(receipt, indent=2) + "\n", encoding="utf-8",
    )
    return PreparedReplay(run["run_id"], receipt, parameters, change, input_sha256)


def read_archived_script(reference: str) -> bytes:
    """Return the verified job script from a saved run or bundle."""
    with TemporaryDirectory(prefix="h2run-inspect-") as directory:
        archive = Path(directory) / "source.tar.gz"
        receipt = _copy_snapshot(reference, archive)
        return _verify_source(archive, receipt, preview_script=True)


def replay_job(
    reference: str, account: str, *, plan: ReplayPlan | None = None,
    input_paths: dict[str, str] | None = None,
) -> tuple[str, str]:
    """Submit a verified source snapshot under the recipient's account."""
    directory = allocate_run_directory()
    with TemporaryDirectory(prefix=".h2run-replay-", dir=directory.parent) as temporary:
        staged = Path(temporary) / "snapshot"
        prepared = prepare_replay(reference, staged, plan=plan, input_paths=input_paths)
        staged.rename(directory)
    return submit_snapshot(
        directory, account, parent_run_id=prepared.parent_run_id,
        parameters=prepared.parameters, parameter_change=prepared.parameter_change,
        input_paths=input_paths, expected_inputs=prepared.input_sha256,
    )
