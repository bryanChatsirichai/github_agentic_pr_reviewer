"""CriticVerdict: the critic's answer about one finding.

``CriticReview`` is the schema passed to ``with_structured_output``, so the
docstrings and field ``description``s of both classes are sent to the LLM.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from models.stored_finding import MAX_REJECTION_REASON_CHARS, cut_text


class CriticVerdict(BaseModel):
    """Whether one finding holds up against the code, and why."""

    model_config = ConfigDict(frozen=True)

    finding_id: str = Field(description="ID of the finding, copied as given, such as F002.")
    answer: Literal["confirmed", "rejected", "uncertain"] = Field(
        description=(
            "confirmed: the code shows the problem can happen. rejected: the "
            "code proves the finding wrong. uncertain: neither could be proven."
        )
    )
    reason: str = Field(
        description=(
            "One sentence, under 300 characters. For rejected, name the code "
            "that proves it, with file and line. For uncertain, say what could "
            "not be found out."
        )
    )

    @field_validator("reason")
    @classmethod
    def _one_short_line(cls, reason: str) -> str:
        """Fit the LLM's text for the log line, the comment and the saved state."""
        return cut_text(" ".join(reason.split()), MAX_REJECTION_REASON_CHARS)


class CriticReview(BaseModel):
    """The critic's answers, one per finding it was asked about."""

    model_config = ConfigDict(frozen=True)

    verdicts: list[CriticVerdict] = Field(
        description='One entry for every finding under "Findings to check".'
    )
