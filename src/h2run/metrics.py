"""Validate numeric measurements attached to a run."""

import json
from math import isfinite
from pathlib import Path


class MetricError(Exception):
    """A requested measurement file or saved metric is invalid."""


def validate_metrics(values: object) -> dict[str, int | float]:
    if not isinstance(values, dict):
        raise MetricError("Metrics must be an object of names and finite numbers.")
    for name, value in values.items():
        if not isinstance(name, str) or not name.strip() or not name.isprintable():
            raise MetricError("Metric names must be nonempty printable strings.")
        if type(value) is int or (type(value) is float and isfinite(value)):
            continue
        raise MetricError(f"Metric {name!r} must be a finite number.")
    return values


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise MetricError("The metric file contains duplicate JSON keys.")
    return result


def read_metrics(path: Path) -> dict[str, int | float]:
    try:
        document = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_object)
    except ValueError as error:
        raise MetricError("The requested metric file is not valid JSON.") from error
    if not isinstance(document, dict) or "metrics" not in document:
        raise MetricError("The metric file must contain a metrics object.")
    return validate_metrics(document["metrics"])
