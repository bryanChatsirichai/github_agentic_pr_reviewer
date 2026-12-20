"""``ReviewGraphState``: the data LangGraph passes between the review graph's nodes."""

from pathlib import Path

from pydantic import BaseModel, Field

from models.critic_verdict import CriticVerdict
from models.pr_context import PRContext
from models.review_result import ReviewResult
from models.review_state import ReviewState
from orchestrator.judge import Rating


class ReviewGraphState(BaseModel):
    """Data passed between the nodes of one run; discarded when it ends.

    Not the bot's saved review: that is ``review_state``, read from and
    written to the hidden block in the bot's PR comment.

    LangGraph rebuilds this model before every node, so a wrong type a node
    returns surfaces at the *next* node as pydantic's ``ValidationError``
    (not caught by ``main``: a traceback, no ``[failed]`` line), and a value
    pydantic can convert is converted silently (a list becomes a set).
    """

    pr_number: int
    #: Folder for the reviewed repo, empty until ``run_logic_reviewer`` downloads
    #: into it; None when that failed. ``run_review`` deletes it after the run.
    repo_folder: Path | None = None
    #: The bot's saved findings, statuses and reviewed SHAs. Empty before
    #: ``load_review_state`` and on a PR's first review.
    review_state: ReviewState = Field(default_factory=ReviewState)
    pr_context: PRContext | None = None
    #: The bot's inline threads by finding ID. None = could not be read,
    #: which is not "no threads": thread actions are then skipped.
    finding_threads: dict[str, dict] | None = None
    #: Head file contents fetched so far, by path (see ``_fetch_head_file_texts``).
    head_file_texts: dict[str, str | None] = Field(default_factory=dict)
    #: Files holding a finding the re-check got no answer for.
    recheck_unanswered_files: set[str] = Field(default_factory=set)
    #: The reviewer's result; after ``dedupe_and_file_new_findings``, only the
    #: new findings, with their stored IDs and lines.
    review_result: ReviewResult | None = None
    #: The critic's answers by finding ID. A finding without one is missing.
    critic_answers: dict[str, CriticVerdict] = Field(default_factory=dict)
    #: How often the critic has run, compared with ``MAX_REVIEW_ITERATIONS``.
    critic_runs: int = 0
    #: What the reviewer found about the critic's latest doubts, by finding ID.
    #: The critic's next run checks only these findings. Empty on its first run.
    critic_evidence: dict[str, str] = Field(default_factory=dict)
    #: The PR's result, set by ``judge_findings``.
    overall_rating: Rating | None = None
