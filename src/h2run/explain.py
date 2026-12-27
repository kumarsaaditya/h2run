"""Suggest a follow-up from the evidence already recorded by h2run."""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from .bundle import BundleError


def repeat_run(run_id: str) -> dict:
    return {
        "kind": "repeat_after_run",
        "run_id": run_id,
        "description": (
            "Replay the after run with the same inputs and runtime. "
            "Collect the same outputs to see whether the change repeats."
        ),
    }


def inspect_collected_results() -> dict:
    return {
        "kind": "inspect_collected_results",
        "description": (
            "Inspect the recorded files and job logs before rerunning. Check for failure messages, "
            "formatting changes and runtime metadata."
        ),
    }


def plan_investigation(report: dict) -> dict:
    """Build a deterministic investigation from a versioned comparison."""
    source = []
    parameters = []
    inputs = []
    runtime = []
    runtime_gaps = []
    results = []
    gaps = []
    for index, change in enumerate(report["changes"]):
        path = change["path"]
        reference = {"pointer": f"/comparison/changes/{index}", "field": path}
        if path.startswith("/source/"):
            source.append(reference)
        elif path.startswith("/parameters/"):
            parameters.append(reference)
        elif path.startswith("/inputs/"):
            inputs.append(reference)
        elif path.startswith("/collection/runtime/"):
            versions = runtime_gaps if change["before"] is None or change["after"] is None else runtime
            versions.append(reference)
        elif path.startswith("/collection/runtime_artifacts/"):
            continue
        elif path.startswith("/collection/"):
            if change["before"] is None or change["after"] is None:
                gaps.append(reference)
            else:
                results.append(reference)

    missing = [
        {"pointer": f"/comparison/{side}/collection_id", "field": f"/{side}/collection_id"}
        for side in ("before", "after")
        if report[side]["collection_id"] is None
    ]
    after_run = report["after"]["run_id"]
    only_files = all(item["field"].startswith("/collection/artifacts/") for item in results)
    failed = any(
        (change["path"] == "/collection/state" and change["after"] != "COMPLETED")
        or (change["path"] == "/collection/exit_code" and change["after"] not in (None, "0:0"))
        for change in report["changes"]
    )

    if missing:
        finding = "At least one receipt has no output collection."
        recommendation = {
            "kind": "collect_missing_results",
            "description": "Collect the same relevant outputs from both runs and compare the updated receipts.",
        }
        evidence = missing
    elif gaps and only_files:
        # A new metric changes its file checksum even when no shared measurement changed.
        finding = "The receipts contain different sets of recorded results."
        recommendation = {
            "kind": "collect_comparable_results",
            "description": "Collect matching measurements, output paths and Slurm exit codes where available.",
        }
        evidence = gaps + results
    elif results and source:
        finding = "The recorded source and at least one comparable outcome changed."
        recommendation = {
            "kind": "inspect_source_changes",
            "description": (
                "Compare the archived source to identify one relevant change. "
                "Test that change while holding the inputs and runtime fixed."
            ),
        }
        evidence = source + results + parameters + inputs + runtime + runtime_gaps
    elif results and inputs:
        finding = "The recorded inputs and at least one comparable outcome changed."
        recommendation = {
            "kind": "inspect_input_changes",
            "description": (
                "Check whether the same input names identify the expected files. "
                "Compare their recorded checksums and test with a known input version."
            ),
        }
        evidence = results[:1] + inputs + results[1:] + parameters + runtime + runtime_gaps
    elif results and runtime:
        finding = "The recorded runtime and at least one comparable outcome changed."
        recommendation = {
            "kind": "inspect_runtime_changes",
            "description": (
                "Try the earlier software versions with the same inputs and parameters. "
                "Collect the same outputs to see whether the outcome changes."
            ),
        }
        evidence = results[:1] + runtime + results[1:] + parameters
    elif results and parameters:
        finding = "Experiment parameters and at least one comparable outcome changed with the same recorded source."
        recommendation = {
            "kind": "inspect_parameter_changes",
            "run_id": after_run,
            "description": (
                "Replay the after run with one parameter restored to its earlier setting. "
                "Keep the other parameters and runtime fixed and collect the same outputs."
            ),
        }
        evidence = results[:1] + parameters + results[1:] + runtime_gaps
    elif results and failed:
        finding = "The later job reported a failure with the same recorded source and settings."
        recommendation = inspect_collected_results()
        evidence = results
    elif results and only_files and len(results) == len(report["changes"]):
        finding = "Only the collected file sizes or checksums changed."
        recommendation = inspect_collected_results()
        evidence = results
    elif results:
        finding = "At least one comparable outcome changed with the same recorded source and parameters."
        recommendation = repeat_run(after_run)
        evidence = results + runtime_gaps
    else:
        finding = "The comparable recorded outcomes show no changes."
        recommendation = None
        evidence = source + parameters + inputs + runtime + runtime_gaps

    return {
        "schema_version": 1,
        "method": "rules",
        "finding": finding,
        "recommendation": recommendation,
        "evidence": evidence,
        "comparison": report,
    }


def investigation_output_path(output: Path) -> Path:
    output = output.absolute()
    if output.exists() or output.is_symlink():
        raise BundleError(f"Output already exists: {output}")
    if not output.parent.is_dir():
        raise BundleError(f"The output directory must already exist: {output.parent}")
    return output


def save_investigation(plan: dict, output: Path) -> Path:
    """Publish a complete plan at a new path."""
    output = investigation_output_path(output)
    with TemporaryDirectory(prefix=".h2run-explain-", dir=output.parent) as directory:
        staged = Path(directory) / "investigation.json"
        staged.write_text(json.dumps(plan, indent=2) + "\n", encoding="utf-8")
        staged.chmod(0o600)
        try:
            os.link(staged, output)
        except FileExistsError as error:
            raise BundleError(f"Output already exists: {output}") from error
    return output
