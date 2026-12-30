"""Inline review threads: pure helpers, no GitHub calls.

Decides where a finding's inline comment can go, and which actions bring the
PR's threads in line with the review state. ``graph/nodes.py`` carries them out.
"""

import re
from dataclasses import dataclass, field
from typing import Any

from models.finding import FindingStatus
from models.stored_finding import StoredFinding
from orchestrator.comment import label_marks

#: Statuses whose finding should have an open thread on its line.
_OPEN_STATUSES = frozenset({FindingStatus.OPEN, FindingStatus.REOPENED})

#: Links a thread to its finding without storing thread ids in the state.
_FINDING_MARKER = re.compile(r"<!-- ai-review-finding:(F\d{3,}) -->")

#: A unified-diff hunk header's new side: "@@ -a,b +c,d @@" → c (and d).
#: A missing ",d" means a one-line hunk.
_HUNK_NEW_SIDE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", re.MULTILINE)


def commentable_lines(changed_files: list[dict[str, Any]]) -> dict[str, set[int]]:
    """Map each file to the head-side lines an inline comment may target.

    Those are the added and context lines of its hunks; GitHub rejects the whole
    review with 422 for any other. Pass the whole PR's ``get_pr_files`` entries
    also on incremental runs, since GitHub checks against the whole PR diff.
    Files without such a line (deleted, binary, pure renames) are left out.
    """
    lines: dict[str, set[int]] = {}
    for f in changed_files:
        new_side: set[int] = set()
        for match in _HUNK_NEW_SIDE.finditer(f.get("patch") or ""):
            start = int(match.group(1))
            count = int(match.group(2) or 1)
            new_side.update(range(start, start + count))
        if new_side:
            lines[f["filename"]] = new_side
    return lines


def finding_marker(finding_id: str) -> str:
    """The hidden tag that links an inline comment to ``finding_id``."""
    return f"<!-- ai-review-finding:{finding_id} -->"


def threads_by_finding(
    threads: list[dict[str, Any]], bot_login: str
) -> dict[str, dict[str, Any]]:
    """Map finding ids to their review thread (``get_review_threads`` entries).

    A thread counts only when ``bot_login`` wrote its first comment and that
    carries the marker, because anyone can type the marker. If several threads
    claim one finding, the one started last wins.
    """
    found: dict[str, dict[str, Any]] = {}
    for thread in sorted(threads, key=_started_at):
        if not thread["comments"]:
            continue
        first = thread["comments"][0]
        if first["author"] != bot_login:
            continue
        match = _FINDING_MARKER.search(first["body"])
        if match:
            found[match.group(1)] = thread
    return found


def _started_at(thread: dict[str, Any]) -> str:
    """When ``thread`` was started; "" for a thread with no comments left."""
    comments = thread["comments"]
    return comments[0]["created_at"] if comments else ""


@dataclass(frozen=True)
class NewThread:
    """An inline comment to post for a finding that has no thread yet."""

    finding_id: str
    path: str
    line: int
    body: str

    def as_review_comment(self) -> dict[str, Any]:
        """The comment as ``clients.github.post_inline_comments`` takes it."""
        return {"path": self.path, "line": self.line, "side": "RIGHT", "body": self.body}


@dataclass(frozen=True)
class ThreadUpdate:
    """A reply to post in a finding's thread, then resolve or unresolve it."""

    finding_id: str
    thread_id: str
    #: The thread's first comment: GitHub only takes replies to that one.
    comment_id: int
    reply: str
    resolve: bool


@dataclass(frozen=True)
class ThreadPlan:
    """What ``plan_thread_actions`` decided; empty when threads match the state."""

    new_threads: list[NewThread] = field(default_factory=list)
    updates: list[ThreadUpdate] = field(default_factory=list)


def plan_thread_actions(
    findings: list[StoredFinding],
    threads: dict[str, dict[str, Any]],
    commentable: dict[str, set[int]],
    head_sha: str,
) -> ThreadPlan:
    """Decide the actions that bring the PR's threads in line with ``findings``.

    ``threads`` is ``threads_by_finding`` output, ``commentable`` is
    ``commentable_lines`` output.

    - Without a thread, an open or reopened finding gets one, unless it is weak
      or its line is not commentable.
    - With a thread, a status it was not told yet gets one reply, and one try to
      resolve or unresolve it. ``open`` is never told, so a finding whose thread a
      human resolved is left alone. ``reopened`` is told only in a thread that
      was told the finding was settled.

    What a thread was "told" is read from the bot's last status reply, not from
    the resolved flag: the CI token may not be allowed to resolve threads, and a
    flag that never changes would repeat the reply on every push. A reply that
    failed is planned again by the next run with new code.
    """
    plan = ThreadPlan()
    for finding in findings:
        thread = threads.get(finding.id)
        if thread is None:
            if (
                finding.status in _OPEN_STATUSES
                and finding.label != "weak"
                and finding.line in commentable.get(finding.file, ())
            ):
                plan.new_threads.append(
                    NewThread(finding.id, finding.file, finding.line, _thread_body(finding))
                )
            continue
        reply = _status_reply(finding, _last_told(thread), head_sha)
        if reply is not None:
            text, resolve = reply
            plan.updates.append(
                ThreadUpdate(finding.id, thread["id"], thread["comments"][0]["id"], text, resolve)
            )
    return plan


#: Opening of each status reply, to write it and to read back what was told.
_FIXED = "✅ Fixed in "
_DISMISSED = "💬 Dismissed"
_CLOSED = "✅ Closed."
_CAME_BACK = "🔁 Came back in "
_TOLD = {
    _FIXED: FindingStatus.RESOLVED,
    _DISMISSED: FindingStatus.REJECTED,
    _CLOSED: FindingStatus.CLOSED,
    _CAME_BACK: FindingStatus.REOPENED,
}


def _last_told(thread: dict[str, Any]) -> FindingStatus:
    """The status the bot last announced in ``thread``; ``open`` if none yet.

    Only the bot's own replies count; it also wrote the first comment.
    """
    bot = thread["comments"][0]["author"]
    told = FindingStatus.OPEN
    for comment in thread["comments"][1:]:
        if comment["author"] != bot:
            continue
        for opening, status in _TOLD.items():
            if comment["body"].startswith(opening):
                told = status
    return told


def _status_reply(
    finding: StoredFinding, told: FindingStatus, head_sha: str
) -> tuple[str, bool] | None:
    """``(reply, resolve)`` when ``finding``'s status is news to the thread, else None."""
    if finding.status is told:
        return None
    short_sha = head_sha[:10]
    if finding.status is FindingStatus.RESOLVED:
        return f"{_FIXED}`{short_sha}`.", True
    if finding.status is FindingStatus.REJECTED:
        if finding.rejected_by == "developer":
            return f"{_DISMISSED}: a developer's explanation was accepted.", True
        return f"{_DISMISSED} by the {finding.rejected_by}.", True
    if finding.status is FindingStatus.CLOSED:
        return _CLOSED, True
    if finding.status is FindingStatus.REOPENED and told is not FindingStatus.OPEN:
        return f"{_CAME_BACK}`{short_sha}`.", False
    return None


def _thread_body(finding: StoredFinding) -> str:
    """The inline comment for ``finding``, starting with its marker."""
    # On one line: it comes from an editable comment.
    title = " ".join(finding.title.split())
    mark, doubt = label_marks(finding)
    return "\n".join(
        [
            finding_marker(finding.id),
            f"**{mark}{finding.id} — {title}** · severity: **{finding.severity}**",
            "",
            doubt + finding.description,
            "",
            "_If this is intentional, reply here explaining why; an accepted "
            "explanation dismisses the finding on the bot's next review._",
        ]
    )


def thread_replies(
    threads: dict[str, dict[str, Any]], bot_login: str
) -> list[dict[str, Any]]:
    """Turn replies in the findings' threads into explanation candidates.

    ``threads`` is ``threads_by_finding`` output. Each reply not by ``bot_login``
    comes back with its body starting ``"<finding id>: "``, so the explanation
    functions treat it like an ``F003: …`` PR comment.
    """
    replies: list[dict[str, Any]] = []
    for finding_id, thread in threads.items():
        for comment in thread["comments"][1:]:
            if comment["author"] == bot_login:
                continue
            replies.append(comment | {"body": f"{finding_id}: {comment['body']}"})
    return replies
