import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest


SOURCE = Path(__file__).resolve().parents[1] / "src"


class SnapshotCliTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.job = self.repo / "job.slurm"
        self.script = b"#!/bin/sh\necho hello\n"
        self.job.write_bytes(self.script)
        self.git("init", "--quiet")
        self.git("add", "job.slurm")
        self.git(
            "-c", "user.name=h2run test", "-c", "user.email=test@example.invalid",
            "-c", "commit.gpgSign=false", "commit", "--quiet", "-m", "Initial job",
        )
        self.output = self.root / "snapshot"

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args], text=True).strip()

    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, "-B", "-m", "h2run", *map(str, args)],
            cwd=self.repo,
            env={**os.environ, "PYTHONPATH": str(SOURCE)},
            capture_output=True,
            text=True,
        )

    def test_help_and_version(self):
        help_result = self.run_cli("--help")
        self.assertEqual(help_result.returncode, 0, help_result.stderr)
        self.assertIn("snapshot", help_result.stdout)
        version = self.run_cli("--version")
        self.assertEqual(version.returncode, 0, version.stderr)
        self.assertRegex(version.stdout, r"^h2run \d+\.\d+\.\d+")

    def test_snapshot_records_committed_source_and_hashes(self):
        result = self.run_cli("snapshot", self.job, "--out", self.output)
        self.assertEqual(result.returncode, 0, result.stderr)
        archive = self.output / "source.tar.gz"
        receipt = json.loads((self.output / "receipt.json").read_text(encoding="utf-8"))
        self.assertEqual(receipt["schema_version"], 1)
        self.assertEqual(receipt["git_commit"], self.git("rev-parse", "HEAD"))
        self.assertEqual(receipt["job_script"], "job.slurm")
        self.assertEqual(receipt["source_sha256"], hashlib.sha256(archive.read_bytes()).hexdigest())
        self.assertEqual(receipt["job_script_sha256"], hashlib.sha256(self.script).hexdigest())
        with tarfile.open(archive) as source:
            with source.extractfile("job.slurm") as job:
                self.assertEqual(job.read(), self.script)

    def test_submit_dry_run_previews_the_committed_job(self):
        result = self.run_cli("submit", self.job, "--account", "pi_example", "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(self.git("rev-parse", "HEAD"), result.stdout)
        self.assertIn(hashlib.sha256(self.script).hexdigest(), result.stdout)
        self.assertIn("sbatch --parsable --account=pi_example ./job.slurm", result.stdout)
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_submit_requires_dry_run(self):
        result = self.run_cli("submit", self.job, "--account", "pi_example")
        self.assertEqual(result.returncode, 2)
        self.assertIn("--dry-run", result.stderr)

    def test_dirty_tree_does_not_publish_a_snapshot(self):
        self.job.write_text("#!/bin/sh\necho changed\n", encoding="utf-8")
        result = self.run_cli("snapshot", self.job, "--out", self.output)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("dirty", result.stderr)
        self.assertFalse(self.output.exists())

    def test_refuses_to_replace_an_existing_output(self):
        self.output.mkdir()
        marker = self.output / "marker"
        marker.write_text("keep", encoding="utf-8")
        result = self.run_cli("snapshot", self.job, "--out", self.output)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(list(self.output.iterdir()), [marker])
