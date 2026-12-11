"""Parse and validate named experiment settings."""

import re


class ParameterError(Exception):
    """A submitted or recorded experiment parameter is invalid."""


def _valid_name(name: object) -> bool:
    return isinstance(name, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]*", name) is not None


def parse_parameters(declarations: list[str]) -> dict[str, str]:
    parameters = {}
    for declaration in declarations:
        name, separator, value = declaration.partition("=")
        if not separator or not _valid_name(name):
            raise ParameterError("Use --param NAME=VALUE with a name starting with a letter or underscore.")
        if name in parameters:
            raise ParameterError(f"Parameter {name!r} was supplied more than once.")
        parameters[name] = value
    return parameters


def validate_parameters(parameters: object) -> dict[str, str]:
    if not isinstance(parameters, dict) or any(
        not _valid_name(name) or not isinstance(value, str)
        for name, value in parameters.items()
    ):
        raise ParameterError("Recorded parameters must be a mapping of valid names to strings.")
    return parameters
