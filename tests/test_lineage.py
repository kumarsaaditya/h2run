from pathlib import Path
import unittest
from unittest.mock import patch

from h2run.bundle import BundleError
from h2run.lineage import run_lineage


def _receipt(identifier: str, parent: str | None = None) -> dict:
    return {
        "run_id": identifier * 32,
        "parent_run_id": parent * 32 if parent else None,
        "git_commit": "1" * 40,
        "job_script": "job.slurm",
        "parameters": {},
    }


class LineageTests(unittest.TestCase):
    def test_follows_supplied_bundles_in_parent_order(self):
        with patch("h2run.lineage.read_run_receipt", side_effect=[
            _receipt("a", "b"), _receipt("c"), _receipt("b", "c"),
        ]):
            report = run_lineage("run.h2run", [Path("root.h2run"), Path("parent.h2run")])

        self.assertEqual([item["run_id"] for item in report["runs"]], ["a" * 32, "b" * 32, "c" * 32])
        self.assertIsNone(report["missing_parent_run_id"])

    def test_rejects_a_cycle_in_the_recorded_parent_links(self):
        with patch("h2run.lineage.read_run_receipt", side_effect=[_receipt("a", "b"), _receipt("b", "a")]):
            with self.assertRaisesRegex(BundleError, "cycle at run"):
                run_lineage("run.h2run", [Path("parent.h2run")])
