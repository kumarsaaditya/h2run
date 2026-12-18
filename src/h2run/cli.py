"""Command-line interface for h2run."""

import argparse
from decimal import Decimal
from functools import partial
import json
from math import isfinite
from pathlib import Path
import shlex
import sys
from tempfile import TemporaryDirectory

from . import __version__
from .bundle import BundleError, export_run, list_runs, receipt_collection
from .collection import collect_outputs
from .controlled import ReplayPlan
from .criteria import CriteriaError, parse_tolerance, read_criteria
from .diff import compare_runs, read_run_receipt
from .explain import investigation_output_path, plan_investigation, save_investigation
from .inputs import InputError, parse_input_paths
from .lineage import run_lineage
from .metadata import RuntimeMetadataError
from .metrics import MetricError
from .model import ModelError, ask_openai, model_request, validate_recommendation
from .parameters import ParameterError, parse_parameters
from .replay import PreparedReplay, prepare_replay, read_archived_script, replay_job
from .snapshot import SnapshotError, create_snapshot
from .status import JobStatus, WaitTimeout, job_status, job_succeeded, wait_for_job
from .submission import HOST, SubmissionError, slurm_command, submit_job
from .verify import verify_runs


def _print_submission_plan(
    job_script: Path, account: str, parameters: dict[str, str], input_paths: dict[str, str], *, as_json: bool,
) -> None:
    with TemporaryDirectory(prefix="h2run-plan-") as directory:
        receipt_path = create_snapshot(job_script, Path(directory) / "snapshot")
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))

    _print_snapshot_plan(receipt, account, parameters, input_paths, as_json=as_json)


def _print_snapshot_plan(
    receipt: dict, account: str, parameters: dict[str, str], input_paths: dict[str, str], *,
    as_json: bool, replay: PreparedReplay | None = None,
) -> None:
    job_path = receipt["job_script"]
    command = slurm_command(job_path, account, "h2run-RUN_ID")

    if as_json:
        plan = {
            "schema_version": 1,
            "dry_run": True,
            "host": HOST,
            "git_commit": receipt["git_commit"],
            "job_script": job_path,
            "source_sha256": receipt["source_sha256"],
            "job_script_sha256": receipt["job_script_sha256"],
            "parameters": parameters,
            "input_paths": input_paths,
            "slurm_command": command,
        }
        if replay is not None:
            plan.update(
                parent_run_id=replay.parent_run_id, parameter_change=replay.parameter_change,
                expected_input_sha256=replay.input_sha256,
            )
        print(json.dumps(plan, indent=2))
        return

    if replay is not None:
        print(f"Parent run ID    {replay.parent_run_id}")
        if replay.parameter_change is not None:
            change = replay.parameter_change
            before = json.dumps(change["before"])
            after = json.dumps(change["after"])
            print(f"Parameter change {change['name']} {before} -> {after}")
    print(f"Hoffman2 host    {HOST}")
    print(f"Git commit       {receipt['git_commit']}")
    print(f"Job script       {job_path}")
    print(f"Source SHA-256   {receipt['source_sha256']}")
    print(f"Script SHA-256   {receipt['job_script_sha256']}")
    if parameters:
        print(f"Parameters       {json.dumps(parameters, sort_keys=True)}")
    print(f"Slurm command    {shlex.join(command)}")
    if input_paths:
        print(f"Input paths      {json.dumps(input_paths, sort_keys=True)}")
        if replay is not None:
            print(f"Expected SHA-256 {json.dumps(replay.input_sha256, sort_keys=True)}")


def _print_ids(run_id: str, job_id: str, *, as_json: bool) -> None:
    if as_json:
        print(json.dumps({
            "schema_version": 1, "dry_run": False, "run_id": run_id, "slurm_job_id": job_id,
        }, indent=2))
        return
    print(f"Run ID           {run_id}")
    print(f"Slurm job ID     {job_id}")


def _print_job_status(run_id: str, result: JobStatus) -> None:
    lines = [f"Run ID           {run_id}"]
    if result.job_id:
        lines.append(f"Slurm job ID     {result.job_id}")
    lines.append(f"State            {result.state}")
    if result.exit_code is not None:
        lines.append(f"Exit code        {result.exit_code}")
    if result.detail:
        lines.append(result.detail)
    print("\n".join(lines), flush=True)


def _print_run_history(report: dict) -> None:
    if not report["runs"] and not report["unreadable_runs"]:
        print("No saved runs.")
    for run in report["runs"]:
        print(f"{run['created_at']}  {run['run_id']}  {json.dumps(run['job_script'])}")
        details = [run["submission_state"]]
        if run["slurm_job_id"] is not None:
            details.append(f"Slurm job {run['slurm_job_id']}")
        if run["collection"] is not None:
            details.append(f"last collected state {run['collection']['state']}")
        if run["parent_run_id"] is not None:
            details.append(f"replay of {run['parent_run_id']}")
        print("  " + " | ".join(details))
    for item in report["unreadable_runs"]:
        print(f"h2run: could not read run {item['run_id']}. {item['error']}", file=sys.stderr)


def _print_lineage(report: dict) -> None:
    for index, run in enumerate(report["runs"]):
        label = "Run" if index == 0 else "Parent"
        print(f"{label:7}{run['run_id']}  {json.dumps(run['job_script'])}")
        change = run["parameter_change"]
        if change is not None:
            before = json.dumps(change["before"])
            after = json.dumps(change["after"])
            print(f"  Parameter {change['name']}  {before} -> {after}  (reference {change['reference_run_id']})")
        collection = run["collection"]
        if collection is not None:
            print(f"  Last collected state  {collection['state']}")
            if collection["metrics"]:
                print(f"  Metrics  {json.dumps(collection['metrics'], sort_keys=True)}")
    if report["missing_parent_run_id"] is not None:
        print(f"Parent receipt unavailable for run {report['missing_parent_run_id']}.")


def _print_receipt(receipt: dict) -> None:
    collection = receipt_collection(receipt)
    submission = receipt.get("submission", {})
    if not isinstance(submission, dict):
        raise BundleError("A run receipt has an invalid submission record.")
    print(f"Run ID           {receipt['run_id']}")
    if submission.get("slurm_job_id"):
        print(f"Slurm job ID     {json.dumps(submission['slurm_job_id'])}")
    print(f"Git commit       {receipt['git_commit']}")
    print(f"Job script       {json.dumps(receipt['job_script'])}")
    if receipt.get("parent_run_id"):
        print(f"Parent run ID    {json.dumps(receipt['parent_run_id'])}")
    if collection is None:
        print("No collected results.")
    else:
        print(f"Slurm state      {collection['state']}")
    fields = (
        ("Parameters", receipt.get("parameters")),
        ("Input SHA-256", receipt.get("input_sha256")),
        ("Metrics", (collection or {}).get("metrics")),
        ("Runtime", (collection or {}).get("runtime")),
        ("Outputs", [item["path"] for item in (collection or {}).get("artifacts", [])]),
        ("Criteria", receipt.get("verification_criteria")),
    )
    for label, value in fields:
        if value:
            print(f"{label:16} {json.dumps(value, sort_keys=True)}")


def _print_archived_script(reference: str) -> None:
    script = read_archived_script(reference).decode("utf-8", errors="backslashreplace")
    visible = "".join(
        character if character.isprintable() or character in "\n\t" else ascii(character)[1:-1]
        for character in script
    )
    print(visible, end="")


def _print_comparison(report: dict) -> None:
    print(f"Before  {report['before']['run_id']}")
    print(f"After   {report['after']['run_id']}")
    for side in ("before", "after"):
        if report[side]["collection_id"] is None:
            print(f"Collected results unavailable for the {side} run.")

    if not report["changes"]:
        print("No differences in comparable fields.")
    for change in report["changes"]:
        path = json.dumps(change["path"])[1:-1]
        before = json.dumps(change["before"], sort_keys=True)
        after = json.dumps(change["after"], sort_keys=True)
        print(f"{path}  {before} -> {after}")


def _print_verification(report: dict) -> None:
    print(f"Baseline   {report['baseline']['run_id']}")
    print(f"Candidate  {report['candidate']['run_id']}")
    if report.get("criteria_source") == "baseline_bundle":
        print("Criteria   Baseline bundle")
    for issue in report["issues"]:
        print(issue)
    for check in report["checks"]:
        name = json.dumps(check["name"])
        status = check["status"].upper()
        print(f"{status:8}  {check['kind']} {name}", end="")
        if check["status"] == "missing":
            sides = [side for side in ("baseline", "candidate") if check[side] is None]
            print(f"  ({', '.join(sides)})", end="")
        elif check["kind"] == "metric":
            tolerances = report.get("metric_tolerances")
            tolerance = report["absolute_tolerance"] if tolerances is None else tolerances[check["name"]]
            print(f"  {check['baseline']} -> {check['candidate']} (atol {tolerance})", end="")
        elif check["kind"] == "runtime" and check["status"] == "mismatch":
            print(f"  {json.dumps(check['baseline'])} -> {json.dumps(check['candidate'])}", end="")
        print()
    print("Verification passed." if report["verified"] else "Verification failed.")


def _print_investigation(plan: dict) -> None:
    print(plan["finding"])
    if plan["recommendation"] is not None:
        print(f"Next check  {plan['recommendation']['description']}")
    if "model_rationale" in plan:
        print(f"Model rationale  {plan['model_rationale']}")
    if plan["evidence"]:
        print("Evidence")
        for reference in plan["evidence"]:
            field = json.dumps(reference["field"])[1:-1]
            print(f"  {field}  ({reference['pointer']})")


def _absolute_tolerance(value: str) -> Decimal:
    try:
        return parse_tolerance(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(f"--atol {error}") from error


def _positive_seconds(value: str) -> float:
    seconds = float(value)
    if not isfinite(seconds) or seconds <= 0:
        raise argparse.ArgumentTypeError("Supply a finite number of seconds greater than zero.")
    return seconds


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="h2run", description="Create reproducible research run receipts."
    )
    parser.add_argument("--version", action="version", version=f"h2run {__version__}")
    commands = parser.add_subparsers(title="commands", dest="command")
    snapshot = commands.add_parser(
        "snapshot", help="Archive committed source and write a local receipt."
    )
    snapshot.add_argument("job_script", type=Path, help="Committed Slurm job script")
    snapshot.add_argument(
        "--out", type=Path, required=True, help="New directory for the archive and receipt"
    )

    submit = commands.add_parser("submit", help="Submit a job to Hoffman2.")
    submit.add_argument("job_script", type=Path, help="Committed Slurm job script")
    submit.add_argument("--account", required=True, help="Hoffman2 Slurm account")
    submit.add_argument("--dry-run", action="store_true", help="Preview locally")
    submit.add_argument("--json", action="store_true", help="Print the submission or preview as JSON")
    submit.add_argument(
        "--param", action="append", default=[], metavar="NAME=VALUE",
        help="Record a named setting. Repeat to supply several settings.",
    )
    submit.add_argument(
        "--input", action="append", default=[], metavar="NAME=PATH",
        help="Fingerprint a file at an absolute Hoffman2 path. Repeat for multiple files.",
    )

    status = commands.add_parser("status", help="Look up a submitted Hoffman2 run.")
    status.add_argument("run_id", help="Run ID printed by h2run submit")

    runs = commands.add_parser("runs", help="List locally saved runs and their recorded outcomes.")
    runs.add_argument("--json", action="store_true", help="Print machine-readable run history")

    lineage = commands.add_parser("lineage", help="Follow recorded replay parents offline.")
    lineage.add_argument("run", help="Saved run ID or exported .h2run bundle")
    lineage.add_argument(
        "--ancestor", action="append", default=[], type=Path, metavar="BUNDLE",
        help="Include a shared ancestor bundle. Repeat for multiple ancestors.",
    )
    lineage.add_argument("--json", action="store_true", help="Print a machine-readable replay lineage")

    wait = commands.add_parser("wait", help="Wait for a submitted Hoffman2 run to finish.")
    wait.add_argument("run_id", help="Run ID printed by submit or replay")
    wait.add_argument("--interval", type=_positive_seconds, default=30.0, help="Seconds between checks (default 30)")
    wait.add_argument("--timeout", type=_positive_seconds, help="Maximum seconds to wait")

    collect = commands.add_parser("collect", help="Download outputs from a finished run.")
    collect.add_argument("run_id", help="Run ID printed by h2run submit")
    collect.add_argument(
        "--output", action="append", default=[], metavar="PATH",
        help="File relative to the staged run. Repeat to collect several files.",
    )

    collect.add_argument("--metrics", metavar="PATH", help="JSON output with named numeric metrics")
    collect.add_argument("--runtime", metavar="PATH", help="JSON output with observed software versions")

    export = commands.add_parser("export", help="Create a shareable bundle from a saved run.")
    export.add_argument("run_id", help="Run ID printed by h2run submit")
    export.add_argument("--out", type=Path, required=True, help="New bundle file")
    export.add_argument("--criteria", type=Path, metavar="FILE", help="Include verification criteria in the bundle")

    inspect = commands.add_parser("inspect", help="Read a saved run or bundle offline.")
    inspect.add_argument("run", help="Saved run ID or exported .h2run bundle")
    inspector_output = inspect.add_mutually_exclusive_group()
    inspector_output.add_argument("--json", action="store_true", help="Print the portable receipt as JSON")
    inspector_output.add_argument("--script", action="store_true", help="Preview the verified archived job script")

    replay = commands.add_parser("replay", help="Replay a saved run on Hoffman2.")
    replay.add_argument("run", help="Saved run ID or exported .h2run bundle")
    replay.add_argument("--account", required=True, help="Recipient's Hoffman2 Slurm account")
    replay.add_argument("--dry-run", action="store_true", help="Verify and preview locally")
    replay.add_argument("--json", action="store_true", help="Print the submission or preview as JSON")
    replay.add_argument("--plan", type=Path, help="Saved investigation plan for a one-parameter replay")
    replay.add_argument("--before", help="Earlier run ID or .h2run bundle for the plan")
    replay.add_argument("--parameter", help="Choose a cited parameter when several changes are available")
    replay.add_argument(
        "--input", action="append", default=[], metavar="NAME=PATH",
        help="Map an original input name to an absolute Hoffman2 path.",
    )

    diff = commands.add_parser("diff", help="Compare two saved runs or bundle receipts offline.")
    diff.add_argument("before", help="Earlier run ID or .h2run file")
    diff.add_argument("after", help="Later run ID or .h2run file")
    diff.add_argument("--json", action="store_true", help="Print a machine-readable comparison")

    verify = commands.add_parser(
        "verify", help="Check recorded results and conditions from two runs.",
        description="Use the baseline's bundled criteria when no checks are specified.",
    )
    verify.add_argument("baseline", help="Expected run ID or .h2run file")
    verify.add_argument("candidate", help="Candidate run ID or .h2run file")
    verify.add_argument("--criteria", type=Path, metavar="FILE", help="Read checks from a verification JSON file")
    verify.add_argument(
        "--output", action="append", default=[], metavar="PATH",
        help="Require an exact output checksum and size match. Repeat for several outputs.",
    )
    verify.add_argument(
        "--metric", action="append", default=[], metavar="NAME",
        help="Check a recorded numeric metric. Repeat for several metrics.",
    )
    verify.add_argument(
        "--input", action="append", default=[], metavar="NAME",
        help="Require a matching SHA-256 for a declared input. Repeat for several inputs.",
    )
    verify.add_argument(
        "--runtime", action="append", default=[], metavar="NAME",
        help="Require a matching observed software version. Repeat for several names.",
    )
    verify.add_argument(
        "--atol", type=_absolute_tolerance, help="Maximum absolute difference for each metric (default 0)",
    )
    verify.add_argument("--json", action="store_true", help="Print a machine-readable verification report")

    explain = commands.add_parser("explain", help="Suggest a follow-up from recorded evidence.")
    explain.add_argument("before", help="Earlier run ID or .h2run file")
    explain.add_argument("after", help="Later run ID or .h2run file")
    explain.add_argument("--out", type=Path, help="Write the investigation plan to a new JSON file")

    explain.add_argument("--model", help="OpenAI model for a local request preview")
    explain.add_argument("--send", action="store_true", help="Send the previewed request to OpenAI")

    args = parser.parse_args(argv)
    if args.command == "verify":
        if args.criteria is not None:
            if args.output or args.metric or args.input or args.runtime or args.atol is not None:
                verify.error("--criteria supplies all checks and cannot be combined with selectors or --atol")
        else:
            if (args.input or args.runtime) and not (args.output or args.metric):
                verify.error("--input and --runtime require an output or metric check")
            if args.atol is not None and not args.metric:
                verify.error("--atol requires --metric")
    if args.command == "replay" and args.plan is None and (args.before is not None or args.parameter is not None):
        replay.error("--before and --parameter require --plan")
    if args.command == "explain":
        if args.send and args.model is None:
            explain.error("--send requires --model")
        if args.model is not None and not args.send and args.out is not None:
            explain.error("--out saves a plan. Run the model preview without --out.")
    if args.command is None:
        parser.print_help()
        return 0

    try:
        if args.command == "snapshot":
            print(create_snapshot(args.job_script, args.out))
        elif args.command == "status":
            _print_job_status(args.run_id, job_status(args.run_id))
        elif args.command == "runs":
            report = list_runs()
            if args.json:
                print(json.dumps(report, indent=2))
            else:
                _print_run_history(report)
            return int(bool(report["unreadable_runs"]))
        elif args.command == "lineage":
            report = run_lineage(args.run, args.ancestor)
            if args.json:
                print(json.dumps(report, indent=2))
            else:
                _print_lineage(report)
        elif args.command == "wait":
            try:
                result = wait_for_job(
                    args.run_id, interval=args.interval, timeout=args.timeout,
                    on_change=partial(_print_job_status, args.run_id),
                )
            except WaitTimeout as error:
                print(f"h2run: {error}", file=sys.stderr)
                return 124
            except KeyboardInterrupt:
                print(f"h2run: stopped waiting for run {args.run_id}.", file=sys.stderr)
                return 130
            return int(not job_succeeded(result.state, result.exit_code))
        elif args.command == "collect":
            print(collect_outputs(args.run_id, args.output, metrics=args.metrics, runtime=args.runtime))
        elif args.command == "export":
            print(export_run(args.run_id, args.out, criteria_path=args.criteria))
        elif args.command == "inspect":
            if args.script:
                _print_archived_script(args.run)
            else:
                receipt = read_run_receipt(args.run)
                if args.json:
                    print(json.dumps(receipt, indent=2))
                else:
                    _print_receipt(receipt)
        elif args.command == "diff":
            report = compare_runs(args.before, args.after)
            if args.json:
                print(json.dumps(report, indent=2))
            else:
                _print_comparison(report)
        elif args.command == "verify":
            if args.criteria is None:
                report = verify_runs(
                    args.baseline, args.candidate, outputs=args.output, metrics=args.metric,
                    absolute_tolerance=args.atol if args.atol is not None else Decimal(0),
                    input_names=args.input, runtime_names=args.runtime,
                    use_bundled_criteria=not (args.output or args.metric),
                )
            else:
                criteria = read_criteria(args.criteria)
                report = verify_runs(
                    args.baseline, args.candidate, outputs=criteria.outputs, metric_tolerances=criteria.metrics,
                    input_names=criteria.inputs, runtime_names=criteria.runtime,
                )
            if args.json:
                print(json.dumps(report, indent=2))
            else:
                _print_verification(report)
            return int(not report["verified"])
        elif args.command == "explain":
            path = investigation_output_path(args.out) if args.out is not None else None
            plan = plan_investigation(compare_runs(args.before, args.after))
            if args.model is not None and plan["recommendation"] is not None:
                payload = model_request(plan, args.model)
                if not args.send:
                    print(json.dumps(payload, indent=2))
                    return 0
                plan = validate_recommendation(plan, args.model, ask_openai(payload))
            output = save_investigation(plan, path) if path is not None else None
            _print_investigation(plan)
            if output is not None:
                print(f"Plan  {output}")
        elif args.command == "replay":
            input_paths = parse_input_paths(args.input)
            plan = ReplayPlan(args.plan, args.before, args.parameter) if args.plan is not None else None
            if args.dry_run:
                with TemporaryDirectory(prefix="h2run-replay-") as directory:
                    prepared = prepare_replay(
                        args.run, Path(directory) / "snapshot", plan=plan, input_paths=input_paths,
                    )
                _print_snapshot_plan(
                    prepared.receipt, args.account, prepared.parameters, input_paths,
                    as_json=args.json, replay=prepared,
                )
            else:
                _print_ids(*replay_job(args.run, args.account, plan=plan, input_paths=input_paths), as_json=args.json)
        else:
            parameters = parse_parameters(args.param)
            input_paths = parse_input_paths(args.input)
            if args.dry_run:
                _print_submission_plan(args.job_script, args.account, parameters, input_paths, as_json=args.json)
            else:
                _print_ids(*submit_job(
                    args.job_script, args.account, parameters=parameters, input_paths=input_paths,
                ), as_json=args.json)
    except (
        BundleError, CriteriaError, InputError, MetricError, ModelError, ParameterError, RuntimeMetadataError,
        SnapshotError, SubmissionError, OSError,
    ) as error:
        print(f"h2run: {error}", file=sys.stderr)
        return 1

    return 0
