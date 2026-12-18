"""The review summary comment: what a developer reads on the PR.

``render_comment`` builds the visible body from the run's ``PRContext`` and
``ReviewResult``. ``save_memory`` appends the hidden state block and
``post_review_comment`` prepends the ``🤖 AI Review`` marker.
"""

import re

from models.finding import FindingStatus
from models.pr_context import PRContext
from models.review_result import ReviewResult, derived_rating, worst_rating
from models.stored_finding import KNOWN_ISSUE_STATUSES, StoredFinding
from orchestrator.explanations import EXPLAINABLE_STATUSES


def render_comment(context: PRContext, result: ReviewResult) -> str:
    """Render the review verdict into the body of a ``🤖 AI Review`` comment.

    Metadata (branch, commit, files) comes from the PRContext, not the
    agent — known facts must not be restated by a model that could
    misremember them. The overall rating is the agent's judgment. The
    MARKER line is prepended by ``post_review_comment``.

    With previous findings (``context.previous_findings`` in a
    ``KNOWN_ISSUE_STATUSES`` status) the body has two sections: those
    findings one line each, then this run's new ones in full — so an issue
    that was deduped away still shows, and "No issues found" is never
    claimed while one is open. Without them, only the new findings.
    """
    files = context.summary.file_list
    # The reviewer rates only this run's new findings; an earlier finding
    # that is still open must not be hidden behind an "approve".
    still_open = [f for f in context.previous_findings if f.status in EXPLAINABLE_STATUSES]
    overall = worst_rating(result.overall_rating, derived_rating(still_open))
    lines = [
        "## Review Findings",
        "",
        f"**Overall: {overall}** · "
        f"branch `{context.head_branch}` @ `{context.head_sha[:10]}` · "
        f"{len(files)} file(s) checked",
        "",
        _files_section(files),
        "",
    ]
    findings = result.findings
    previous = [
        f for f in context.previous_findings if f.status in KNOWN_ISSUE_STATUSES
    ]
    if previous:
        # Earlier reviews: old issues as one line each (the developer has
        # read the details), then this run's issues in full.
        lines += [
            f"**Previous findings ({len(previous)}):**",
            "",
            _previous_section(previous),
            "",
            f"**New findings ({len(findings)}):**",
            "",
        ]
        if not findings:
            lines += ["No new issues found."]
            return "\n".join(lines).rstrip()
    elif not findings:
        lines += ["No issues found. 🎉"]
        return "\n".join(lines).rstrip()
    else:
        lines += [f"Found {len(findings)} issue(s):", ""]
    for f in findings:
        lines += [
            f"### {f.id} — {f.title}",
            f"`{f.file}:{f.line}` · severity: **{f.severity}** · "
            f"confidence: {f.confidence:.2f}",
            "",
            f.description,
            "",
        ]
    return "\n".join(lines).rstrip()


def render_dismissed(findings: list[StoredFinding]) -> str:
    """Render the findings the critic rejected in this review as a folded
    list, to append to ``render_comment``'s body; "" when there are none.

    Shown so that a reader can notice a wrong rejection.
    """
    if not findings:
        return ""
    count = "1 possible issue was" if len(findings) == 1 else f"{len(findings)} possible issues were"
    listed = "\n".join(
        f"- **{f.id}** `{f.file}:{f.line}` — {_escape_markdown(_one_line(f.title))}\n"
        f"  - Why: {_escape_markdown(_one_line(f.rejection_reason))}"
        for f in findings
    )
    return (
        f"\n\n<details>\n<summary>{count} checked and dismissed</summary>\n\n"
        f"{listed}\n\n</details>"
    )


def _previous_section(findings: list[StoredFinding], inline_limit: int = 10) -> str:
    """One line per previous finding, collapsed once the list gets long.

    A finding a developer explained away gets a second line saying who and
    why, so a reader does not need the CI log to trust the dismissal.
    """
    listed = "\n".join(_previous_line(f) for f in findings)
    if len(findings) <= inline_limit:
        return listed
    return f"<details>\n<summary>Show all {len(findings)}</summary>\n\n{listed}\n\n</details>"


def _previous_line(finding: StoredFinding) -> str:
    """Render one previous finding. Every field came from an editable comment,
    so free text is collapsed to one line before it is shown."""
    marker, label = _status_label(finding)
    line = (
        f"- {marker} **{finding.id}** — {_one_line(finding.title)} · "
        f"`{finding.file}:{finding.line}` · {label}"
    )
    if finding.rejected_by == "developer" and finding.explained_by:
        # Backticks, not @: a mention would notify them on every review.
        # Backticks are stripped from the login so it cannot end the span.
        who = ", ".join(f"`{login.replace('`', '')}`" for login in finding.explained_by)
        why = _escape_markdown(_one_line(finding.rejection_reason)) or "no reason recorded"
        line += f"\n  - explained by {who}: {why}"
    return line


def _status_label(finding: StoredFinding) -> tuple[str, str]:
    """``(marker, label)`` for a previous finding, worded for a reader who
    does not know the lifecycle names (``rejected`` reads as if the code
    was turned down)."""
    if finding.status is FindingStatus.REJECTED:
        if finding.rejected_by == "developer":
            return "💬", "dismissed (developer explained)"
        return "🚫", f"dismissed ({finding.rejected_by})"
    return _STATUS_LABELS.get(finding.status, ("•", str(finding.status)))


#: How each non-dismissed status reads in the comment.
_STATUS_LABELS: dict[FindingStatus, tuple[str, str]] = {
    FindingStatus.OPEN: ("🟡", "open"),
    FindingStatus.REOPENED: ("🔁", "reopened (came back after a fix)"),
    FindingStatus.RESOLVED: ("✅", "fixed"),
}


def _one_line(text: str) -> str:
    """Collapse all whitespace, newlines included, to single spaces."""
    return " ".join(text.split())


#: Characters that start Markdown or HTML syntax in a GitHub comment.
_MARKDOWN_SPECIAL = re.compile(r"([\\`*_{}\[\]()<>#+!|~])")


def _escape_markdown(text: str) -> str:
    """Backslash-escape Markdown and HTML syntax so ``text`` renders literally.

    For text an LLM wrote about a developer's reply or the PR's code: it must
    not add links, images, HTML or formatting to the bot's comment.
    """
    return _MARKDOWN_SPECIAL.sub(r"\\\1", text)


def _files_section(files: list[str], inline_limit: int = 10) -> str:
    """List the checked files, collapsed once the list gets long."""
    if len(files) <= inline_limit:
        return "Files checked: " + (", ".join(files) if files else "(none)")
    listed = "\n".join(f"- {name}" for name in files)
    return f"<details>\n<summary>Files checked ({len(files)})</summary>\n\n{listed}\n\n</details>"
