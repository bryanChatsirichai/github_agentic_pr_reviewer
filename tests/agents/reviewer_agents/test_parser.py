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


def reply(rating="comment", findings=(FINDING,)) -> str:
    """A full-contract reply: {"overall_rating", "findings"}."""
    return json.dumps({"overall_rating": rating, "findings": list(findings)})


def test_parse_full_contract_reply() -> None:
    result = parse_review(reply("request_changes"))

    assert result.overall_rating == "request_changes"
    assert result.findings[0].id == "F001"


@pytest.mark.parametrize(
    "raw, expected_rating",
    [
        # Bare findings array (old contract): rating derived from severities.
        ("[]", "approve"),
        ("```json\n[]\n```", "approve"),
        (json.dumps([dict(FINDING, severity="low")]), "comment"),
        (json.dumps([dict(FINDING, severity="high")]), "request_changes"),
        # Object without overall_rating: derived the same way.
        (json.dumps({"findings": [FINDING]}), "comment"),
    ],
)
def test_parse_derives_missing_rating(raw, expected_rating) -> None:
    assert parse_review(raw).overall_rating == expected_rating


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
        (reply("excellent"), "overall_rating must be one of"),
        ('{"overall_rating": "approve"}', "missing required key: findings"),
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
        "",
        f"Here is my review: {reply()}",
        reply()[:-5],
    ],
)
def test_parse_complete_review_refuses_anything_else(raw) -> None:
    assert parse_complete_review(raw) is None
