"""Unit tests for agents.reviewer_agents.parser."""

import json

import pytest

from agents.reviewer_agents.parser import (
    FindingParseError,
    parse_complete_review,
    parse_review,
)

FINDING = {
    "id": "F001",
    "status": "new",
    "severity": "medium",
    "file": "src/JobService.java",
    "line": 82,
    "title": "Page size is not validated",
    "description": "pageSize is read without an upper bound.",
    "confidence": 0.87,
}


def reply(findings=(FINDING,)) -> str:
    """A full-contract reply: {"findings"}."""
    return json.dumps({"findings": list(findings)})


def test_parse_full_contract_reply() -> None:
    assert parse_review(reply()).findings[0].id == "F001"


def test_parse_accepts_a_bare_findings_array() -> None:
    assert parse_review(json.dumps([FINDING])).findings[0].id == "F001"
    assert parse_review("```json\n[]\n```").findings == []


@pytest.mark.parametrize(
    "raw",
    [
        f"```json\n{reply()}\n```",  # markdown code fence
        f"Here are my findings:\n{reply()}\nHope this helps.",  # surrounding prose
        f"I found [one issue]:\n{reply()}",  # brackets in prose before the object
        # Gemini sometimes returns content as a list of blocks; non-text
        # blocks are dropped and text blocks joined, even mid-token.
        [{"type": "thinking", "thinking": "..."}, {"type": "text", "text": reply()}],
        [reply()[:10], reply()[10:]],
    ],
)
def test_parse_repairs_common_llm_quirks(raw) -> None:
    assert len(parse_review(raw).findings) == 1


@pytest.mark.parametrize(
    "raw, error",
    [
        ("[not json at all", "invalid JSON"),
        ("I found no issues, the code looks good.", "invalid JSON"),  # no payload at all
        # Code in a sentence, not an empty findings list: must not pass as clean.
        ("I checked `items[]` and get_user may crash.", "empty array inside other text"),
        ("{}", "missing required key: findings"),
        (reply(findings=[dict(FINDING, confidence=1.5)]), "failed validation"),
    ],
)
def test_parse_rejects_bad_replies(raw, error) -> None:
    with pytest.raises(FindingParseError, match=error):
        parse_review(raw)


# --- parse_complete_review -------------------------------------------------


@pytest.mark.parametrize(
    "raw", [reply(), f"```json\n{reply()}\n```", [{"type": "text", "text": reply()}]]
)
def test_parse_complete_review_accepts_a_whole_review(raw) -> None:
    assert parse_complete_review(raw).findings[0].id == "F001"


@pytest.mark.parametrize(
    "raw",
    [
        "I checked `items[]` and get_user may crash.",
        "[]",
        "{}",  # must not pass as a clean review
        "",
        f"Here is my review: {reply()}",
        reply()[:-5],
    ],
)
def test_parse_complete_review_refuses_anything_else(raw) -> None:
    assert parse_complete_review(raw) is None
