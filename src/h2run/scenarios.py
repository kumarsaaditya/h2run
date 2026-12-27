"""Additional synthetic comparisons, kept separate from the original seven fixtures."""

from collections.abc import Iterator


def extended_scenarios() -> Iterator[tuple[str, str | None, str, dict, dict]]:
    """Yield a case ID, expected first check, explanation and two receipt specifications."""
    # Cross four independent configuration changes with five types of outcome.
    configurations = [
        ("revision", "inspect_source_changes", "The committed source changed.",
         {"source": "a"}, {"source": "b"}),
        ("dataset", "inspect_input_changes", "The training input has a different fingerprint.",
         {"inputs": {"TRAIN": "v1"}}, {"inputs": {"TRAIN": "v2"}}),
        ("library", "inspect_runtime_changes", "The job reported different library versions.",
         {"runtime": {"numpy": "1.26"}}, {"runtime": {"numpy": "2.0"}}),
        ("batch_size", "inspect_parameter_changes", "The only changed setting is the batch size.",
         {"parameters": {"BATCH_SIZE": "32"}}, {"parameters": {"BATCH_SIZE": "64"}}),
    ]
    outcomes = [
        ("precision_drop", {"metrics": {"precision": 0.9}}, {"metrics": {"precision": 0.6}}),
        ("loss_improvement", {"metrics": {"loss": 0.4}}, {"metrics": {"loss": 0.02}}),
        ("timeout", {"log": "ok"}, {"state": "TIMEOUT", "exit_code": "0:15", "log": "time limit"}),
        ("nonzero_exit", {"log": "ok"}, {"state": "FAILED", "exit_code": "1:0", "log": "failed"}),
        ("sample_count", {"metrics": {"score": 1, "n": 30}}, {"metrics": {"score": 1, "n": 20}}),
    ]
    for name, expected, reason, before, after in configurations:
        for outcome, first, second in outcomes:
            yield f"{name}_{outcome}", expected, reason, before | first, after | second

    # With several plausible checks, the labels specify one triage policy, not causation.
    for name, first, second, reason in [
        ("revision_and_library", 0, 2, "Review the code diff before changing the environment."),
        ("revision_and_setting", 0, 3, "Check whether the new revision still reads the setting."),
        ("input_and_library", 1, 2, "Verify the dataset version before testing library effects."),
        ("input_and_setting", 1, 3, "Establish comparable data before tuning the batch size."),
        ("library_and_setting", 2, 3, "Check the runtime before attributing the change to the batch size."),
    ]:
        _, expected, _, left, right = configurations[first]
        _, _, _, extra_left, extra_right = configurations[second]
        yield (name, expected, reason, left | extra_left | {"metrics": {"score": 0.85}},
               right | extra_right | {"metrics": {"score": 0.65}})

    for name, left, right in [
        ("gain_without_change", {"metrics": {"accuracy": 0.61}}, {"metrics": {"accuracy": 0.84}}),
        ("zero_crossing", {"metrics": {"reward": -1}}, {"metrics": {"reward": 0}}),
        ("opposing_metrics", {"metrics": {"p": 0.6, "r": 0.9}}, {"metrics": {"p": 0.9, "r": 0.6}}),
        ("same_log_new_score", {"metrics": {"score": 3}, "log": "ok"}, {"metrics": {"score": 2}, "log": "ok"}),
        ("small_drift", {"metrics": {"error": 0.011}}, {"metrics": {"error": 0.011001}}),
    ]:
        yield name, "repeat_after_run", "Repeat under the same settings to check metric drift.", left, right

    for name, state, code in [
        ("memory_limit", "OUT_OF_MEMORY", "0:9"),
        ("cancelled_job", "CANCELLED", "0:15"),
        ("hardware_loss", "NODE_FAIL", "1:0"),
        ("wall_clock_limit", "TIMEOUT", "0:15"),
        ("failed_process", "FAILED", "2:0"),
    ]:
        yield (name, "inspect_collected_results", "Read the failure log before spending another allocation.",
               {"log": "ok"}, {"log": state, "state": state, "exit_code": code})

    for name, a, b in [
        ("different_hosts", "node-a", "node-b"),
        ("whitespace", "count=3", "count = 3"),
        ("empty_trace", "warning", ""),
        ("line_order", "A\nB", "B\nA"),
        ("embedded_path", "tmp/a", "tmp/b"),
    ]:
        yield (name, "inspect_collected_results", "Compare file contents before rerunning.",
               {"log": a}, {"log": b})

    for name, a, b in [
        ("both_missing", {"collected": False}, {"collected": False}),
        ("later_missing", {"log": "done"}, {"collected": False}),
        ("new_source_no_baseline", {"collected": False}, {"source": "c", "log": "done"}),
    ]:
        yield name, "collect_missing_results", "Obtain the missing collection first.", a, b

    for name, a, b in [
        ("trace_removed", {"log": "trace"}, {}),
        ("trace_added", {}, {"log": "trace"}),
        ("metrics_renamed", {"metrics": {"acc": 1}}, {"metrics": {"accuracy": 1}}),
        ("metric_added", {"metrics": {"acc": 1}}, {"metrics": {"acc": 1, "loss": 0}}),
        ("metric_removed", {"metrics": {"n": 4, "err": 0}}, {"metrics": {"n": 4}}),
    ]:
        yield name, "collect_comparable_results", "Compare matching evidence before a replay.", a, b

    result = {"metrics": {"score": 1}, "log": "ok"}
    for name, first, second in [
        ("new_revision_same_output", {}, {"source": "b"}),
        ("new_seed_same_output", {}, {"parameters": {"SEED": "8"}}),
        ("new_input_same_output", {}, {"inputs": {"TEST": "v2"}}),
        ("runtime_recorded_only", {}, {"runtime": {"python": "3.11"}}),
        ("runtime_change_only", {"runtime": {"python": "3.11"}}, {"runtime": {"python": "3.12"}}),
        ("removed_setting_same_output", {"parameters": {"BATCH": "2"}}, {}),
        ("unchanged_log", {}, {}),
    ]:
        yield name, None, "Recorded outcomes agree. No follow-up is required.", result | first, result | second
