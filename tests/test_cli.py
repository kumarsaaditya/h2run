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

    def run_cli(self, *args, env=None):
        return subprocess.run(
            [sys.executable, "-B", "-m", "h2run", *map(str, args)],
            cwd=self.repo,
            env={**os.environ, "PYTHONPATH": str(SOURCE), **(env or {})},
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
        env, local_runs, remote = self.fake_cluster()
        result = self.run_cli("submit", self.job, "--account", "pi_example", "--dry-run", env=env)
        self.assertFalse(local_runs.exists())
        self.assertFalse((remote / "ssh.log").exists())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(self.git("rev-parse", "HEAD"), result.stdout)
        self.assertIn(hashlib.sha256(self.script).hexdigest(), result.stdout)
        self.assertIn("sbatch --parsable --account=pi_example --job-name=h2run-RUN_ID ./job.slurm", result.stdout)
        self.assertEqual(self.git("status", "--porcelain"), "")

    def fake_cluster(self, mode="normal"):
        local_home = self.root / "laptop"
        remote_home = self.root / "hoffman2"
        local_home.mkdir()
        remote_home.mkdir()
        binaries = self.root / "bin"
        binaries.mkdir()
        programs = {
            "ssh": """
import os
from pathlib import Path
import subprocess
import sys

assert sys.argv[1] == "hoffman2" and len(sys.argv) == 3
command = sys.argv[2]
env = {**os.environ, "HOME": os.environ["TEST_REMOTE_HOME"]}
with (Path(env["HOME"]) / "ssh.log").open("a", encoding="utf-8") as log:
    step = "status" if "squeue" in command else "stage" if "sha256sum" in command else "submit"
    print(step, file=log)
if "sha256sum" in command and os.environ["TEST_MODE"] == "corrupt":
    sys.exit(subprocess.run(["sh", "-c", command], input=b"corrupt", env=env).returncode)
if "submission-attempt" in command and os.environ["TEST_MODE"] == "disconnect":
    subprocess.run(["sh", "-c", command], stdout=subprocess.DEVNULL, env=env, check=True)
    sys.exit(255)
print("Hoffman2 login banner", flush=True)
sys.exit(subprocess.run(["sh", "-c", command], env=env).returncode)
""",
            "sha256sum": """
from hashlib import sha256
from pathlib import Path
import sys

assert sys.argv[1:] == ["-c", "-"]
digest, filename = sys.stdin.read().split()
if sha256(Path(filename).read_bytes()).hexdigest() != digest:
    sys.exit("checksum mismatch")
""",
            "sbatch": """
import json
import os
from pathlib import Path
import sys

log = Path(os.environ["HOME"]) / "sbatch.json"
with log.open("x", encoding="utf-8") as output:
    json.dump({"argv": sys.argv[1:], "cwd": os.getcwd()}, output)
print("12345;testcluster")
""",
        }
        scheduler = """
import os
from pathlib import Path
import sys

command = Path(sys.argv[0]).name.upper()
assert "--local" in sys.argv and "--noheader" in sys.argv
assert any(arg.startswith("--user=") for arg in sys.argv)
if command == "SACCT":
    assert "--parsable2" in sys.argv and "--allocations" in sys.argv
    assert any(arg.startswith("--starttime=") for arg in sys.argv)
output = os.environ.get("TEST_" + command, "")
if output == "unavailable":
    sys.exit(command + " unavailable")
print(output)
"""
        programs["squeue"] = programs["sacct"] = scheduler
        for name, code in programs.items():
            program = binaries / name
            program.write_text("#!/usr/bin/env python3\n" + code, encoding="utf-8")
            program.chmod(0o700)

        env = {
            "HOME": str(local_home),
            "PATH": str(binaries) + os.pathsep + os.environ["PATH"],
            "TEST_REMOTE_HOME": str(remote_home),
            "TEST_MODE": mode,
        }
        return env, local_home / ".h2run" / "runs", remote_home

    def test_submit_stages_and_records_the_job_id(self):
        env, local_runs, remote = self.fake_cluster()
        result = self.run_cli("submit", self.job, "--account", "pi_example", env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        run, = local_runs.iterdir()
        record = json.loads((run / "submission.json").read_text())
        remote_run = remote / ".h2run" / "runs" / run.name
        called = json.loads((remote / "sbatch.json").read_text())
        self.assertIn(run.name, result.stdout)
        self.assertIn("12345", result.stdout)
        self.assertEqual(record["state"], "submitted")
        self.assertEqual(record["slurm_job_id"], "12345")
        self.assertEqual(record["slurm_cluster"], "testcluster")
        self.assertEqual(Path(called["cwd"]), (remote_run / "source").resolve())
        self.assertEqual(called["argv"], [
            "--parsable", "--account=pi_example", f"--job-name=h2run-{run.name}", "./job.slurm",
        ])
        self.assertEqual((remote_run / "source/job.slurm").read_bytes(), self.script)
        self.assertEqual((remote_run / "job-id").read_text().strip(), "12345;testcluster")
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_corrupt_archive_stops_before_sbatch(self):
        env, local_runs, remote = self.fake_cluster(mode="corrupt")
        result = self.run_cli("submit", self.job, "--account", "pi_example", env=env)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("checksum mismatch", result.stderr)
        run, = local_runs.iterdir()
        self.assertEqual(json.loads((run / "submission.json").read_text())["state"], "staging_failed")
        self.assertFalse((remote / "sbatch.json").exists())

    def interrupt_submission(self):
        env, local_runs, remote = self.fake_cluster(mode="disconnect")
        result = self.run_cli("submit", self.job, "--account", "pi_example", env=env)
        self.assertNotEqual(result.returncode, 0)
        run, = local_runs.iterdir()
        self.assertIn(run.name, result.stderr)
        self.assertIn("unknown", result.stderr)
        record = json.loads((run / "submission.json").read_text())
        self.assertEqual(record["state"], "submission_unknown")
        self.assertNotIn("slurm_job_id", record)
        self.assertEqual((remote / "ssh.log").read_text().splitlines(), ["stage", "submit"])
        remote_run = remote / ".h2run" / "runs" / run.name
        self.assertEqual((remote_run / "job-id").read_text().strip(), "12345;testcluster")
        return env, run, remote_run

    def test_status_recovers_a_lost_submission_acknowledgment(self):
        env, run, _ = self.interrupt_submission()
        env["TEST_SQUEUE"] = f"12345|h2run-{run.name}|RUNNING"
        result = self.run_cli("status", run.name, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("12345", result.stdout)
        self.assertIn("RUNNING", result.stdout)
        record = json.loads((run / "submission.json").read_text())
        self.assertEqual(record["state"], "submitted")
        self.assertEqual(record["slurm_job_id"], "12345")

    def test_status_reads_queue_and_accounting(self):
        env, local_runs, _ = self.fake_cluster()
        submit = self.run_cli("submit", self.job, "--account", "pi_example", env=env)
        self.assertEqual(submit.returncode, 0, submit.stderr)
        run, = local_runs.iterdir()
        name = f"h2run-{run.name}"
        env["TEST_SQUEUE"] = f"12345|{name}|RUNNING"
        env["TEST_SACCT"] = f"12345|{name}|PENDING|testcluster"
        result = self.run_cli("status", run.name, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("12345", result.stdout)
        self.assertIn("RUNNING", result.stdout)

        env["TEST_SQUEUE"] = ""
        env["TEST_SACCT"] = f"12345|{name}|COMPLETED|testcluster"
        result = self.run_cli("status", run.name, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("COMPLETED", result.stdout)

    def test_status_recovers_a_unique_scheduler_match(self):
        env, run, remote_run = self.interrupt_submission()
        (remote_run / "job-id").unlink()
        env["TEST_SQUEUE"] = "98765|unrelated|RUNNING"
        env["TEST_SACCT"] = f"12345|h2run-{run.name}|COMPLETED|testcluster"

        result = self.run_cli("status", run.name, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("COMPLETED", result.stdout)
        record = json.loads((run / "submission.json").read_text())
        self.assertEqual(record["state"], "submitted")
        self.assertEqual(record["slurm_job_id"], "12345")
        self.assertEqual(record["slurm_cluster"], "testcluster")

    def test_status_preserves_an_unresolved_submission(self):
        env, run, remote_run = self.interrupt_submission()
        (remote_run / "job-id").unlink()
        name = f"h2run-{run.name}"
        for queue, accounting, detail in (
            ("", "", "No matching Slurm job yet"),
            (f"12345|{name}|RUNNING", f"99999|{name}|COMPLETED|testcluster", "Multiple matching"),
            (f"12345|{name}|RUNNING", "unavailable", "lookup was incomplete"),
        ):
            with self.subTest(queue=queue, accounting=accounting):
                env.update(TEST_SQUEUE=queue, TEST_SACCT=accounting)
                result = self.run_cli("status", run.name, env=env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("SUBMISSION_UNKNOWN", result.stdout)
                self.assertIn(detail, result.stdout)
                record = json.loads((run / "submission.json").read_text())
                self.assertEqual(record["state"], "submission_unknown")
                self.assertNotIn("slurm_job_id", record)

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
