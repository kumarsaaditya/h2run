"""Retrieve declared outputs from a finished Hoffman2 run."""

from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import subprocess
import tarfile
from tempfile import TemporaryDirectory
from uuid import uuid4

from .metadata import read_runtime
from .metrics import read_metrics
from .status import job_status
from .submission import SubmissionError, run_directory, ssh_command


_FINISHED = {
    "BOOT_FAIL", "CANCELLED", "COMPLETED", "DEADLINE", "FAILED",
    "NODE_FAIL", "OUT_OF_MEMORY", "TIMEOUT",
}
_OUTPUT_MARKER = b"\nH2RUN_OUTPUTS_V1\n"

_DOWNLOAD = """\
set -eu
cd "$HOME/.h2run/runs/$1/source"
shift
root=$(pwd -P)
for file do
    if [ ! -f "$file" ] || [ "$(realpath -- "$file")" != "$root/$file" ]; then
        printf 'Output must be a regular file inside the staged run: %s\n' "$file" >&2
        exit 1
    fi
done
printf '\nH2RUN_OUTPUTS_V1\n'
tar -cf - -- "$@"
"""


def collection_succeeded(collection: dict) -> bool:
    return collection["state"] == "COMPLETED" and collection["exit_code"] in (None, "0:0")


def output_paths(outputs: list[str]) -> list[str]:
    paths = []
    for output in outputs:
        path = PurePosixPath(output)
        if not path.parts or path.is_absolute() or ".." in path.parts or any(
            character in output for character in "\x00\r\n"
        ):
            raise SubmissionError(f"Use a file path relative to the staged run: {output!r}")
        paths.append(path.as_posix())
    return list(dict.fromkeys(paths))


def _download_archive(run_id: str, paths: list[str], archive: Path) -> None:
    with archive.open("wb") as stream:
        result = subprocess.run(
            ssh_command(_DOWNLOAD, run_id, *paths),
            stdin=subprocess.DEVNULL,
            stdout=stream,
            stderr=subprocess.PIPE,
        )
    if result.returncode:
        detail = result.stderr.decode(errors="replace").strip()
        raise SubmissionError(detail or f"Output transfer exited with status {result.returncode}.")


def _save_files(archive: Path, files: Path, paths: list[str]) -> list[dict]:
    recorded = {}
    expected = set(paths)
    try:
        with archive.open("rb") as stream:
            marker = stream.read(65_536).find(_OUTPUT_MARKER)
            if marker == -1:
                raise SubmissionError("The remote output stream was missing its archive marker.")
            stream.seek(marker + len(_OUTPUT_MARKER))
            with tarfile.open(fileobj=stream, mode="r:") as contents:
                for member in contents:
                    name = member.name
                    if name not in expected or name in recorded or not member.isfile():
                        raise SubmissionError(f"Unexpected entry in the output archive: {name!r}")
                    target = files / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    digest = sha256()
                    with contents.extractfile(member) as source, target.open("xb") as output:
                        for chunk in iter(lambda: source.read(1024 * 1024), b""):
                            digest.update(chunk)
                            output.write(chunk)
                    recorded[name] = {
                        "path": name, "size_bytes": member.size, "sha256": digest.hexdigest(),
                    }
    except (tarfile.TarError, EOFError) as error:
        raise SubmissionError("The remote output archive could not be read.") from error

    if expected != recorded.keys():
        missing = ", ".join(sorted(expected - recorded.keys()))
        raise SubmissionError(f"Output archive omitted requested files: {missing}")
    return [recorded[name] for name in paths]


def collect_outputs(
    run_id: str, outputs: list[str], *, metrics: str | None = None, runtime: str | None = None,
) -> Path:
    """Download a set of run outputs and publish a collection receipt."""
    metrics_path = output_paths([metrics])[0] if metrics is not None else None
    runtime_path = output_paths([runtime])[0] if runtime is not None else None
    paths = output_paths(outputs)
    for metadata_path in (metrics_path, runtime_path):
        if metadata_path is not None and metadata_path not in paths:
            paths.append(metadata_path)
    status = job_status(run_id)
    if status.job_id is None or status.state.split(maxsplit=1)[0] not in _FINISHED:
        raise SubmissionError(
            f"Run {run_id} is {status.state}. Collect outputs after Slurm reports a finished state."
        )
    if not paths:
        paths = [f"slurm-{status.job_id}.out"]

    collections = run_directory(run_id) / "collections"
    collections.mkdir(exist_ok=True, mode=0o700)
    collection_id = uuid4().hex
    published = collections / collection_id
    with TemporaryDirectory(prefix=".collect-", dir=collections) as directory:
        temporary = Path(directory)
        archive = temporary / "outputs.tar"
        _download_archive(run_id, paths, archive)
        collection = temporary / "collection"
        files = collection / "files"
        artifacts = _save_files(archive, files, paths)
        values = read_metrics(files / metrics_path) if metrics_path is not None else {}
        receipt = {
            "schema_version": 1,
            "collection_id": collection_id,
            "run_id": run_id,
            "slurm_job_id": status.job_id,
            "state": status.state,
            "exit_code": status.exit_code,
            "collected_at": datetime.now(timezone.utc).isoformat(),
            "artifacts": artifacts,
            "metrics": values,
            "metrics_path": metrics_path,
        }
        if runtime_path is not None:
            receipt["runtime"] = read_runtime(files / runtime_path)
            receipt["runtime_path"] = runtime_path
        (collection / "collection.json").write_text(
            json.dumps(receipt, indent=2) + "\n", encoding="utf-8",
        )
        collection.rename(published)

    return published / "collection.json"
