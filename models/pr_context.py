"""PRContext: the single object every agent consumes.

Only defines the data; ``orchestrator/context_builder.py`` builds it.
"""

from typing import Any, Literal

from pydantic import BaseModel, Field

from models.context_summary import ContextSummary
from models.stored_finding import StoredFinding

#: How ``PRContext.diff`` was chosen (``orchestrator.diff.choose_diff``):
#: the whole PR, only the commits since the last review, or nothing new.
DiffMode = Literal["full", "incremental", "noop"]


class PRContext(BaseModel):
    """Everything an agent needs to review one PR, built once per run."""

    pr_number: int
    title: str
    body: str
    author: str
    base_branch: str
    head_branch: str
    base_sha: str
    head_sha: str
    #: What the reviewer sees, chosen per ``diff_mode``. Empty for ``noop``.
    diff: str
    diff_mode: DiffMode = "full"
    #: ``get_pr_files`` entries. Always the whole PR, whatever ``diff_mode`` is.
    changed_files: list[dict[str, Any]]
    #: ``get_existing_review_comments`` entries.
    existing_comments: list[dict[str, Any]]
    #: Findings from earlier reviews. ``build_context`` leaves it empty; the
    #: ``recheck_previous_findings`` node fills it from the review state.
    #: Untrusted: it was parsed from an editable PR comment.
    previous_findings: list[StoredFinding] = Field(default_factory=list)
    summary: ContextSummary
