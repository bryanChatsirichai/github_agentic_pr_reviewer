"""Parse the reviewer LLM's reply into a ``ReviewResult``.

The prompt asks for ``{"findings": [...]}``, but models wrap it in code fences
or prose, or reply with a bare array. Those are repaired. Anything else raises
``FindingParseError``, and ``Reviewer`` then retries once.
"""

import json

from pydantic import ValidationError

from models.finding import Finding
from models.review_result import ReviewResult

__all__ = ["FindingParseError", "parse_complete_review", "parse_review"]


class FindingParseError(Exception):
    """Reviewer output could not be parsed into a ReviewResult."""


def parse_review(raw: str | list) -> ReviewResult:
    """Parse ``AIMessage.content`` into a ``ReviewResult``, repairing it if needed.

    Raises ``FindingParseError`` with the reason when it can't be repaired.
    """
    reply = _strip_code_fences(_content_to_text(raw)).strip()
    text = _extract_json_payload(reply)
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise FindingParseError(f"invalid JSON: {exc.msg} at pos {exc.pos}") from exc

    if isinstance(data, list):
        # Prose mentioning code such as `items[]` must not pass as a clean review.
        if not data and text != reply:
            raise FindingParseError("empty array inside other text is not a review")
        return ReviewResult(findings=_validate(data))
    if not isinstance(data, dict):
        raise FindingParseError(
            f"expected a JSON object with findings, got {type(data).__name__}"
        )

    if "findings" not in data:
        raise FindingParseError("missing required key: findings")
    return ReviewResult(findings=_validate(data["findings"]))


def parse_complete_review(raw: str | list) -> ReviewResult | None:
    """Return the reply as a review only if all of it is one, else None.

    For replies that may still be prose: ``parse_review`` picks JSON out of
    any text, so it could take an example in a sentence for the answer.
    """
    try:
        return ReviewResult.model_validate_json(_strip_code_fences(_content_to_text(raw)))
    except ValidationError:
        return None


def _validate(data: object) -> list[Finding]:
    """Validate a findings array, raising FindingParseError on any issue."""
    if not isinstance(data, list):
        raise FindingParseError(
            f"findings must be a JSON array, got {type(data).__name__}"
        )
    try:
        return [Finding.model_validate(item) for item in data]
    except ValidationError as exc:
        first = exc.errors()[0]
        raise FindingParseError(
            f"finding {first.get('loc')} failed validation: {first['msg']}"
        ) from exc


def _content_to_text(raw: str | list) -> str:
    """Flatten ``AIMessage.content`` into a plain string.

    It is a string or a list of content blocks; Gemini returns the list form
    intermittently. Non-text blocks (thinking, tool calls) are dropped.
    """
    if isinstance(raw, str):
        return raw
    parts: list[str] = []
    for block in raw:
        if isinstance(block, str):
            parts.append(block)
        elif isinstance(block, dict) and block.get("type") == "text":
            parts.append(block.get("text", ""))
    return "".join(parts)


def _strip_code_fences(text: str) -> str:
    """Drop a ``` / ```json fence wrapper if the whole reply is fenced."""
    stripped = text.strip()
    if not stripped.startswith("```"):
        return text
    lines = stripped.splitlines()
    # The closing fence can be missing.
    if lines[-1].strip().startswith("```"):
        lines = lines[:-1]
    return "\n".join(lines[1:])


def _extract_json_payload(text: str) -> str:
    """Slice out the JSON object or array, dropping the prose around it.

    Tries the one that opens first, then the other, so that brackets in prose
    ("I found [one issue].") don't hide the object after them. If neither
    parses, returns the first, so the caller reports its JSON error.
    """
    obj_start, arr_start = text.find("{"), text.find("[")
    obj = text[obj_start : text.rfind("}") + 1] if obj_start != -1 else ""
    arr = text[arr_start : text.rfind("]") + 1] if arr_start != -1 else ""
    if obj_start != -1 and (arr_start == -1 or obj_start < arr_start):
        candidates = (obj, arr)
    else:
        candidates = (arr, obj)
    for candidate in candidates:
        try:
            json.loads(candidate)
        except json.JSONDecodeError:
            continue
        return candidate
    return candidates[0] or text
