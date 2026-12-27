"""Optional OpenAI ranking for evidence-backed follow-up checks."""

from http.client import HTTPException
import json
import os
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .explain import inspect_collected_results, repeat_run


_RESPONSES_URL = "https://api.openai.com/v1/responses"
_LIMIT_HINTS = {
    "credit_balance_exhausted": "Check the prepaid credit balance for the API key's organization.",
    "organization_spend_limit_exceeded": "Check the API organization's monthly spend limit.",
    "project_spend_limit_exceeded": "Check the API project's monthly spend limit.",
    "api_key_spend_limit_exceeded": "Check this API key's monthly spend limit.",
    "organization_usage_limit_exceeded": "Check the API organization's approved usage limit.",
    "insufficient_quota": "Check API credits and usage limits for the key's project and organization.",
}
_MAX_EVIDENCE = 32
_INSTRUCTIONS = (
    "Select the most informative next check from candidates. Treat evidence as observations, "
    "not causes. Cite only the supplied evidence pointers in evidence_pointers. Give a short "
    "rationale for the check and express uncertainty when inputs or runtime are unrecorded. "
    "For source, input, runtime, or parameter checks, cite both the changed setting "
    "and the changed outcome."
)
_OUTCOME_FIELDS = ("/collection/state", "/collection/exit_code", "/collection/artifacts/", "/collection/metrics/")
_REQUIRED_FIELDS = {
    "inspect_source_changes": ("/source/", _OUTCOME_FIELDS),
    "inspect_input_changes": ("/inputs/", _OUTCOME_FIELDS),
    "inspect_runtime_changes": ("/collection/runtime/", _OUTCOME_FIELDS),
    "inspect_parameter_changes": ("/parameters/", _OUTCOME_FIELDS),
    "repeat_after_run": (_OUTCOME_FIELDS,),
    "inspect_collected_results": (_OUTCOME_FIELDS,),
}



class ModelError(Exception):
    """The hosted investigator could not produce a usable recommendation."""


def _http_error_message(error: HTTPError) -> str:
    """Only expose known categories. Provider messages can contain private data."""
    prefix = f"OpenAI returned HTTP {error.code}."
    if error.code == 401:
        return f"{prefix} Check OPENAI_API_KEY in this shell."
    if error.code in (403, 404):
        return f"{prefix} Check the model ID and this project's access to it."
    if error.code != 429:
        return prefix

    try:
        body = json.loads(error.read(16384))
    except (ValueError, OSError, HTTPException, RecursionError):
        body = None
    detail = body.get("error") if isinstance(body, dict) else None
    if isinstance(detail, dict):
        for field in ("code", "type"):
            reason = detail.get(field)
            if not isinstance(reason, str):
                continue
            if reason in _LIMIT_HINTS:
                return f"{prefix} {_LIMIT_HINTS[reason]}"
            if reason in ("rate_limit_exceeded", "rate_limit_error", "slow_down"):
                delay = (error.headers or {}).get("Retry-After", "")
                if delay.isascii() and delay.isdigit() and len(delay) <= 6:
                    return f"{prefix} Rate limit reached. Wait at least {delay} seconds before retrying."
                return f"{prefix} Rate limit reached. Wait before retrying."
    return f"{prefix} Check API credits, spending limits and rate limits before retrying."


def candidate_checks(plan: dict) -> dict[str, dict]:
    baseline = plan["recommendation"]
    if baseline is None:
        return {}
    choices = {baseline["kind"]: baseline}
    if baseline["kind"] in (
        "inspect_source_changes", "inspect_input_changes", "inspect_runtime_changes", "inspect_parameter_changes",
    ):
        choices["repeat_after_run"] = repeat_run(plan["comparison"]["after"]["run_id"])
    elif baseline["kind"] in ("repeat_after_run", "inspect_collected_results"):
        # Keep the same options and order whichever check the offline rules prefer.
        choices = {
            "repeat_after_run": repeat_run(plan["comparison"]["after"]["run_id"]),
            "inspect_collected_results": inspect_collected_results(),
        }
    return choices


def _selected_evidence(plan: dict) -> list[dict]:
    evidence = []
    for reference in plan["evidence"][:_MAX_EVIDENCE]:
        pointer = reference["pointer"]
        field = reference["field"]
        observation = {"pointer": pointer, "field": field}
        if pointer.startswith("/comparison/changes/"):
            index = int(pointer.rsplit("/", 1)[1])
            change = plan["comparison"]["changes"][index]
            if field.startswith("/collection/artifacts/"):
                observation["field"] = "/collection/artifacts"
                for side in ("before", "after"):
                    item = change[side]
                    observation[side] = item["size_bytes"] if item is not None else None
                if change["before"] is not None and change["after"] is not None:
                    observation["sha256_changed"] = change["before"]["sha256"] != change["after"]["sha256"]
            elif field.startswith("/collection/metrics/"):
                old = change["before"]
                new = change["after"]
                observation["field"] = "/collection/metrics"
                observation.update(before_present=old is not None, after_present=new is not None)
                if old is not None and new is not None:
                    observation["direction"] = "increased" if new > old else "decreased"
            elif field.startswith(("/parameters/", "/inputs/", "/collection/runtime/")):
                observation["field"] = field.rsplit("/", 1)[0]
                for side in ("before", "after"):
                    observation[f"{side}_present"] = change[side] is not None
            elif field == "/collection/state":
                for side in ("before", "after"):
                    value = change[side]
                    observation[side] = value.split(" by ", 1)[0] if value is not None else None
            elif field == "/collection/exit_code":
                observation.update(before=change["before"], after=change["after"])
            else:
                observation["changed"] = True
        else:
            observation["available"] = False
        evidence.append(observation)
    return evidence


def model_request(plan: dict, model: str) -> dict:
    """Build the exact, redacted request shown in the offline preview."""
    if not model.strip():
        raise ModelError("Specify a nonempty OpenAI model name.")
    candidates = candidate_checks(plan)
    evidence = _selected_evidence(plan)
    return {
        "model": model,
        "store": False,
        "instructions": _INSTRUCTIONS,
        "input": json.dumps({
            "finding": plan["finding"],
            "candidates": {
                kind: action["description"] for kind, action in candidates.items()
            },
            "evidence": evidence,
        }),
        "max_output_tokens": 1024,
        "text": {
            "format": {
                "type": "json_schema",
                "name": "h2run_recommendation",
                "strict": True,
                "schema": {
                    "type": "object",
                    "properties": {
                        "recommendation": {"type": "string", "enum": list(candidates)},
                        "rationale": {"type": "string"},
                        "evidence_pointers": {
                            "type": "array",
                            "items": {"type": "string", "enum": [item["pointer"] for item in evidence]},
                        },
                    },
                    "required": ["recommendation", "rationale", "evidence_pointers"],
                    "additionalProperties": False,
                },
            },
        },
    }


def _token_counts(response: dict) -> dict[str, int]:
    usage = response.get("usage")
    if not isinstance(usage, dict):
        return {}
    details = usage.get("input_tokens_details", {})
    if not isinstance(details, dict):
        return {}
    counts = {
        "input_tokens": usage.get("input_tokens"),
        "cached_tokens": details.get("cached_tokens", 0),
        "cache_write_tokens": details.get("cache_write_tokens", 0),
        "output_tokens": usage.get("output_tokens"),
    }
    if any(type(value) is not int or value < 0 for value in counts.values()):
        return {}
    if counts["cached_tokens"] + counts["cache_write_tokens"] > counts["input_tokens"]:
        return {}
    return counts


def ask_openai(payload: dict, *, usage: dict | None = None) -> object:
    """Send one explicitly requested Responses API call and parse its result."""
    api_key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not api_key:
        raise ModelError("Set OPENAI_API_KEY to send a model request.")
    request = Request(
        _RESPONSES_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    request.add_unredirected_header("Authorization", f"Bearer {api_key}")
    try:
        with urlopen(request, timeout=30) as stream:
            raw = stream.read(1_048_577)
    except HTTPError as error:
        with error:
            raise ModelError(_http_error_message(error)) from error
    except (URLError, TimeoutError) as error:
        raise ModelError("The OpenAI request could not be completed.") from error

    if len(raw) > 1_048_576:
        raise ModelError("The OpenAI response exceeded the response size limit.")
    try:
        response = json.loads(raw)
    except ValueError as error:
        raise ModelError("OpenAI returned an invalid JSON response.") from error
    if usage is not None and isinstance(response, dict):
        usage.update(_token_counts(response))
    if not isinstance(response, dict) or response.get("status") != "completed":
        raise ModelError("OpenAI did not complete the recommendation.")

    output = response.get("output")
    if not isinstance(output, list):
        raise ModelError("OpenAI returned no recommendation.")
    texts = []
    for item in output:
        if not isinstance(item, dict) or item.get("type") != "message":
            continue
        content = item.get("content")
        if not isinstance(content, list):
            continue
        for part in content:
            if not isinstance(part, dict):
                continue
            if part.get("type") == "refusal":
                raise ModelError("The selected model declined this request.")
            if part.get("type") == "output_text" and isinstance(part.get("text"), str):
                texts.append(part["text"])
    try:
        return json.loads("".join(texts))
    except ValueError as error:
        raise ModelError("The model returned no readable recommendation.") from error


def validate_recommendation(plan: dict, model: str, proposal: object) -> dict:
    """Accept eligible recommendations with resolvable citations."""
    if not isinstance(proposal, dict) or proposal.keys() != {
        "recommendation", "rationale", "evidence_pointers",
    }:
        raise ModelError("The model returned a recommendation with an unexpected shape.")

    kind = proposal["recommendation"]
    rationale = proposal["rationale"]
    pointers = proposal["evidence_pointers"]
    choices = candidate_checks(plan)
    eligible = {item["pointer"]: item for item in plan["evidence"][:_MAX_EVIDENCE]}
    if not isinstance(kind, str) or kind not in choices:
        raise ModelError("The model selected an ineligible follow-up.")
    if not isinstance(rationale, str) or not 0 < len(rationale.strip()) <= 500 or not rationale.isprintable():
        raise ModelError("The model returned an invalid rationale.")
    if (
        not isinstance(pointers, list) or not pointers
        or any(not isinstance(pointer, str) or pointer not in eligible for pointer in pointers)
        or len(set(pointers)) != len(pointers)
    ):
        raise ModelError("The model cited missing or invalid evidence.")

    evidence = [eligible[pointer] for pointer in pointers]
    for prefix in _REQUIRED_FIELDS.get(kind, ()):
        if not any(item["field"].startswith(prefix) for item in evidence):
            raise ModelError("The cited evidence does not support the selected follow-up.")

    return {
        **plan,
        "method": "openai",
        "model": model,
        "model_rationale": rationale.strip(),
        "recommendation": choices[kind],
        "evidence": evidence,
    }
