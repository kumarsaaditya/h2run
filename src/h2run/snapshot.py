"""Create a local snapshot from an immutable Git revision."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import tarfile
from tempfile import TemporaryDirectory
from typing import BinaryIO


class SnapshotError(Exception):
    """A snapshot could not be created."""


def _git(directory: Path, *args: str) -> bytes:
    try:
        return subprocess.run(
            ["git", "-C", str(directory), "--no-optional-locks", "--literal-pathspecs", *args],
            check=True,
            capture_output=True,
        ).stdout
    except FileNotFoundError as error:
        raise SnapshotError("Git is required to create a source snapshot.") from error
    except subprocess.CalledProcessError as error:
        detail = os.fsdecode(error.stderr).strip()
        raise SnapshotError(detail or f"git {args[0]} failed.") from error


def stream_sha256(source: BinaryIO) -> str:
    digest = hashlib.sha256()
    for chunk in iter(lambda: source.read(1024 * 1024), b""):
        digest.update(chunk)
    return digest.hexdigest()


def script_sha256(archive: BinaryIO, script: str) -> str:
    try:
        with tarfile.open(fileobj=archive, mode="r:gz") as contents:
            member = contents.getmember(script)
            if not member.isfile():
                raise SnapshotError(f"Job script must be a regular file: {script}")
            with contents.extractfile(member) as job_script:
                return stream_sha256(job_script)
    except KeyError as error:
        raise SnapshotError(f"Job script is missing from the source archive: {script}") from error
    except (tarfile.TarError, EOFError) as error:
        raise SnapshotError("The source archive could not be read.") from error


def create_snapshot(job_script: Path, output: Path) -> Path:
    """Write a source archive and its receipt to a new directory."""
    directory = Path.cwd()
    repository = _git(directory, "rev-parse", "--show-toplevel")
    root = Path(os.fsdecode(repository.removesuffix(b"\n"))).resolve()
    script_path = job_script.parent.resolve() / job_script.name
    try:
        script = script_path.relative_to(root).as_posix()
    except ValueError as error:
        raise SnapshotError("Job script must be inside the Git repository.") from error

    try:
        commit = _git(root, "rev-parse", "--verify", "HEAD^{commit}").decode("ascii").strip()
    except SnapshotError as error:
        raise SnapshotError("Create a Git commit before taking a snapshot.") from error

    changes = _git(
        root, "status", "--porcelain=v1", "--untracked-files=normal",
        "--ignore-submodules=none",
    )
    if changes:
        raise SnapshotError("The Git working tree is dirty. Commit your changes before snapshotting.")

    output = Path(os.path.abspath(output))
    if output.exists() or output.is_symlink():
        raise SnapshotError(f"Output already exists: {output}")

    with TemporaryDirectory(prefix=".h2run-", dir=output.parent) as staging:
        staged = Path(staging)
        archive = staged / "source.tar.gz"
        _git(root, "archive", "--format=tar.gz", f"--output={archive}", commit)

        with archive.open("rb") as content:
            source_sha256 = stream_sha256(content)
            content.seek(0)
            job_script_sha256 = script_sha256(content, script)
        receipt = {
            "schema_version": 1,
            "git_commit": commit,
            "job_script": script,
            "source_sha256": source_sha256,
            "job_script_sha256": job_script_sha256,
        }
        receipt_file = staged / "receipt.json"
        receipt_file.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")

        output.mkdir(mode=0o700)
        published_archive = None
        try:
            published_archive = archive.replace(output / archive.name)
            receipt_file.replace(output / receipt_file.name)
        except OSError:
            if published_archive is not None:
                published_archive.unlink()
            output.rmdir()
            raise

    return output / receipt_file.name
