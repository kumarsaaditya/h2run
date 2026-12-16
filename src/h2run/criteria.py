"""Load shareable verification criteria."""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .metadata import read_json_document


class CriteriaError(Exception):
    """A verification criteria file is invalid."""


@dataclass(frozen=True)
class VerificationCriteria:
    outputs: list[str]
    metrics: dict[str, Decimal]
    inputs: list[str]
    runtime: list[str]

    def as_document(self) -> dict:
        return {
            "schema_version": 1,
            "outputs": self.outputs,
            "metrics": {name: str(value) for name, value in self.metrics.items()},
            "inputs": self.inputs,
            "runtime": self.runtime,
        }


def parse_tolerance(value: str) -> Decimal:
    message = "must be a finite nonnegative decimal"
    try:
        tolerance = Decimal(value)
    except InvalidOperation as error:
        raise ValueError(message) from error
    if not tolerance.is_finite() or tolerance < 0:
        raise ValueError(message)
    return tolerance


def _valid_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip()) and value.isprintable()


def _names(document: dict, field: str) -> list[str]:
    values = document.get(field, [])
    if not isinstance(values, list) or any(not isinstance(value, str) or not value for value in values):
        raise CriteriaError(f"Criteria field {field!r} must be an array of nonempty strings.")
    return values


def read_criteria(path: Path) -> VerificationCriteria:
    try:
        document = read_json_document(path)
    except ValueError as error:
        raise CriteriaError(f"The criteria file {error}.") from error
    return parse_criteria(document)


def parse_criteria(document: object) -> VerificationCriteria:
    version = document.get("schema_version") if isinstance(document, dict) else None
    if type(version) is not int or version != 1:
        raise CriteriaError("The criteria file must specify schema_version 1.")

    unknown = document.keys() - {"schema_version", "outputs", "metrics", "inputs", "runtime"}
    if unknown:
        fields = ", ".join(repr(field) for field in sorted(unknown))
        raise CriteriaError(f"Unknown criteria fields: {fields}.")

    outputs = _names(document, "outputs")
    entries = document.get("metrics", {})
    if not isinstance(entries, dict):
        raise CriteriaError("Criteria field 'metrics' must map metric names to decimal strings.")
    metrics = {}
    for name, value in entries.items():
        if not _valid_text(name) or not isinstance(value, str):
            raise CriteriaError("Criteria field 'metrics' must map metric names to decimal strings.")
        try:
            metrics[name] = parse_tolerance(value)
        except ValueError as error:
            raise CriteriaError(f"The tolerance for {name!r} {error}.") from error
    if not outputs and not metrics:
        raise CriteriaError("The criteria file must include at least one output or metric check.")

    return VerificationCriteria(outputs, metrics, _names(document, "inputs"), _names(document, "runtime"))
