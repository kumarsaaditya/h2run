from contextlib import redirect_stderr
from io import StringIO
from subprocess import TimeoutExpired
import unittest
from unittest.mock import Mock, call, patch

from h2run.cli import main
from h2run.status import JobStatus, WaitTimeout, wait_for_job


class WaitTests(unittest.TestCase):
    def test_wait_reports_state_changes_and_keeps_polling_unresolved_runs(self):
        unknown = JobStatus(None, "SUBMISSION_UNKNOWN")
        queued = JobStatus("12345", "PENDING")
        running = JobStatus("12345", "RUNNING")
        finished = JobStatus("12345", "COMPLETED", exit_code="0:0")
        changes = Mock()
        with (
            patch("h2run.status.job_status", side_effect=[unknown, queued, queued, running, finished]) as lookup,
            patch("h2run.status.sleep") as sleep,
        ):
            final = wait_for_job("run", interval=30, on_change=changes)

        self.assertEqual(final, finished)
        self.assertEqual(lookup.call_args_list, [call("run", timeout=None)] * 5)
        self.assertEqual(sleep.call_args_list, [call(30)] * 4)
        self.assertEqual(changes.call_args_list, [call(unknown), call(queued), call(running), call(finished)])

    def test_wait_limits_the_poll_delay_to_the_remaining_time(self):
        with (
            patch("h2run.status.monotonic", side_effect=[0, 0, 0, 3]),
            patch("h2run.status.job_status", return_value=JobStatus("12345", "RUNNING")) as lookup,
            patch("h2run.status.sleep") as sleep,
        ):
            with self.assertRaises(WaitTimeout):
                wait_for_job("run", interval=30, timeout=3)
        lookup.assert_called_once_with("run", timeout=3)
        sleep.assert_called_once_with(3)

    def test_lookup_timeout_and_interruption_have_distinct_cli_exit_codes(self):
        for error, code, message in (
            (TimeoutExpired("ssh", 3), 124, "Timed out waiting"),
            (KeyboardInterrupt(), 130, "stopped waiting"),
        ):
            with (
                self.subTest(code=code),
                patch("h2run.status.job_status", side_effect=error),
                redirect_stderr(StringIO()) as stderr,
            ):
                self.assertEqual(main(["wait", "run", "--timeout", "3"]), code)
                self.assertIn(message, stderr.getvalue())
