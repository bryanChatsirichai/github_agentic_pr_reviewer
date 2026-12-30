"""The bot's memory of one PR, and the rules for the findings stored in it.

Every Actions run starts on a fresh runner, so the ``ReviewState`` rides inside
each posted review comment as a hidden HTML comment (design section 6.2)::

    🤖 AI Review
    ...visible findings...

    <!-- ai-review-state:v1 {"schema_version":1,"next_id":2,"findings":[...]} -->

In order: rendering, loading and saving that block, then the finding lifecycle,
IDs, snippets, duplicates and filing new findings.
"""

import logging
import os
import re
from collections import Counter
from difflib import SequenceMatcher
from typing import Literal

from github import Github
from github.Repository import Repository
from pydantic import ValidationError

from clients import github
from models.finding import Finding, FindingStatus
from models.review_state import ReviewState
from models.stored_finding import (
    KNOWN_ISSUE_STATUSES,
    MAX_DESCRIPTION_CHARS,
    StoredFinding,
    cut_text,
    finding_number,
    format_finding_id,
)

__all__ = [
    "ALLOWED_TRANSITIONS",
    "BOT_LOGIN_ENV",
    "DEFAULT_BOT_LOGIN",
    "IllegalTransitionError",
    "MAX_STATE_BLOCK_CHARS",
    "STATE_BLOCK_PREFIX",
    "STATE_BLOCK_SUFFIX",
    "StateTooLargeError",
    "allocate_ids",
    "SNIPPET_CONTEXT_LINES",
    "check_transition",
    "cut_snippet",
    "DUPLICATE_LINE_WINDOW",
    "DUPLICATE_TITLE_SIMILARITY",
    "drop_duplicates",
    "file_new_findings",
    "load_memory",
    "parse_state_block",
    "render_state_block",
    "resolve_bot_login",
    "save_memory",
    "transition",
]

logger = logging.getLogger("pr-reviewer.memory")
flow = logging.getLogger("pr-reviewer.flow")

#: Opening of the hidden block. ``v1`` matches ``ReviewState.schema_version``.
STATE_BLOCK_PREFIX = "<!-- ai-review-state:v1 "
STATE_BLOCK_SUFFIX = " -->"

#: Cap on the whole block. Comment bodies max out at 65,536 chars, and the
#: visible review needs the rest.
MAX_STATE_BLOCK_CHARS = 40_000

#: Finished findings — the only ones safe to drop when the block is too big.
_DROPPABLE_STATUSES = (FindingStatus.CLOSED, FindingStatus.REJECTED)

#: Login whose comments may carry state. ``secrets.GITHUB_TOKEN`` posts as
#: ``github-actions[bot]``; a GitHub App would post as ``<app-slug>[bot]``.
DEFAULT_BOT_LOGIN = "github-actions[bot]"

BOT_LOGIN_ENV = "REVIEW_BOT_LOGIN"


class StateTooLargeError(ValueError):
    """The block exceeds the cap even with every droppable finding removed."""


def render_state_block(state: ReviewState) -> str:
    """Render ``state`` as ``<!-- ai-review-state:v1 {json} -->``.

    Over ``MAX_STATE_BLOCK_CHARS``, the oldest closed and rejected findings are
    left out until the block fits. ``next_id`` is kept, so their IDs are never
    reused. Raises ``StateTooLargeError`` when that is not enough: other findings
    are never dropped, because the next run would report them under a new ID.
    """
    findings = list(state.findings)
    droppable = _droppable_oldest_first(findings)

    while True:
        block = _render(state.model_copy(update={"findings": findings}))
        if len(block) <= MAX_STATE_BLOCK_CHARS:
            dropped = len(state.findings) - len(findings)
            if dropped:
                logger.warning(
                    "State block over %d chars: dropped %d oldest "
                    "closed/rejected finding(s)",
                    MAX_STATE_BLOCK_CHARS,
                    dropped,
                )
            return block

        if not droppable:
            raise StateTooLargeError(
                f"state block is {len(block)} chars (cap {MAX_STATE_BLOCK_CHARS}) "
                "with no closed/rejected findings left to drop"
            )
        findings.remove(droppable.pop(0))


def _droppable_oldest_first(findings: list[StoredFinding]) -> list[StoredFinding]:
    """Closed/rejected findings, lowest ID (= oldest) first."""
    droppable = [f for f in findings if f.status in _DROPPABLE_STATUSES]
    return sorted(droppable, key=lambda f: finding_number(f.id))


def _render(state: ReviewState) -> str:
    """Wrap ``state``'s escaped JSON in the block prefix and suffix."""
    payload = _escape_json(state.model_dump_json())
    return f"{STATE_BLOCK_PREFIX}{payload}{STATE_BLOCK_SUFFIX}"


def _escape_json(payload: str) -> str:
    """Write ``<`` and ``>`` as ``\\u003c`` / ``\\u003e``, which decode to the same.

    A snippet containing ``-->`` would otherwise end the HTML comment early and
    spill the rest of the JSON onto the page. Safe on the whole document: JSON
    syntax uses neither character, so they only occur inside strings.
    """
    return payload.replace("<", "\\u003c").replace(">", "\\u003e")


def parse_state_block(body: str) -> ReviewState | None:
    """Return the state hidden in a comment ``body``, or None if it is unusable.

    That is when the block is missing, cut off, or fails validation. Searched
    from the end, since the block comes after the visible review. Its JSON holds
    no raw ``>``, so the first ``-->`` after the prefix is the real end.
    """
    start = body.rfind(STATE_BLOCK_PREFIX)
    if start == -1:
        return None

    payload_start = start + len(STATE_BLOCK_PREFIX)
    end = body.find(STATE_BLOCK_SUFFIX, payload_start)
    if end == -1:
        return None

    try:
        return ReviewState.model_validate_json(body[payload_start:end])
    except ValidationError:
        return None


def resolve_bot_login(bot_login: str | None = None) -> str:
    """The login whose comments carry state: ``bot_login``, else
    ``$REVIEW_BOT_LOGIN``, else ``github-actions[bot]``.

    ``load_memory`` and the developer explanations both ask here, so they agree
    on which comment is the last review.
    """
    return bot_login or os.environ.get(BOT_LOGIN_ENV) or DEFAULT_BOT_LOGIN


def load_memory(
    pr_number: int,
    *,
    repo: Repository | None = None,
    client: Github | None = None,
    bot_login: str | None = None,
) -> ReviewState:
    """Return the latest valid review state for PR #``pr_number``.

    Takes the newest comment by the bot login (``resolve_bot_login``) that holds
    a valid block, or an empty state, which means a full review:

    - Other users' comments don't count: anyone can paste a block.
    - A corrupt block falls back to an older one, so IDs don't restart at
      ``F001``.

    The comment can be edited, so callers still treat the result as untrusted.
    """
    login = resolve_bot_login(bot_login)
    comments = github.get_existing_review_comments(
        pr_number, repo=repo, client=client
    )
    newest_first = sorted(
        comments, key=lambda c: (c["created_at"], c["id"]), reverse=True
    )

    for comment in newest_first:
        if comment["author"] != login:
            continue
        state = parse_state_block(comment["body"])
        if state is not None:
            flow.info(
                "[memory] state from comment #%s: %d finding(s) [%s], reviewed_sha=%s",
                comment["id"],
                len(state.findings),
                _status_counts(state.findings) or "none",
                state.reviewed_sha,
            )
            return state
        logger.warning("Comment #%s has no valid state block", comment["id"])

    flow.info("[memory] no previous state on PR #%s — first review", pr_number)
    return ReviewState()


def save_memory(
    pr_number: int,
    body: str,
    state: ReviewState,
    *,
    repo: Repository | None = None,
    client: Github | None = None,
) -> int:
    """Post the review ``body`` with ``state`` appended; return the comment id.

    Posting is saving: there is no other write, so the stored state always
    matches what the developer saw, and a failed post saves nothing. Raises
    ``StateTooLargeError`` (``render_state_block``) before anything is posted.
    """
    block = render_state_block(state)
    comment_id = github.post_review_comment(
        pr_number, f"{body}\n\n{block}", repo=repo, client=client
    )
    # Logged after the post: only a posted block counts as saved.
    flow.info(
        "[post] comment #%s saved state: %d finding(s) [%s], next_id=%d, "
        "reviewed_sha=%s, base_merge_sha=%s, block %d chars",
        comment_id,
        len(state.findings),
        _status_counts(state.findings) or "none",
        state.next_id,
        state.reviewed_sha,
        state.base_merge_sha,
        len(block),
    )
    return comment_id


def _status_counts(findings: list[StoredFinding]) -> str:
    """``"open=2 resolved=1"`` — statuses with no findings are left out."""
    counts = Counter(f.status for f in findings)
    return " ".join(f"{s.value}={counts[s]}" for s in FindingStatus if counts[s])


#: Every legal status move (design section 6.3); anything else raises.
ALLOWED_TRANSITIONS: dict[FindingStatus, frozenset[FindingStatus]] = {
    FindingStatus.NEW: frozenset({FindingStatus.OPEN}),
    FindingStatus.OPEN: frozenset({FindingStatus.RESOLVED, FindingStatus.REJECTED}),
    FindingStatus.RESOLVED: frozenset({FindingStatus.REOPENED, FindingStatus.VERIFIED}),
    FindingStatus.REOPENED: frozenset({FindingStatus.RESOLVED, FindingStatus.REJECTED}),
    FindingStatus.VERIFIED: frozenset({FindingStatus.CLOSED}),
    FindingStatus.REJECTED: frozenset(),
    FindingStatus.CLOSED: frozenset(),
}


class IllegalTransitionError(ValueError):
    """A status move that ``ALLOWED_TRANSITIONS`` does not permit."""


def check_transition(src: FindingStatus, dst: FindingStatus) -> None:
    """Raise ``IllegalTransitionError`` unless ``src → dst`` is allowed.

    A move to the same status is illegal too: a finding that is still open is
    not moved at all.
    """
    if dst not in ALLOWED_TRANSITIONS[src]:
        raise IllegalTransitionError(f"illegal finding transition {src} → {dst}")


def transition(
    finding: StoredFinding,
    to: FindingStatus,
    *,
    rejected_by: Literal["critic", "developer"] | None = None,
) -> StoredFinding:
    """Return a copy of ``finding`` moved to status ``to``.

    Raises ``IllegalTransitionError`` when that move is not allowed, and
    ``ValidationError`` unless ``rejected_by`` is given exactly when ``to`` is
    ``rejected``: ``model_copy`` would skip that check, so the copy is validated.
    """
    check_transition(finding.status, to)
    fields = finding.model_dump() | {"status": to, "rejected_by": rejected_by}
    return StoredFinding.model_validate(fields)


def allocate_ids(state: ReviewState, count: int) -> tuple[list[str], ReviewState]:
    """Hand out ``count`` new finding IDs, continuing from ``state.next_id``.

    Returns the IDs and a copy of ``state`` with ``next_id`` moved past them.
    The counter only grows, so an ID is never reused, not even one whose finding
    was dropped from the block.
    """
    if count < 0:
        raise ValueError(f"count must be >= 0, got {count}")

    first = state.next_id
    ids = [format_finding_id(n) for n in range(first, first + count)]
    return ids, state.model_copy(update={"next_id": first + count})


#: Lines kept above and below the finding's line: 7 lines in all.
SNIPPET_CONTEXT_LINES = 3


def cut_snippet(
    file_text: str, line: int, context: int = SNIPPET_CONTEXT_LINES
) -> str:
    """Return lines ``line - context`` … ``line + context`` of ``file_text``.

    ``line`` is 1-based. Clamped at both ends of the file; a ``line`` past the
    end gives ``""``. Lines are joined with a plain newline, so a CRLF file
    compares equal to an LF one when ``locate_line`` looks for the snippet.
    """
    if line < 1:
        raise ValueError(f"line numbers start at 1, got {line}")
    if context < 0:
        raise ValueError(f"context must be >= 0, got {context}")

    lines = file_text.splitlines()
    if line > len(lines):
        return ""

    start = max(line - 1 - context, 0)
    return "\n".join(lines[start : line + context])


#: How many lines away a repeat with a merely similar title may be.
DUPLICATE_LINE_WINDOW = 3

#: ``difflib`` ratio two normalised titles need to count as similar. A guess,
#: to tune against real reviewer output: "Input validation missing" vs
#: "Missing input validation" scores 0.67.
DUPLICATE_TITLE_SIMILARITY = 0.6


def drop_duplicates(
    stored: list[StoredFinding], findings: list[Finding]
) -> list[Finding]:
    """Return ``findings`` without the issues that were already reported.

    A finding repeats an earlier one in the same file when the normalised titles
    are equal, or similar and within ``DUPLICATE_LINE_WINDOW`` lines. Earlier
    means stored with a ``KNOWN_ISSUE_STATUSES`` status, or kept before it in
    this batch, since the reviewer sometimes reports one issue twice.

    Snippets are not compared: they are cut around the line the LLM names, so a
    small drift breaks the match. Nearby lines alone are not enough: hiding a
    real bug on the next line is worse than showing a duplicate.
    """
    earlier = [
        (f.file, f.line, _normalise_title(f.title), f.id)
        for f in stored
        if f.status in KNOWN_ISSUE_STATUSES
    ]
    kept: list[Finding] = []
    for finding in findings:
        title = _normalise_title(finding.title)
        match = next(
            (
                label
                for file, line, other, label in earlier
                if file == finding.file
                and _same_issue(finding.line, title, line, other)
            ),
            None,
        )
        if match is not None:
            logger.info(
                "Dropping duplicate of %s: %s:%d %r",
                match,
                finding.file,
                finding.line,
                finding.title,
            )
            continue
        kept.append(finding)
        earlier.append((finding.file, finding.line, title, "a finding in this review"))
    return kept


def _same_issue(line: int, title: str, other_line: int, other_title: str) -> bool:
    """The matching rule of ``drop_duplicates``, for two findings in one file."""
    if title == other_title:
        return True
    return (
        abs(line - other_line) <= DUPLICATE_LINE_WINDOW
        and SequenceMatcher(None, title, other_title).ratio()
        >= DUPLICATE_TITLE_SIMILARITY
    )


def _normalise_title(title: str) -> str:
    """Lowercase, punctuation to spaces, whitespace collapsed."""
    return " ".join(re.sub(r"[^\w\s]", " ", title.lower()).split())


def file_new_findings(
    state: ReviewState,
    findings: list[Finding],
    file_texts: dict[str, str | None],
) -> tuple[list[StoredFinding], ReviewState]:
    """File fresh reviewer ``findings`` into ``state``.

    Each gets the next free ID instead of the LLM's own, status ``open``, and a
    snippet cut from ``file_texts[finding.file]``: the head file, because the LLM
    paraphrases and re-indents code it quotes. Returns the stored findings, in
    the order of ``findings``, and a copy of ``state`` with them appended.

    Bad LLM fields are corrected rather than failing the review: a line below 1
    becomes 1, and a long description is cut. A file without text (None or
    missing) gives an empty snippet, so a later re-check can't locate the code.
    """
    ids, state = allocate_ids(state, len(findings))
    stored: list[StoredFinding] = []
    for finding_id, finding in zip(ids, findings):
        check_transition(FindingStatus.NEW, FindingStatus.OPEN)
        line = finding.line
        if line < 1:
            logger.warning("%s: line %d is below 1, storing 1", finding_id, line)
            line = 1
        file_text = file_texts.get(finding.file)
        snippet = cut_snippet(file_text, line) if file_text is not None else ""
        if not snippet:
            logger.warning(
                "%s: no snippet for %s:%d (file missing at head or line past EOF)",
                finding_id,
                finding.file,
                line,
            )
        stored.append(
            StoredFinding(
                id=finding_id,
                status=FindingStatus.OPEN,
                severity=finding.severity,
                file=finding.file,
                line=line,
                title=finding.title,
                description=cut_text(finding.description, MAX_DESCRIPTION_CHARS),
                confidence=finding.confidence,
                snippet=snippet,
            )
        )
    return stored, state.model_copy(update={"findings": state.findings + stored})
