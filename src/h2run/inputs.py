"""Declare named files and validate their recorded checksums."""

from pathlib import PurePosixPath
import re

from .parameters import valid_name


class InputError(Exception):
    """An input declaration, mapping, or recorded checksum is invalid."""


def parse_input_paths(declarations: list[str]) -> dict[str, str]:
    paths = {}
    for declaration in declarations:
        name, separator, path = declaration.partition("=")
        if (
            not separator or not valid_name(name) or not path.isprintable()
            or not PurePosixPath(path).is_absolute()
        ):
            raise InputError("Use --input NAME=/absolute/cluster/path with a valid input name.")
        if name in paths:
            raise InputError(f"Input {name!r} was supplied more than once.")
        paths[name] = path
    return paths


def validate_input_digests(digests: object) -> dict[str, str]:
    if not isinstance(digests, dict) or any(
        not valid_name(name) or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)
        for name, digest in digests.items()
    ):
        raise InputError("The receipt does not contain valid SHA-256 checksums for its declared inputs.")
    return digests


def check_input_mapping(paths: dict[str, str], expected: dict[str, str]) -> None:
    missing = expected.keys() - paths.keys()
    unexpected = paths.keys() - expected.keys()
    if missing or unexpected:
        details = []
        if missing:
            details.append("missing " + ", ".join(sorted(missing)))
        if unexpected:
            details.append("unexpected " + ", ".join(sorted(unexpected)))
        raise InputError("Supply cluster paths for the original inputs with --input (" + ", ".join(details) + ").")
