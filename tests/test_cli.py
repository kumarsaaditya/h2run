import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from zipfile import ZipFile

import h2run


REPOSITORY = Path(__file__).resolve().parents[1]
PACKAGE_ROOT = Path(h2run.__file__).resolve().parents[1]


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

    def run_cli(self, *args, env=None, cwd=None):
        return subprocess.run(
            [sys.executable, "-B", "-m", "h2run", *map(str, args)],
            cwd=self.repo if cwd is None else cwd,
            env={**os.environ, "PYTHONPATH": str(PACKAGE_ROOT), **(env or {})},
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
        result = self.run_cli(
            "submit", self.job, "--account", "pi_example", "--param", "SEED=42", "--dry-run", env=env,
        )
        self.assertIn('"SEED": "42"', result.stdout)
        self.assertFalse(local_runs.exists())
        self.assertFalse((remote / "ssh.log").exists())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(self.git("rev-parse", "HEAD"), result.stdout)
        self.assertIn(hashlib.sha256(self.script).hexdigest(), result.stdout)
        self.assertIn("sbatch --parsable --account=pi_example --job-name=h2run-RUN_ID ./job.slurm", result.stdout)
        self.assertEqual(self.git("status", "--porcelain"), "")

        result = self.run_cli(
            "submit", self.job, "--account", "pi_example", "--param", "SEED=42", "--dry-run", "--json", env=env,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        plan = json.loads(result.stdout)
        self.assertTrue(plan["dry_run"])
        self.assertNotIn("run_id", plan)
        self.assertEqual(plan["parameters"], {"SEED": "42"})
        self.assertEqual(plan["slurm_command"], [
            "sbatch", "--parsable", "--account=pi_example", "--job-name=h2run-RUN_ID", "./job.slurm",
        ])
        self.assertFalse(local_runs.exists())
        self.assertFalse((remote / "ssh.log").exists())

    def fake_cluster(self, mode="normal", *, label=""):
        root = self.root / label
        root.mkdir(exist_ok=True)
        local_home = root / "laptop"
        remote_home = root / "hoffman2"
        local_home.mkdir()
        remote_home.mkdir()
        binaries = root / "bin"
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
    print("collect" if "H2RUN_OUTPUTS_V1" in command else step, file=log)
if "sha256sum" in command and os.environ["TEST_MODE"] == "corrupt":
    sys.exit(subprocess.run(["sh", "-c", command], input=b"corrupt", env=env).returncode)
if "H2RUN_OUTPUTS_V1" in command and os.environ["TEST_MODE"] == "drop-collection":
    sys.stdout.buffer.write(b"\\nH2RUN_OUTPUTS_V1\\npartial")
    sys.exit(255)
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

if not sys.argv[1:]:
    print(sha256(sys.stdin.buffer.read()).hexdigest() + "  -")
    sys.exit(0)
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
if os.environ["TEST_MODE"] == "lost-job-id":
    # The scheduler accepted the job but the remote shell never received its ID.
    sys.exit(255)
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
        result = self.run_cli("submit", self.job, "--account", "pi_example", "--json", env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        run, = local_runs.iterdir()
        record = json.loads((run / "submission.json").read_text())
        remote_run = remote / ".h2run" / "runs" / run.name
        called = json.loads((remote / "sbatch.json").read_text())
        self.assertEqual(json.loads(result.stdout), {
            "schema_version": 1, "dry_run": False, "run_id": run.name, "slurm_job_id": "12345",
        })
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

    def test_submit_validates_parameter_declarations_before_ssh(self):
        env, local_runs, remote = self.fake_cluster()
        cases = [
            (("--param", "SEED"), "NAME=VALUE"),
            (("--param", "bad key=7"), "NAME=VALUE"),
            (("--param", "SEED=7", "--param", "SEED=8"), "more than once"),
        ]
        for options, message in cases:
            with self.subTest(options=options):
                result = self.run_cli("submit", self.job, "--account", "pi_example", *options, env=env)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)
                self.assertFalse(local_runs.exists())
                self.assertFalse((remote / "ssh.log").exists())

    def test_replay_verifies_remapped_inputs_before_sbatch(self):
        env, local_runs, remote = self.fake_cluster()
        original = remote / "training split.json"
        original.write_bytes(b"version 1")
        metadata = remote / "metadata.json"
        metadata.write_bytes(b"{}")
        digests = {
            "TRAINING": hashlib.sha256(original.read_bytes()).hexdigest(),
            "META": hashlib.sha256(metadata.read_bytes()).hexdigest(),
        }
        result = self.run_cli(
            "submit", self.job, "--account", "pi_example",
            "--input", f"TRAINING={original}", "--input", f"META={metadata}", env=env,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        before, = local_runs.iterdir()
        record = json.loads((before / "submission.json").read_text())
        self.assertEqual(record["input_sha256"], digests)
        manifest = remote / ".h2run/runs" / before.name / "inputs.json"
        self.assertEqual(json.loads(manifest.read_text()), {"TRAINING": str(original), "META": str(metadata)})
        bundle = self.export_for_replay(env, before)
        with ZipFile(bundle) as exported:
            receipt = exported.read("receipt.json")
        self.assertEqual(json.loads(receipt)["input_sha256"], digests)
        self.assertNotIn(str(original).encode(), receipt)

        recipient = self.root / "recipient"
        recipient.mkdir()
        env["TEST_REMOTE_HOME"] = str(recipient)
        mapped = recipient / "copy=$training.json"
        mapped.write_bytes(b"version 2")
        replay = ("replay", bundle, "--account", "pi_recipient", "--input", f"META={metadata}")
        missing = self.run_cli(*replay, env=env)
        self.assertEqual(missing.returncode, 1)
        self.assertIn("missing TRAINING", missing.stderr)
        preview = self.run_cli(*replay, "--input", f"TRAINING={mapped}", "--dry-run", env=env)
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertIn(digests["TRAINING"], preview.stdout)
        json_preview = self.run_cli(*replay, "--input", f"TRAINING={mapped}", "--dry-run", "--json", env=env)
        self.assertEqual(json_preview.returncode, 0, json_preview.stderr)
        plan = json.loads(json_preview.stdout)
        self.assertTrue(plan["dry_run"])
        self.assertEqual(plan["parent_run_id"], before.name)
        self.assertEqual(plan["expected_input_sha256"], digests)
        self.assertEqual(plan["input_paths"], {"TRAINING": str(mapped), "META": str(metadata)})
        self.assertFalse((recipient / "ssh.log").exists())

        mismatch = self.run_cli(*replay, "--input", f"TRAINING={mapped}", "--json", env=env)
        self.assertEqual(mismatch.returncode, 1)
        self.assertEqual(mismatch.stdout, "")
        self.assertIn("SHA-256 mismatch for input TRAINING", mismatch.stderr)
        self.assertFalse((recipient / "sbatch.json").exists())
        rejected, = set(local_runs.iterdir()) - {before}
        rejected_record = json.loads((rejected / "submission.json").read_text())
        self.assertEqual(rejected_record["state"], "staging_failed")
        self.assertIsNone(rejected_record["input_sha256"])

        mapped.write_bytes(original.read_bytes())
        accepted = self.run_cli(*replay, "--input", f"TRAINING={mapped}", "--json", env=env)
        self.assertEqual(accepted.returncode, 0, accepted.stderr)
        after, = set(local_runs.iterdir()) - {before, rejected}
        result = json.loads(accepted.stdout)
        self.assertEqual(result["run_id"], after.name)
        self.assertEqual(result["slurm_job_id"], "12345")
        self.assertFalse(result["dry_run"])
        self.assertEqual((recipient / "ssh.log").read_text().splitlines(), ["stage", "stage", "submit"])
        replay_record = json.loads((after / "submission.json").read_text())
        self.assertEqual(replay_record["input_sha256"], digests)
        self.assertEqual(replay_record["parent_run_id"], before.name)
        manifest = recipient / ".h2run/runs" / after.name / "inputs.json"
        self.assertEqual(json.loads(manifest.read_text()), {"TRAINING": str(mapped), "META": str(metadata)})

        for run, cluster in ((before, remote), (after, recipient)):
            source = cluster / ".h2run/runs" / run.name / "source"
            (source / "result.txt").write_text("same result")
            env["TEST_REMOTE_HOME"] = str(cluster)
            env["TEST_SACCT"] = f"12345|h2run-{run.name}|COMPLETED|testcluster|0:0"
            if run == after:
                waited = self.run_cli("wait", result["run_id"], "--timeout", "10", env=env)
                self.assertEqual(waited.returncode, 0, waited.stderr)
            collected = self.run_cli("collect", run.name, "--output", "result.txt", env=env)
            self.assertEqual(collected.returncode, 0, collected.stderr)

        bundle = self.root / "collected-inputs.h2run"
        exported = self.run_cli("export", before.name, "--out", bundle, env=env)
        self.assertEqual(exported.returncode, 0, exported.stderr)
        ssh_log = recipient / "ssh.log"
        calls = ssh_log.read_text()
        verified = self.run_cli(
            "verify", bundle, after.name, "--output", "result.txt",
            "--input", "TRAINING", "--input", "META", "--json", env=env,
        )
        self.assertEqual(verified.returncode, 0, verified.stderr)
        report = json.loads(verified.stdout)
        self.assertTrue(report["verified"])
        self.assertEqual([check["candidate"] for check in report["checks"] if check["kind"] == "input"], [
            digests["TRAINING"], digests["META"],
        ])
        criteria = self.root / "inputs-criteria.json"
        criteria.write_text(json.dumps({
            "schema_version": 1, "outputs": ["result.txt"], "inputs": ["TRAINING", "META"],
        }))
        from_file = self.run_cli("verify", bundle, after.name, "--criteria", criteria, "--json", env=env)
        self.assertEqual(from_file.returncode, 0, from_file.stderr)
        self.assertEqual(json.loads(from_file.stdout)["checks"], report["checks"])
        history = self.run_cli("runs", "--json", env=env)
        self.assertEqual(history.returncode, 0, history.stderr)
        rows = json.loads(history.stdout)["runs"]
        self.assertEqual([row["run_id"] for row in rows], [after.name, rejected.name, before.name])
        self.assertEqual(rows[0]["parent_run_id"], before.name)
        self.assertEqual(rows[0]["collection"]["state"], "COMPLETED")
        self.assertEqual(rows[1]["submission_state"], "staging_failed")
        self.assertIsNone(rows[1]["slurm_job_id"])
        self.assertIsNone(rows[1]["collection"])
        text_history = self.run_cli("runs", env=env)
        self.assertEqual(text_history.returncode, 0, text_history.stderr)
        self.assertIn(f"replay of {before.name}", text_history.stdout)
        self.assertIn("last collected state COMPLETED", text_history.stdout)
        lineage = self.run_cli("lineage", after.name, "--json", env=env)
        self.assertEqual(lineage.returncode, 0, lineage.stderr)
        chain = json.loads(lineage.stdout)
        self.assertEqual([row["run_id"] for row in chain["runs"]], [after.name, before.name])
        self.assertIsNone(chain["missing_parent_run_id"])
        self.assertEqual(ssh_log.read_text(), calls)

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

    def test_delayed_accounting_recovers_after_disconnect_without_duplicate_submission(self):
        env, local_runs, remote = self.fake_cluster(mode="lost-job-id")
        submit = self.run_cli("submit", self.job, "--account", "pi_example", env=env)
        self.assertNotEqual(submit.returncode, 0)
        run, = local_runs.iterdir()
        self.assertIn(run.name, submit.stderr)
        staged = remote / ".h2run" / "runs" / run.name
        self.assertTrue((remote / "sbatch.json").is_file())
        self.assertFalse((staged / "job-id").exists())

        # A fresh CLI process sees neither a queued job nor an accounting record yet.
        lookup = self.run_cli("status", run.name, env=env)
        self.assertIn("SUBMISSION_UNKNOWN", lookup.stdout)
        self.assertNotIn("slurm_job_id", json.loads((run / "submission.json").read_text()))

        env["TEST_SACCT"] = f"12345|h2run-{run.name}|COMPLETED|testcluster|0:0"
        waited = self.run_cli("wait", run.name, "--timeout", "10", env=env)
        self.assertEqual(waited.returncode, 0, waited.stderr)
        (staged / "source" / "slurm-12345.out").write_text("finished")
        collected = self.run_cli("collect", run.name, env=env)
        self.assertEqual(collected.returncode, 0, collected.stderr)
        self.assertEqual((Path(collected.stdout.strip()).parent / "files/slurm-12345.out").read_text(), "finished")
        record = json.loads((run / "submission.json").read_text())
        self.assertEqual((record["state"], record["slurm_job_id"]), ("submitted", "12345"))
        self.assertEqual((remote / "ssh.log").read_text().splitlines(), [
            "stage", "submit", "status", "status", "status", "collect",
        ])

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

    def test_runs_reports_unreadable_records_and_keeps_other_runs_visible(self):
        env, local_runs, remote = self.fake_cluster()
        empty = self.run_cli("runs", "--json", env=env)
        self.assertEqual(empty.returncode, 0, empty.stderr)
        self.assertEqual(json.loads(empty.stdout), {"schema_version": 1, "runs": [], "unreadable_runs": []})
        self.assertFalse(local_runs.exists())
        self.assertFalse((remote / "ssh.log").exists())

        submitted = self.run_cli("submit", self.job, "--account", "pi_example", "--json", env=env)
        self.assertEqual(submitted.returncode, 0, submitted.stderr)
        submitted_run_id = json.loads(submitted.stdout)["run_id"]
        damaged = local_runs / ("a" * 32)
        damaged.mkdir()
        (damaged / "submission.json").write_text("{")
        (local_runs / ("b" * 32)).mkdir()

        calls = (remote / "ssh.log").read_text()
        result = self.run_cli("runs", "--json", env=env)
        self.assertEqual(result.returncode, 1, result.stderr)
        history = json.loads(result.stdout)
        self.assertEqual([row["run_id"] for row in history["runs"]], [submitted_run_id])
        self.assertEqual([row["run_id"] for row in history["unreadable_runs"]], [damaged.name])
        self.assertEqual((remote / "ssh.log").read_text(), calls)

    def test_wait_returns_the_scheduler_outcome_without_submitting_again(self):
        env, run, remote_run = self.interrupt_submission()
        env["TEST_SACCT"] = f"12345|h2run-{run.name}|COMPLETED|testcluster|0:0"
        completed = self.run_cli("wait", run.name, "--timeout", "10", env=env)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("COMPLETED", completed.stdout)
        self.assertIn("0:0", completed.stdout)
        record = json.loads((run / "submission.json").read_text())
        self.assertEqual(record["slurm_job_id"], "12345")

        env["TEST_SACCT"] = f"12345|h2run-{run.name}|CANCELLED by 1000|testcluster|0:15"
        cancelled = self.run_cli("wait", run.name, env=env)
        self.assertEqual(cancelled.returncode, 1, cancelled.stderr)
        self.assertIn("CANCELLED by 1000", cancelled.stdout)
        self.assertEqual((remote_run.parents[2] / "ssh.log").read_text().splitlines(), [
            "stage", "submit", "status", "status",
        ])

    def test_collect_copies_selected_outputs_and_records_checksums(self):
        env, run, source = self.completed_run()
        expected = {"results/smoke data.json": b'{"score": 1}\n', "slurm-12345.out": b"\x00\xff output\r\n"}
        for name, data in expected.items():
            path = source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)

        result = self.run_cli(
            "collect", run.name, "--output", "results/smoke data.json",
            "--output", "slurm-12345.out", env=env,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        manifest = Path(result.stdout.strip())
        receipt = json.loads(manifest.read_text())
        self.assertEqual(receipt["run_id"], run.name)
        self.assertEqual(receipt["state"], "COMPLETED")
        self.assertEqual(receipt["exit_code"], "0:0")
        for artifact in receipt["artifacts"]:
            name = artifact["path"]
            data = expected[name]
            self.assertEqual((manifest.parent / "files" / name).read_bytes(), data)
            self.assertEqual(artifact["size_bytes"], len(data))
            self.assertEqual(artifact["sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual(len(receipt["artifacts"]), len(expected))

        result = self.run_cli("collect", run.name, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        default = Path(result.stdout.strip())
        self.assertNotEqual(default, manifest)
        self.assertEqual(json.loads(default.read_text())["artifacts"][0]["path"], "slurm-12345.out")

    def test_collect_validates_metrics_and_compares_measurements_offline(self):
        env, run, source = self.completed_run()
        output = source / "measurements.json"
        for document in (
            '{"metrics":{"accuracy":true}}',
            '{"metrics":{"accuracy":NaN}}',
            '{"metrics":{"accuracy":1e999}}',
            '{"metrics":{"accuracy":0.5,"accuracy":0.75}}',
        ):
            with self.subTest(document=document):
                output.write_text(document)
                result = self.run_cli("collect", run.name, "--metrics", output.name, env=env)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(list((run / "collections").iterdir()), [])

        output.write_text('{"metrics":{"eval/accuracy~holdout":0.75},"notes":"raw output"}')
        result = self.run_cli("collect", run.name, "--output", output.name, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        before = self.export_for_replay(env, run)

        result = self.run_cli(
            "collect", run.name, "--output", output.name, "--metrics", output.name, env=env,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        collection = json.loads(Path(result.stdout.strip()).read_text())
        self.assertEqual(collection["metrics_path"], output.name)
        self.assertEqual(collection["metrics"], {"eval/accuracy~holdout": 0.75})
        self.assertEqual([artifact["path"] for artifact in collection["artifacts"]], [output.name])
        result = self.run_cli("diff", before, run.name, "--json", env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["changes"], [{
            "path": "/collection/metrics/eval~1accuracy~0holdout", "before": None, "after": 0.75,
        }])

        exported = self.root / "with-metrics.h2run"
        result = self.run_cli("export", run.name, "--out", exported, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        with ZipFile(exported) as bundle:
            self.assertEqual(set(bundle.namelist()), {"receipt.json", "source.tar.gz"})
            receipt = json.loads(bundle.read("receipt.json"))
        self.assertEqual(receipt["collection"]["metrics"], collection["metrics"])
        self.assertEqual(receipt["collection"]["metrics_path"], output.name)

    def test_collect_validates_runtime_and_compares_versions_offline(self):
        env, run, source = self.completed_run()
        runtime = source / "runtime.json"
        result = source / "result.json"
        collect = ("collect", run.name, "--metrics", result.name, "--runtime", runtime.name)
        result.write_text('{"metrics":{"accuracy":0.95}}')
        for invalid in ('{"runtime":{"python":3}}', '{"runtime":{"python":"3.10","python":"3.11"}}'):
            with self.subTest(document=invalid):
                runtime.write_text(invalid)
                outcome = self.run_cli(*collect, env=env)
                self.assertEqual(outcome.returncode, 1)
                self.assertEqual(list((run / "collections").iterdir()), [])

        versions = {"library/name~variant": "1.26"}
        runtime.write_text(json.dumps({"runtime": versions}))
        captured = self.run_cli(*collect, env=env)
        self.assertEqual(captured.returncode, 0, captured.stderr)
        collection = json.loads(Path(captured.stdout.strip()).read_text())
        self.assertEqual(collection["runtime"], versions)
        self.assertEqual(collection["runtime_path"], runtime.name)
        bundle = self.export_for_replay(env, run)
        with ZipFile(bundle) as archived:
            self.assertEqual(json.loads(archived.read("receipt.json"))["collection"]["runtime"], versions)

        runtime.write_text('{"runtime":{"library/name~variant":"2.0"}}')
        changed = self.run_cli(*collect, env=env)
        self.assertEqual(changed.returncode, 0, changed.stderr)
        ssh_log = source.parents[3] / "ssh.log"
        calls = ssh_log.read_text()
        compared = self.run_cli("diff", bundle, run.name, "--json", env=env)
        self.assertEqual(compared.returncode, 0, compared.stderr)
        self.assertIn({
            "path": "/collection/runtime/library~1name~0variant", "before": "1.26", "after": "2.0",
        }, json.loads(compared.stdout)["changes"])
        unchanged = self.run_cli("explain", bundle, run.name, env=env)
        self.assertEqual(unchanged.returncode, 0, unchanged.stderr)
        self.assertIn("The comparable recorded outcomes show no changes.", unchanged.stdout)
        self.assertEqual(ssh_log.read_text(), calls)

        result.write_text('{"metrics":{"accuracy":0.75}}')
        changed = self.run_cli(*collect, env=env)
        self.assertEqual(changed.returncode, 0, changed.stderr)
        calls = ssh_log.read_text()
        path = self.root / "runtime-plan.json"
        explained = self.run_cli("explain", bundle, run.name, "--out", path, env=env)
        self.assertEqual(explained.returncode, 0, explained.stderr)
        self.assertEqual(json.loads(path.read_text())["recommendation"]["kind"], "inspect_runtime_changes")
        self.assertEqual(ssh_log.read_text(), calls)

    def test_collect_waits_for_a_finished_job(self):
        env, run, source = self.completed_run()
        env["TEST_SQUEUE"] = f"12345|h2run-{run.name}|RUNNING"
        result = self.run_cli("collect", run.name, env=env)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("RUNNING", result.stderr)
        self.assertEqual(
            (source.parents[3] / "ssh.log").read_text().splitlines(), ["stage", "submit", "status"],
        )
        self.assertFalse((run / "collections").exists())

    def test_collect_keeps_missing_and_escaping_paths_out_of_receipts(self):
        env, run, source = self.completed_run()
        outside = source.parent / "private.txt"
        outside.write_text("private")
        (source / "link").symlink_to(outside)
        (source / "valid").write_text("valid")
        for path in ("missing", "link", "../private.txt"):
            with self.subTest(path=path):
                result = self.run_cli("collect", run.name, "--output", "valid", "--output", path, env=env)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(path, result.stderr)
                self.assertEqual(list((run / "collections").iterdir()), [])

        (source / "missing").write_text("ready")
        result = self.run_cli("collect", run.name, "--output", "valid", "--output", "missing", env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(list((run / "collections").iterdir())), 1)

    def test_collect_can_retry_after_an_interrupted_transfer(self):
        env, run, source = self.completed_run()
        (source / "slurm-12345.out").write_bytes(b"complete output\n")
        env["TEST_MODE"] = "drop-collection"

        failed = self.run_cli("collect", run.name, env=env)
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("255", failed.stderr)
        self.assertEqual(list((run / "collections").iterdir()), [])

        env["TEST_MODE"] = "normal"
        result = self.run_cli("collect", run.name, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        manifest = Path(result.stdout.strip())
        self.assertEqual((manifest.parent / "files/slurm-12345.out").read_bytes(), b"complete output\n")

    def completed_run(self, *options):
        env, local_runs, remote = self.fake_cluster()
        submit = self.run_cli("submit", self.job, "--account", "pi_example", *options, env=env)
        self.assertEqual(submit.returncode, 0, submit.stderr)
        run, = local_runs.iterdir()
        env["TEST_SACCT"] = f"12345|h2run-{run.name}|COMPLETED|testcluster|0:0"
        source = remote / ".h2run" / "runs" / run.name / "source"
        return env, run, source

    def test_export_includes_the_snapshot_and_latest_collection(self):
        env, run, source = self.completed_run()
        for name, content in (("first.log", b"first output"), ("result.json", b"latest private bytes")):
            (source / name).write_bytes(content)
            result = self.run_cli("collect", run.name, "--output", name, env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
        latest = json.loads(Path(result.stdout.strip()).read_text())
        latest["artifacts"][0]["private_path"] = str(source)
        Path(result.stdout.strip()).write_text(json.dumps(latest))

        ssh_log = source.parents[3] / "ssh.log"
        calls = ssh_log.read_text()
        output = self.root / "smoke.h2run"
        result = self.run_cli("export", run.name, "--out", output, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(ssh_log.read_text(), calls)
        with ZipFile(output) as bundle:
            self.assertEqual(set(bundle.namelist()), {"receipt.json", "source.tar.gz"})
            receipt = json.loads(bundle.read("receipt.json"))
            self.assertEqual(bundle.read("source.tar.gz"), (run / "source.tar.gz").read_bytes())
        self.assertEqual(receipt["schema_version"], 1)
        self.assertEqual(receipt["run_id"], run.name)
        self.assertEqual(receipt["job_script"], "job.slurm")
        self.assertEqual(receipt["submission"]["slurm_job_id"], "12345")
        self.assertNotIn("account", receipt["submission"])
        self.assertNotIn("host", receipt["submission"])
        self.assertEqual(receipt["collection"]["collection_id"], latest["collection_id"])
        self.assertEqual(receipt["collection"]["artifacts"], [{
            "path": "result.json",
            "size_bytes": len(content),
            "sha256": hashlib.sha256(content).hexdigest(),
        }])

    def test_export_without_collection_preserves_an_existing_bundle(self):
        env, run, _ = self.completed_run()
        submission = run / "submission.json"
        legacy = json.loads(submission.read_text())
        del legacy["parameters"]
        submission.write_text(json.dumps(legacy))
        output = self.root / "smoke.h2run"
        result = self.run_cli("export", run.name, "--out", output, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        with ZipFile(output) as bundle:
            receipt = json.loads(bundle.read("receipt.json"))
            archive = bundle.read("source.tar.gz")
        self.assertIsNone(receipt["collection"])
        self.assertEqual(receipt.pop("parameters"), {})
        old_bundle = self.root / "legacy.h2run"
        with ZipFile(old_bundle, "x") as bundle:
            bundle.writestr("receipt.json", json.dumps(receipt))
            bundle.writestr("source.tar.gz", archive)
        preview = self.run_cli("replay", old_bundle, "--account", "pi_example", "--dry-run", env=env)
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertNotIn("Parameters", preview.stdout)
        original = output.read_bytes()

        result = self.run_cli("export", run.name, "--out", output, env=env)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("already exists", result.stderr)
        self.assertEqual(output.read_bytes(), original)

    def test_export_rejects_mismatched_digests_without_publishing_a_bundle(self):
        env, run, _ = self.completed_run()
        archive = run / "source.tar.gz"
        original = archive.read_bytes()
        output = self.root / "smoke.h2run"

        archive.write_bytes(b"changed archive")
        result = self.run_cli("export", run.name, "--out", output, env=env)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("source archive failed SHA-256", result.stderr)
        self.assertFalse(output.exists())

        archive.write_bytes(original)
        receipt = run / "receipt.json"
        data = json.loads(receipt.read_text())
        data["job_script_sha256"] = "0" * 64
        receipt.write_text(json.dumps(data))
        result = self.run_cli("export", run.name, "--out", output, env=env)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("job script failed SHA-256", result.stderr)
        self.assertFalse(output.exists())
        self.assertEqual(list(self.root.glob(".h2run-export-*")), [])

    def test_replay_uses_archived_source_and_the_recipient_account(self):
        config = self.repo / "config"
        config.mkdir()
        (config / "job-link").symlink_to("../job.slurm")
        self.script += b"# nonprinting character: \x1b\n"
        self.job.write_bytes(self.script)
        self.git("add", "config", "job.slurm")
        self.git(
            "-c", "user.name=h2run test", "-c", "user.email=test@example.invalid",
            "-c", "commit.gpgSign=false", "commit", "--quiet", "-m", "Add in-tree link",
        )
        label = "O'Reilly = München"
        parameters = {"SEED": "42", "LABEL": label}
        env, sender, _ = self.completed_run("--param", "SEED=42", "--param", f"LABEL={label}")
        bundle = self.export_for_replay(env, sender)
        self.job.write_bytes(b"changed after export")
        script_preview = self.script.decode().replace("\x1b", r"\x1b")
        local_script = self.run_cli("inspect", sender.name, "--script", env=env)
        self.assertEqual(local_script.returncode, 0, local_script.stderr)
        self.assertEqual(local_script.stdout, script_preview)

        laptop = self.root / "recipient"
        remote = self.root / "recipient-remote"
        laptop.mkdir()
        remote.mkdir()
        env.update(HOME=str(laptop), TEST_REMOTE_HOME=str(remote))
        shared_script = self.run_cli("inspect", bundle, "--script", env=env)
        self.assertEqual(shared_script.returncode, 0, shared_script.stderr)
        self.assertEqual(shared_script.stdout, script_preview)
        args = ("replay", bundle, "--account", "pi_recipient")
        preview = self.run_cli(*args, "--dry-run", env=env)
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertIn(sender.name, preview.stdout)
        self.assertIn("--account=pi_recipient", preview.stdout)
        self.assertIn('"SEED": "42"', preview.stdout)
        self.assertFalse((laptop / ".h2run").exists())
        self.assertFalse((remote / "ssh.log").exists())

        result = self.run_cli(*args, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        run, = (laptop / ".h2run/runs").iterdir()
        self.assertNotEqual(run.name, sender.name)
        self.assertIn(run.name, result.stdout)
        record = json.loads((run / "submission.json").read_text())
        self.assertEqual(record["parent_run_id"], sender.name)
        self.assertEqual(record["account"], "pi_recipient")
        self.assertEqual(record["parameters"], parameters)
        self.assertEqual(record["slurm_job_id"], "12345")
        self.assertEqual((run / "source.tar.gz").read_bytes(), (sender / "source.tar.gz").read_bytes())
        remote_source = remote / ".h2run/runs" / run.name / "source"
        self.assertEqual((remote_source / "job.slurm").read_bytes(), self.script)
        self.assertEqual(json.loads((remote_source.parent / "parameters.json").read_text()), parameters)
        self.assertEqual((remote_source / "config/job-link").read_bytes(), self.script)
        called = json.loads((remote / "sbatch.json").read_text())
        self.assertIn("--account=pi_recipient", called["argv"])

        exported = self.root / "replayed.h2run"
        result = self.run_cli("export", run.name, "--out", exported, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        with ZipFile(exported) as result_bundle:
            receipt = json.loads(result_bundle.read("receipt.json"))
        self.assertEqual(receipt["parent_run_id"], sender.name)
        self.assertEqual(receipt["parameters"], parameters)

    def test_replay_rejects_modified_or_escaping_source_before_ssh(self):
        env, run, source = self.completed_run()
        bundle = self.export_for_replay(env, run)
        ssh_log = source.parents[3] / "ssh.log"
        original_calls = ssh_log.read_text()
        with ZipFile(bundle) as exported:
            receipt = json.loads(exported.read("receipt.json"))
            source_archive = exported.read("source.tar.gz")
        bad = self.root / "modified.h2run"
        with ZipFile(bad, "w") as modified:
            modified.writestr("receipt.json", json.dumps(receipt))
            modified.writestr("source.tar.gz", b"changed bytes")
        result = self.run_cli("replay", bad, "--account", "pi_recipient", env=env)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("archive failed SHA-256", result.stderr)
        script = self.run_cli("inspect", bad, "--script", env=env)
        self.assertEqual(script.returncode, 1)
        self.assertIn("archive failed SHA-256", script.stderr)
        self.assertEqual(script.stdout, "")

        with ZipFile(bad, "w") as modified:
            modified.writestr("receipt.json", json.dumps({**receipt, "job_script_sha256": "0" * 64}))
            modified.writestr("source.tar.gz", source_archive)
        script = self.run_cli("inspect", bad, "--script", env=env)
        self.assertEqual(script.returncode, 1)
        self.assertIn("job script failed SHA-256", script.stderr)
        self.assertEqual(script.stdout, "")

        for name, target, error in (
            ("../escape", None, "Unsafe entry"),
            ("out", "../escape", "link escapes"),
        ):
            with self.subTest(name=name):
                archive = BytesIO()
                with tarfile.open(
                    fileobj=archive, mode="w:gz", pax_headers={"comment": receipt["git_commit"]},
                ) as contents:
                    script = tarfile.TarInfo("job.slurm")
                    script.size = len(self.script)
                    contents.addfile(script, BytesIO(self.script))
                    entry = tarfile.TarInfo(name)
                    if target is not None:
                        entry.type = tarfile.SYMTYPE
                        entry.linkname = target
                    contents.addfile(entry)
                data = archive.getvalue()
                receipt["source_sha256"] = hashlib.sha256(data).hexdigest()
                with ZipFile(bad, "w") as modified:
                    modified.writestr("receipt.json", json.dumps(receipt))
                    modified.writestr("source.tar.gz", data)
                result = self.run_cli("replay", bad, "--account", "pi_recipient", env=env)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(error, result.stderr)

        self.assertEqual(list(run.parent.iterdir()), [run])
        self.assertEqual(ssh_log.read_text(), original_calls)

    def export_for_replay(self, env, run):
        bundle = self.root / "shared.h2run"
        result = self.run_cli("export", run.name, "--out", bundle, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        return bundle

    def test_diff_compares_saved_runs_and_shared_receipts_offline(self):
        env, before, source = self.completed_run("--param", "SEED=42")
        exported = self.root / "before.h2run"

        def collect_files(run, staged, files):
            outputs = []
            for name, data in files.items():
                path = staged / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
                outputs.extend(("--output", name))
            result = self.run_cli("collect", run.name, *outputs, env=env)
            self.assertEqual(result.returncode, 0, result.stderr)

        output = "results/score~v1.json"
        collect_files(before, source, {output: b"old", "removed.log": b"removed", "same": b"same"})
        result = self.run_cli("export", before.name, "--out", exported, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        old_calls = source.parents[3] / "ssh.log"
        old_trace = old_calls.read_text()

        self.job.write_bytes(b"#!/bin/sh\necho changed\n")
        self.git("add", "job.slurm")
        self.git(
            "-c", "user.name=h2run test", "-c", "user.email=test@example.invalid",
            "-c", "commit.gpgSign=false", "commit", "--quiet", "-m", "Change fixture job",
        )
        remote = self.root / "after-cluster"
        remote.mkdir()
        env["TEST_REMOTE_HOME"] = str(remote)
        result = self.run_cli("submit", self.job, "--account", "pi_example", "--param", "SEED=43", env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        after, = set(before.parent.iterdir()) - {before}
        env["TEST_SACCT"] = f"12345|h2run-{after.name}|FAILED|testcluster|1:0"
        after_source = remote / ".h2run/runs" / after.name / "source"
        collect_files(after, after_source, {output: b"new score", "added.log": b"new", "same": b"same"})

        new_calls = remote / "ssh.log"
        new_trace = new_calls.read_text()
        result = self.run_cli("diff", exported, after.name, "--json", env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        local = self.run_cli("diff", before.name, after.name, "--json", env=env)
        self.assertEqual(local.returncode, 0, local.stderr)
        self.assertEqual(result.stdout, local.stdout)
        self.assertEqual(old_calls.read_text(), old_trace)
        self.assertEqual(new_calls.read_text(), new_trace)

        report = json.loads(result.stdout)
        self.assertEqual(report["schema_version"], 1)
        self.assertEqual(report["before"]["run_id"], before.name)
        self.assertEqual(report["after"]["run_id"], after.name)
        changes = {item["path"]: item for item in report["changes"]}
        self.assertIn("/source/git_commit", changes)
        self.assertIn("/source/job_script_sha256", changes)
        self.assertEqual(changes["/parameters/SEED"], {
            "path": "/parameters/SEED", "before": "42", "after": "43",
        })
        self.assertEqual(changes["/collection/state"]["after"], "FAILED")
        self.assertEqual(changes["/collection/exit_code"]["before"], "0:0")
        self.assertEqual(changes["/collection/exit_code"]["after"], "1:0")
        changed = changes["/collection/artifacts/results~1score~0v1.json"]
        self.assertEqual(changed["before"]["sha256"], hashlib.sha256(b"old").hexdigest())
        self.assertEqual(changed["after"]["size_bytes"], len(b"new score"))
        self.assertIsNone(changes["/collection/artifacts/added.log"]["before"])
        self.assertIsNone(changes["/collection/artifacts/removed.log"]["after"])
        self.assertNotIn("/collection/artifacts/same", changes)

    def test_diff_reports_missing_collections_separately_from_changes(self):
        env, run, source = self.completed_run()
        before = self.export_for_replay(env, run)
        (source / "slurm-12345.out").write_bytes(b"result")
        collected = self.run_cli("collect", run.name, env=env)
        self.assertEqual(collected.returncode, 0, collected.stderr)

        result = self.run_cli("diff", before, run.name, "--json", env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertIsNone(report["before"]["collection_id"])
        self.assertIsNotNone(report["after"]["collection_id"])
        self.assertEqual(report["changes"], [])

        result = self.run_cli("diff", before, run.name, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Collected results unavailable for the before run", result.stdout)
        self.assertIn("No differences in comparable fields", result.stdout)

    def test_explain_writes_an_offline_plan_without_overwriting_it(self):
        env, run, source = self.completed_run()
        bundle = self.export_for_replay(env, run)
        ssh_log = source.parents[3] / "ssh.log"
        original_calls = ssh_log.read_text()
        output = self.root / "experiment.json"
        result = self.run_cli("explain", bundle, run.name, "--out", output, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Next check", result.stdout)
        self.assertIn("/comparison/before/collection_id", result.stdout)

        saved = output.read_bytes()
        plan = json.loads(saved)
        self.assertEqual(plan["schema_version"], 1)
        self.assertEqual(plan["method"], "rules")
        self.assertEqual(plan["recommendation"]["kind"], "collect_missing_results")
        self.assertEqual(plan["comparison"]["after"]["run_id"], run.name)
        for item in plan["evidence"]:
            value = plan
            for token in item["pointer"].split("/")[1:]:
                value = value[token]
            self.assertIsNone(value)

        second = self.run_cli("explain", bundle, run.name, "--out", output, env=env)
        self.assertNotEqual(second.returncode, 0)
        self.assertIn("already exists", second.stderr)
        self.assertEqual(output.read_bytes(), saved)
        self.assertEqual(ssh_log.read_text(), original_calls)

    def test_smoke_handoff_verifies_using_only_the_shared_bundle(self):
        example = self.repo / "examples" / "smoke"
        shutil.copytree(REPOSITORY / "examples" / "smoke", example)
        self.git("add", "examples/smoke")
        self.git(
            "-c", "user.name=h2run test", "-c", "user.email=test@example.invalid",
            "-c", "commit.gpgSign=false", "commit", "--quiet", "-m", "Add smoke fixture",
        )

        def finish_and_collect(submitted, env, remote):
            self.assertEqual(submitted.returncode, 0, submitted.stderr)
            run_id = json.loads(submitted.stdout)["run_id"]
            source = remote / ".h2run/runs" / run_id / "source"
            workload = subprocess.run(
                ["bash", "examples/smoke/job.slurm"], cwd=source,
                env={**os.environ, "SLURM_SUBMIT_DIR": str(source)}, capture_output=True, text=True,
            )
            self.assertEqual(workload.returncode, 0, workload.stderr)
            env["TEST_SACCT"] = f"12345|h2run-{run_id}|COMPLETED|testcluster|0:0"
            waited = self.run_cli("wait", run_id, "--timeout", "10", env=env)
            self.assertEqual(waited.returncode, 0, waited.stderr)
            collected = self.run_cli("collect", run_id, "--output", "results/smoke.json", env=env)
            self.assertEqual(collected.returncode, 0, collected.stderr)
            return run_id

        sender, _, sender_cluster = self.fake_cluster()
        submitted = self.run_cli(
            "submit", "examples/smoke/job.slurm", "--account", "pi_example", "--json", env=sender,
        )
        baseline = finish_and_collect(submitted, sender, sender_cluster)
        sender_bundle = self.root / "smoke.h2run"
        exported = self.run_cli(
            "export", baseline, "--out", sender_bundle, "--criteria", example / "verification.json", env=sender,
        )
        self.assertEqual(exported.returncode, 0, exported.stderr)

        recipient, recipient_runs, recipient_cluster = self.fake_cluster(label="recipient")
        recipient_folder = self.root / "recipient"
        self.assertFalse(recipient_runs.exists())
        shutil.copyfile(sender_bundle, recipient_folder / "smoke.h2run")
        replayed = self.run_cli(
            "replay", "./smoke.h2run", "--account", "pi_labmate", "--json", env=recipient, cwd=recipient_folder,
        )
        replay = finish_and_collect(replayed, recipient, recipient_cluster)
        self.assertEqual([run.name for run in recipient_runs.iterdir()], [replay])
        verified = self.run_cli("verify", "./smoke.h2run", replay, "--json", env=recipient, cwd=recipient_folder)
        self.assertEqual(verified.returncode, 0, verified.stderr)
        report = json.loads(verified.stdout)
        self.assertTrue(report["verified"])
        self.assertEqual(report["criteria_source"], "baseline_bundle")
        check, = report["checks"]
        self.assertEqual((check["name"], check["status"]), ("results/smoke.json", "match"))

    def test_classifier_demo_recovers_accuracy_with_one_parameter_replay(self):
        example = REPOSITORY / "examples" / "classifier"
        shutil.copytree(example, self.repo / "examples" / "classifier")
        self.git("add", "examples/classifier")
        self.git(
            "-c", "user.name=h2run test", "-c", "user.email=test@example.invalid",
            "-c", "commit.gpgSign=false", "commit", "--quiet", "-m", "Add classifier fixture",
        )
        env, local_runs, _ = self.fake_cluster()
        account = ("--account", "pi_example")
        script = "examples/classifier/job.slurm"

        def finish_and_collect(name, *command):
            remote = self.root / name
            remote.mkdir()
            env["TEST_REMOTE_HOME"] = str(remote)
            existing = set(local_runs.iterdir()) if local_runs.exists() else set()
            submitted = self.run_cli(*command, *account, env=env)
            self.assertEqual(submitted.returncode, 0, submitted.stderr)
            run, = set(local_runs.iterdir()) - existing
            source = remote / ".h2run/runs" / run.name / "source"
            workload = subprocess.run(
                ["bash", script], cwd=source,
                env={**os.environ, "SLURM_SUBMIT_DIR": str(source)},
                capture_output=True, text=True,
            )
            self.assertEqual(workload.returncode, 0, workload.stderr)
            env["TEST_SACCT"] = f"12345|h2run-{run.name}|COMPLETED|testcluster|0:0"
            collected = self.run_cli(
                "collect", run.name, "--metrics", "results/classifier.json",
                "--runtime", "results/runtime.json", env=env,
            )
            self.assertEqual(collected.returncode, 0, collected.stderr)
            directory = Path(collected.stdout.strip()).parent
            collection = json.loads((directory / "collection.json").read_text())
            self.assertRegex(collection["runtime"]["python"], r"^\d+\.\d+\.\d+$")
            return run, json.loads((directory / "files/results/classifier.json").read_text())

        before, baseline = finish_and_collect(
            "baseline-cluster", "submit", script, "--param", "TRAIN_SPLIT=balanced-v1", "--param", "SEED=7",
        )
        after, regressed = finish_and_collect(
            "changed-cluster", "submit", script, "--param", "TRAIN_SPLIT=shifted-v1", "--param", "SEED=19",
        )
        plan = self.root / "classifier-plan.json"
        proposed = self.run_cli("explain", before.name, after.name, "--out", plan, env=env)
        self.assertEqual(proposed.returncode, 0, proposed.stderr)

        replay, recovered = finish_and_collect(
            "replay-cluster", "replay", after.name, "--plan", plan, "--parameter", "TRAIN_SPLIT",
        )
        scores = [result["metrics"]["accuracy"] for result in (baseline, regressed, recovered)]
        self.assertEqual(scores, [1.0, 0.75, 1.0])
        compared = self.run_cli("diff", before.name, after.name, "--json", env=env)
        self.assertEqual(compared.returncode, 0, compared.stderr)
        self.assertIn(
            {"path": "/collection/metrics/accuracy", "before": 1.0, "after": 0.75},
            json.loads(compared.stdout)["changes"],
        )
        self.assertEqual(baseline["test_set_sha256"], regressed["test_set_sha256"])
        self.assertEqual(baseline, recovered)
        record = json.loads((replay / "submission.json").read_text())
        self.assertEqual(record["parameters"], {"TRAIN_SPLIT": "balanced-v1", "SEED": "19"})
        self.assertEqual(record["parameter_change"]["name"], "TRAIN_SPLIT")

        bundle = self.export_for_replay(env, before)
        traces = {path: path.read_text() for path in self.root.glob("*-cluster/ssh.log")}
        checks = ("--metric", "accuracy", "--output", "results/classifier.json", "--runtime", "python", "--json")
        failed = self.run_cli("verify", bundle, after.name, *checks, env=env)
        passed = self.run_cli("verify", bundle, replay.name, *checks, env=env)
        within_tolerance = self.run_cli(
            "verify", bundle, after.name, "--metric", "accuracy", "--atol", "0.25", env=env,
        )
        self.assertEqual(failed.returncode, 1, failed.stderr)
        self.assertEqual(passed.returncode, 0, passed.stderr)
        self.assertEqual(within_tolerance.returncode, 0, within_tolerance.stderr)
        self.assertIn("Verification passed.", within_tolerance.stdout)
        self.assertFalse(json.loads(failed.stdout)["verified"])
        report = json.loads(passed.stdout)
        self.assertTrue(report["verified"])
        self.assertEqual(report["baseline"]["run_id"], before.name)
        self.assertEqual(report["candidate"]["run_id"], replay.name)
        self.assertEqual([(check["kind"], check["status"]) for check in report["checks"]], [
            ("output", "match"), ("metric", "match"), ("runtime", "match"),
        ])

        criteria = self.root / "verification.json"
        criteria.write_text(json.dumps({
            "schema_version": 1,
            "metrics": {"accuracy": "0.25", "correct": "0"},
            "runtime": ["python"],
        }))
        rejected_by_criteria = self.run_cli("verify", bundle, after.name, "--criteria", criteria, "--json", env=env)
        self.assertEqual(rejected_by_criteria.returncode, 1, rejected_by_criteria.stderr)
        report = json.loads(rejected_by_criteria.stdout)
        self.assertEqual(report["metric_tolerances"], {"accuracy": "0.25", "correct": "0"})
        self.assertEqual([(check["name"], check["status"]) for check in report["checks"]], [
            ("accuracy", "match"), ("correct", "mismatch"), ("python", "match"),
        ])
        accepted_by_criteria = self.run_cli("verify", bundle, replay.name, "--criteria", criteria, env=env)
        self.assertEqual(accepted_by_criteria.returncode, 0, accepted_by_criteria.stderr)
        self.assertIn("Verification passed.", accepted_by_criteria.stdout)
        self.assertIn("(atol 0.25)", accepted_by_criteria.stdout)
        mixed = self.run_cli("verify", bundle, after.name, "--criteria", criteria, "--atol", "2", env=env)
        self.assertEqual(mixed.returncode, 2, mixed.stderr)
        self.assertIn("--criteria supplies all checks", mixed.stderr)

        bundled = self.root / "classifier.h2run"
        exported = self.run_cli("export", before.name, "--out", bundled, "--criteria", criteria, env=env)
        self.assertEqual(exported.returncode, 0, exported.stderr)
        with ZipFile(bundled) as archive:
            self.assertEqual(set(archive.namelist()), {"receipt.json", "source.tar.gz"})
            embedded = json.loads(archive.read("receipt.json"))["verification_criteria"]
            self.assertEqual(embedded["metrics"], {"accuracy": "0.25", "correct": "0"})
        summary = self.run_cli("inspect", bundled, env=env)
        self.assertEqual(summary.returncode, 0, summary.stderr)
        self.assertIn('"accuracy": 1.0', summary.stdout)
        self.assertIn('"accuracy": "0.25"', summary.stdout)
        inspected = self.run_cli("inspect", bundled, "--json", env=env)
        self.assertEqual(inspected.returncode, 0, inspected.stderr)
        receipt = json.loads(inspected.stdout)
        self.assertEqual(receipt["verification_criteria"], embedded)
        self.assertEqual(receipt["collection"]["metrics"]["accuracy"], 1.0)
        criteria.write_text('{"schema_version":1,"metrics":{"accuracy":"1"}}')
        rejected = self.run_cli("verify", bundled, after.name, "--json", env=env)
        self.assertEqual(rejected.returncode, 1, rejected.stderr)
        bundled_report = json.loads(rejected.stdout)
        self.assertEqual(bundled_report["criteria_source"], "baseline_bundle")
        self.assertEqual(bundled_report["checks"], report["checks"])
        accepted = self.run_cli("verify", bundled, replay.name, env=env)
        self.assertEqual(accepted.returncode, 0, accepted.stderr)
        self.assertIn("Criteria   Baseline bundle", accepted.stdout)
        preview = self.run_cli("replay", bundled, *account, "--dry-run", env=env)
        self.assertEqual(preview.returncode, 0, preview.stderr)
        no_criteria = self.run_cli("verify", bundle, after.name, env=env)
        self.assertEqual(no_criteria.returncode, 1)
        self.assertIn("baseline has no bundled criteria", no_criteria.stderr)

        criteria.write_text('{"schema_version":1,"metrics":{"missing-metric":"0"}}')
        invalid_bundle = self.root / "missing-evidence.h2run"
        rejected_export = self.run_cli("export", before.name, "--out", invalid_bundle, "--criteria", criteria, env=env)
        self.assertEqual(rejected_export.returncode, 1)
        self.assertIn("metric 'missing-metric'", rejected_export.stderr)
        self.assertFalse(invalid_bundle.exists())
        self.assertEqual({path: path.read_text() for path in traces}, traces)

    def test_controlled_replay_reverses_one_parameter_from_shared_receipts(self):
        env, before, before_source = self.completed_run("--param", "SEED=42", "--param", "SPLIT=v1", "--param", "FIXED=keep")
        (before_source / "score.json").write_text('{"score":1}\n')
        result = self.run_cli("collect", before.name, "--output", "score.json", env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        earlier_bundle = self.export_for_replay(env, before)

        second_remote = self.root / "second-remote"
        second_remote.mkdir()
        env["TEST_REMOTE_HOME"] = str(second_remote)
        result = self.run_cli(
            "submit", self.job, "--account", "pi_example", "--param", "SEED=43",
            "--param", "SPLIT=v2", "--param", "FIXED=keep", env=env,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        after, = set(before.parent.iterdir()) - {before}
        env["TEST_SACCT"] = f"12345|h2run-{after.name}|COMPLETED|testcluster|0:0"
        after_source = second_remote / ".h2run/runs" / after.name / "source"
        (after_source / "score.json").write_text('{"score":2}\n')
        result = self.run_cli("collect", after.name, "--output", "score.json", env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        later_bundle = self.root / "later.h2run"
        result = self.run_cli("export", after.name, "--out", later_bundle, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)

        plan = self.root / "experiment.json"
        result = self.run_cli("explain", before.name, after.name, "--out", plan, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = second_remote / "ssh.log"
        original_calls = calls.read_text()
        args = ("replay", after.name, "--account", "pi_example", "--plan", plan)
        ambiguous = self.run_cli(*args, "--dry-run", env=env)
        self.assertNotEqual(ambiguous.returncode, 0)
        self.assertIn("Choose one cited parameter", ambiguous.stderr)
        unsupported = self.run_cli(*args, "--parameter", "FIXED", env=env)
        self.assertNotEqual(unsupported.returncode, 0)
        self.assertIn("does not cite a change", unsupported.stderr)
        preview = self.run_cli(*args, "--parameter", "SEED", "--dry-run", env=env)
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertIn('Parameter change SEED "43" -> "42"', preview.stdout)
        structured = self.run_cli(*args, "--parameter", "SEED", "--dry-run", "--json", env=env)
        self.assertEqual(structured.returncode, 0, structured.stderr)
        self.assertEqual(json.loads(structured.stdout)["parameter_change"], {
            "name": "SEED", "before": "43", "after": "42", "reference_run_id": before.name,
        })
        self.assertEqual(calls.read_text(), original_calls)
        self.assertEqual(set(before.parent.iterdir()), {before, after})

        # A shared plan can be used by a recipient with neither run stored locally.
        laptop = self.root / "recipient-laptop"
        remote = self.root / "recipient-cluster"
        laptop.mkdir()
        remote.mkdir()
        env.update(HOME=str(laptop), TEST_REMOTE_HOME=str(remote))
        result = self.run_cli(
            "replay", later_bundle, "--account", "pi_recipient", "--plan", plan,
            "--before", earlier_bundle, "--parameter", "SEED", env=env,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        run, = (laptop / ".h2run/runs").iterdir()
        record = json.loads((run / "submission.json").read_text())
        expected = {"FIXED": "keep", "SEED": "42", "SPLIT": "v2"}
        self.assertEqual(record["parameters"], expected)
        self.assertEqual(record["parent_run_id"], after.name)
        change = {"name": "SEED", "before": "43", "after": "42", "reference_run_id": before.name}
        self.assertEqual(record["parameter_change"], change)
        self.assertEqual((run / "source.tar.gz").read_bytes(), (after / "source.tar.gz").read_bytes())
        staged = remote / ".h2run/runs" / run.name / "parameters.json"
        self.assertEqual(json.loads(staged.read_text()), expected)
        self.assertEqual((remote / "ssh.log").read_text().splitlines(), ["stage", "submit"])

        exported = self.root / "controlled.h2run"
        result = self.run_cli("export", run.name, "--out", exported, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        with ZipFile(exported) as bundle:
            self.assertEqual(json.loads(bundle.read("receipt.json"))["parameter_change"], change)

        partial = self.run_cli("lineage", exported, "--json", env=env)
        self.assertEqual(partial.returncode, 0, partial.stderr)
        report = json.loads(partial.stdout)
        self.assertEqual([row["run_id"] for row in report["runs"]], [run.name])
        self.assertEqual(report["missing_parent_run_id"], after.name)

        complete = self.run_cli("lineage", exported, "--ancestor", later_bundle, "--json", env=env)
        self.assertEqual(complete.returncode, 0, complete.stderr)
        report = json.loads(complete.stdout)
        self.assertEqual([row["run_id"] for row in report["runs"]], [run.name, after.name])
        self.assertIsNone(report["missing_parent_run_id"])
        self.assertEqual(report["runs"][0]["parameter_change"], change)
        text_lineage = self.run_cli("lineage", exported, "--ancestor", later_bundle, env=env)
        self.assertEqual(text_lineage.returncode, 0, text_lineage.stderr)
        self.assertIn('Parameter SEED  "43" -> "42"', text_lineage.stdout)
        self.assertEqual((remote / "ssh.log").read_text().splitlines(), ["stage", "submit"])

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
