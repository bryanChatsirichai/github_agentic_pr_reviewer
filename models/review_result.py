"""ReviewResult — what one reviewer agent found in one PR.

It is the schema passed to ``with_structured_output``, so the field
``description`` is sent to the reviewer LLM as guidance. The PR's overall
rating is not part of it: the judge sets that (``orchestrator/judge.py``).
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
