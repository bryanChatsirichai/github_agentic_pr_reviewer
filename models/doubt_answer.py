"""DoubtAnswer: the reviewer's answer to the critic's doubt about one finding.

``DoubtAnswers`` is the schema passed to ``with_structured_output``, so the
docstrings and field ``description``s of both classes are sent to the LLM.
"""

from pydantic import BaseModel, ConfigDict, Field, field_validator

from models.stored_finding import cut_text

#: Cap on the evidence: a few facts from the code, not a second review.
MAX_EVIDENCE_CHARS = 600


class DoubtAnswer(BaseModel):
    """What the code says about one doubt."""

    model_config = ConfigDict(frozen=True)

    finding_id: str = Field(description="ID of the finding, copied as given, such as F002.")
    evidence: str = Field(
        description=(
            "One to three sentences, under 600 characters: what the code shows "
            "about the doubt, for or against the finding, with file and line."
        )
    )

    @field_validator("evidence")
    @classmethod
    def _one_short_line(cls, evidence: str) -> str:
        """Fit the LLM's text for the log line and the critic's prompt."""
        return cut_text(" ".join(evidence.split()), MAX_EVIDENCE_CHARS)


class DoubtAnswers(BaseModel):
    """The answers; a doubt without any facts about it is left out."""

    model_config = ConfigDict(frozen=True)

    answers: list[DoubtAnswer] = Field(
        description="One entry for every doubt you found facts about; empty if none."
    )
