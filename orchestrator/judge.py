"""The judge: decides how findings are shown on the PR. Fixed rules, no AI.

``judge_finding`` labels one new finding; ``overall_rating`` turns all open
findings into the PR's result. Examples: ``docs/step-13/step-13-architecture.md``.
"""

from collections.abc import Sequence
from typing import Literal

from models.critic_verdict import CriticVerdict
from models.finding import FindingStatus, Severity
from models.stored_finding import StoredFinding
from orchestrator.explanations import EXPLAINABLE_STATUSES
from orchestrator.memory import transition

Rating = Literal["approve", "comment", "request_changes"]

#: Reviewer confidence needed for each label when the critic could not settle
#: a finding. Below ``SUGGESTION_THRESHOLD`` it is weak.
REPORT_THRESHOLD = 0.90
SUGGESTION_THRESHOLD = 0.70


def judge_finding(finding: StoredFinding, verdict: CriticVerdict | None) -> StoredFinding:
    """Return ``finding`` labelled, or dismissed when the critic rejected it.

    ``verdict`` is None when the critic gave no answer. An uncertain critic
    never leads to ``normal``, however confident the reviewer was.
    """
    answer = verdict.answer if verdict else None
    if answer == "rejected":
        rejected = transition(finding, FindingStatus.REJECTED, rejected_by="critic")
        return rejected.model_copy(update={"rejection_reason": verdict.reason})

    if answer == "confirmed" or (answer is None and finding.confidence >= REPORT_THRESHOLD):
        label = "normal"
    elif finding.confidence >= SUGGESTION_THRESHOLD:
        label = "suggestion"
    else:
        label = "weak"
    doubt = verdict.reason if answer == "uncertain" else ""
    return finding.model_copy(update={"label": label, "critic_doubt": doubt})


def overall_rating(findings: Sequence[StoredFinding]) -> Rating:
    """The PR's result: the worst of its open findings, new and earlier.

    Only a normal finding of medium severity or worse asks for changes, and
    weak findings don't count.
    """
    counted = [f for f in findings if f.status in EXPLAINABLE_STATUSES and f.label != "weak"]
    if any(f.label == "normal" and f.severity is not Severity.LOW for f in counted):
        return "request_changes"
    return "comment" if counted else "approve"
