"""Unit tests for orchestrator.judge: plain rules, no LLM and no network."""

import pytest

from models.critic_verdict import CriticVerdict
from models.finding import FindingStatus
from models.stored_finding import StoredFinding
from orchestrator.judge import judge_finding, overall_rating
from tests.helpers import make_stored_finding


def verdict(answer: str) -> CriticVerdict:
    return CriticVerdict(finding_id="F001", answer=answer, reason="line 10 blocks zero")


@pytest.mark.parametrize(
    ("answer", "confidence", "label"),
    [
        # The critic decides, whatever the confidence.
        ("confirmed", 0.10, "normal"),
        ("uncertain", 0.99, "suggestion"),
        # Confidence only counts when the critic can't settle it.
        ("uncertain", 0.70, "suggestion"),
        ("uncertain", 0.69, "weak"),
        (None, 0.90, "normal"),
        (None, 0.89, "suggestion"),
        (None, 0.70, "suggestion"),
        (None, 0.69, "weak"),
    ],
)
def test_label(answer, confidence, label) -> None:
    finding = make_stored_finding(confidence=confidence)

    judged = judge_finding(finding, verdict(answer) if answer else None)

    assert (judged.label, judged.status) == (label, FindingStatus.OPEN)
    assert judged.critic_doubt == ("line 10 blocks zero" if answer == "uncertain" else "")


def test_a_long_doubt_can_still_be_loaded() -> None:
    # Over the field's limit, the saved state could not be read back.
    long = CriticVerdict(finding_id="F001", answer="uncertain", reason="x" * 5_000)
    judged = judge_finding(make_stored_finding(), long)
    assert StoredFinding.model_validate(judged.model_dump()) == judged


def test_a_finding_saved_before_labels_existed_is_normal() -> None:
    old = make_stored_finding().model_dump(exclude={"label", "critic_doubt"})
    assert StoredFinding.model_validate(old).label == "normal"


def test_a_rejected_finding_is_dismissed_with_who_and_why() -> None:
    judged = judge_finding(make_stored_finding(), verdict("rejected"))

    assert (judged.status, judged.rejected_by) == (FindingStatus.REJECTED, "critic")
    assert judged.rejection_reason == "line 10 blocks zero"


@pytest.mark.parametrize(
    ("findings", "rating"),
    [
        ([], "approve"),
        ([dict(severity="medium")], "request_changes"),
        ([dict(severity="low")], "comment"),
        ([dict(severity="critical", label="suggestion")], "comment"),
        ([dict(severity="critical", label="weak")], "approve"),
        ([dict(severity="high", status="reopened")], "request_changes"),
        # Fixed and dismissed findings don't count.
        ([dict(severity="high", status="resolved")], "approve"),
        ([dict(severity="high", status="rejected", rejected_by="critic")], "approve"),
        # The worst one decides.
        ([dict(severity="low"), dict(severity="high")], "request_changes"),
    ],
)
def test_overall_rating(findings, rating) -> None:
    assert overall_rating([make_stored_finding(**f) for f in findings]) == rating
