"""ReviewResult: what one reviewer agent found in one PR.

The schema passed to ``with_structured_output``, so its docstring and field
``description`` are sent to the LLM. The PR's overall rating is not part of it:
the judge sets that (``orchestrator/judge.py``).
"""

from pydantic import BaseModel, ConfigDict, Field

from models.finding import Finding


class ReviewResult(BaseModel):
    """The findings of one review pass."""

    model_config = ConfigDict(frozen=True)

    # Required: with a default, an empty reply ({}) would pass as a clean review.
    findings: list[Finding] = Field(
        description="Issues you can point to a file and line for; empty if none."
    )
