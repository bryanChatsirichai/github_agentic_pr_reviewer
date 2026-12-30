"""RecheckVerdict: the re-check LLM's answer about one previous finding.

The schema passed to ``with_structured_output``, so its docstring and field
``description``s are sent to the LLM. It asks a yes/no question, not for a
status, so the LLM cannot ask for a move the lifecycle table forbids.
"""

from pydantic import BaseModel, ConfigDict, Field


class RecheckVerdict(BaseModel):
    """Whether a previously reported defect is still present at head."""

    model_config = ConfigDict(frozen=True)

    issue_present: bool = Field(
        description=(
            "True if the defect described by the finding is still in the "
            "current code (even if moved or reformatted); false if it was "
            "fixed or the code containing it was removed."
        )
    )
    reason: str = Field(
        description="One sentence pointing at the code that shows the answer."
    )
