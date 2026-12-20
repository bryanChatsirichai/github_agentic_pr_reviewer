"""StoredFinding: one finding as kept in ``ReviewState``, plus the finding-ID
helpers and the set of statuses that count as already reported.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from models.finding import FindingStatus, Severity

# Caps on stored text. Comment bodies max out at 65,536 chars, and the visible
# review shares that budget with the state block.
MAX_DESCRIPTION_CHARS = 1_000
#: Also for the critic's doubt.
MAX_REJECTION_REASON_CHARS = 300

#: ``F001`` … ``F999``, then ``F1000``.
_ID_PATTERN = r"^F\d{3,}$"

#: Statuses of findings that count as already reported: the reviewer is
#: shown them and must not repeat them, and repeats are dropped. ``verified``
#: and ``closed`` are left out — their fix was confirmed, so if the issue
#: comes back it is a new finding.
KNOWN_ISSUE_STATUSES = frozenset(
    {
        FindingStatus.OPEN,
        FindingStatus.REOPENED,
        FindingStatus.RESOLVED,
        FindingStatus.REJECTED,
    }
)


def cut_text(text: str, max_chars: int) -> str:
    """Return ``text`` cut to ``max_chars``, ending in ``…`` when cut."""
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 1].rstrip() + "…"


def finding_number(finding_id: str) -> int:
    """Return the numeric part of a finding ID: ``"F007"`` → ``7``."""
    return int(finding_id[1:])


def format_finding_id(number: int) -> str:
    """Return the finding ID for ``number``: ``7`` → ``"F007"``."""
    if number < 1:
        raise ValueError(f"finding numbers start at 1, got {number}")
    return f"F{number:03d}"


class StoredFinding(BaseModel):
    """One finding as kept in the state block: the LLM's ``Finding`` fields, plus
    some that only the orchestrator may fill in.

    Invariants (checked on load):

    - ``status`` is never ``new``;
    - ``rejected_by`` is set exactly when ``status`` is ``rejected``.
    """

    model_config = ConfigDict(extra="forbid")

    #: Stays the same across commits.
    id: str = Field(pattern=_ID_PATTERN)

    #: The lifecycle is in design section 6.3.
    status: FindingStatus

    #: Who dismissed the finding.
    rejected_by: Literal["critic", "developer"] | None = None

    severity: Severity

    file: str

    line: int = Field(ge=1)

    title: str

    description: str = Field(max_length=MAX_DESCRIPTION_CHARS)

    #: Reviewer certainty in [0.0, 1.0]. The judge uses it when the critic
    #: could not settle the finding.
    confidence: float = Field(ge=0.0, le=1.0)

    # Filled in by the orchestrator, never by the LLM.

    #: Code around ``line`` in the head file. The re-check looks for it in the
    #: new code.
    snippet: str = ""

    #: Always None: threads are found by marker. Kept because every saved block
    #: contains it, and unknown fields are refused.
    thread_id: int | None = None

    #: Logins whose explanation got the finding dismissed.
    explained_by: list[str] = Field(default_factory=list)

    #: Why the finding was dismissed, in one line, from the explanation judge or
    #: the critic.
    rejection_reason: str = Field(default="", max_length=MAX_REJECTION_REASON_CHARS)

    #: How the finding is shown (``orchestrator/judge.py``). Set once, when it
    #: is filed. Findings saved before labels existed load as ``normal``.
    label: Literal["normal", "suggestion", "weak"] = "normal"

    #: Why the critic was uncertain; "" when it was not.
    critic_doubt: str = Field(default="", max_length=MAX_REJECTION_REASON_CHARS)

    @model_validator(mode="after")
    def _check_status(self) -> "StoredFinding":
        """Enforce the status invariants listed in the class docstring."""
        if self.status is FindingStatus.NEW:
            raise ValueError("'new' is transient and must not be stored")

        is_rejected = self.status is FindingStatus.REJECTED
        has_rejecter = self.rejected_by is not None
        if is_rejected != has_rejecter:
            raise ValueError(
                "rejected_by must be set exactly when status is 'rejected'"
            )
        return self
