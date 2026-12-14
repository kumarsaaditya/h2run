"""Validate numeric measurements attached to a run."""

from math import isfinite
from pathlib import Path

from .metadata import read_metadata_field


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


def read_metrics(path: Path) -> dict[str, int | float]:
    try:
        values = read_metadata_field(path, "metrics")
    except ValueError as error:
        raise MetricError(f"The metric file {error}.") from error
    return validate_metrics(values)
