"""Read and validate metadata reported by a job."""

import json
from pathlib import Path


class RuntimeMetadataError(Exception):
    """A runtime report or recorded software version is invalid."""


def _unique_object(pairs: list[tuple[str, object]]) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("contains duplicate JSON keys")
    return result


def decode_json_document(raw: str | bytes) -> object:
    try:
        return json.loads(raw, object_pairs_hook=_unique_object)
    except (UnicodeError, json.JSONDecodeError) as error:
        raise ValueError("is not valid JSON") from error


def read_json_document(path: Path) -> object:
    try:
        raw = path.read_text(encoding="utf-8")
    except UnicodeError as error:
        raise ValueError("is not valid JSON") from error
    return decode_json_document(raw)


def read_metadata_field(path: Path, field: str) -> object:
    document = read_json_document(path)
    if not isinstance(document, dict) or field not in document:
        raise ValueError(f"must contain a {field} object")
    return document[field]


def _version_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip()) and value.isprintable()


def validate_runtime(values: object) -> dict[str, str]:
    if not isinstance(values, dict) or any(
        not _version_text(name) or not _version_text(version) for name, version in values.items()
    ):
        raise RuntimeMetadataError("Runtime metadata must map software names to nonempty printable strings.")
    return values


def read_runtime(path: Path) -> dict[str, str]:
    try:
        values = read_metadata_field(path, "runtime")
    except ValueError as error:
        raise RuntimeMetadataError(f"The runtime file {error}.") from error
    return validate_runtime(values)
