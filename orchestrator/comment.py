"""The review summary comment: what a developer reads on the PR.

``render_comment`` builds the visible body from the run's ``PRContext``, the
new findings and the judge's rating. ``save_memory`` appends the hidden state
block and ``post_review_comment`` prepends the ``🤖 AI Review`` marker.
"""

import re

from models.finding import FindingStatus
from models.pr_context import PRContext
from models.stored_finding import KNOWN_ISSUE_STATUSES, StoredFinding
from orchestrator.explanations import EXPLAINABLE_STATUSES


def render_comment(
    context: PRContext, new_findings: list[StoredFinding], overall_rating: str
) -> str:
    """Render the review verdict into the body of a ``🤖 AI Review`` comment.

    ``new_findings`` and ``overall_rating`` are as the judge left them
    (``orchestrator/judge.py``). Metadata (branch, commit, files) comes from
    the PRContext, not the agent — known facts must not be restated by a model
    that could misremember them. The MARKER line is prepended by
    ``post_review_comment``.

    With previous findings (``context.previous_findings`` in a
    ``KNOWN_ISSUE_STATUSES`` status) the body has two sections: those
    findings one line each, then this run's new ones in full — so an issue
    that was deduped away still shows, and "No issues found" is never
    claimed while one is open. Without them, only the new findings. Open weak
    findings, new and previous, and newly dismissed ones are folded at the end.
    """
    files = context.summary.file_list
    lines = [
        "## Review Findings",
        "",
        f"**Overall: {overall_rating}** · "
        f"branch `{context.head_branch}` @ `{context.head_sha[:10]}` · "
        f"{len(files)} file(s) checked",
        "",
        _files_section(files),
        "",
    ]
    weak = [
        f
        for f in context.previous_findings + new_findings
        if f.label == "weak" and f.status in EXPLAINABLE_STATUSES
    ]
    findings = [f for f in new_findings if f.status is FindingStatus.OPEN and f not in weak]
    previous = [
        f for f in context.previous_findings if f.status in KNOWN_ISSUE_STATUSES and f not in weak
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
            lines += ["No new verified issues found." if weak else "No new issues found."]
    elif not findings:
        # "No issues found" would contradict a list of weak findings below it.
        lines += ["No verified issues found." if weak else "No issues found. 🎉"]
    else:
        lines += [f"Found {len(findings)} issue(s):", ""]
    for f in findings:
        mark, doubt = label_marks(f)
        lines += [
            f"### {mark}{f.id} — {f.title}",
            f"`{f.file}:{f.line}` · severity: **{f.severity}** · "
            f"confidence: {f.confidence:.2f}",
            "",
            doubt + f.description,
            "",
        ]
    dismissed = [f for f in new_findings if f.status is FindingStatus.REJECTED]
    return "\n".join(lines).rstrip() + render_weak(weak) + render_dismissed(dismissed)


def label_marks(finding: StoredFinding) -> tuple[str, str]:
    """``(title mark, line before the description)`` for a normal finding or a
    suggestion. Shared with the inline comments (``orchestrator/threads.py``)."""
    if finding.label != "suggestion":
        return "❗ Issue: ", ""
    doubt = finding.critic_doubt or "not checked by the critic"
    return "💡 Suggestion: ", f"⚠️ **Needs verification:** {doubt}\n\n"


def render_weak(findings: list[StoredFinding]) -> str:
    """Render the open weak findings as a folded list; "" when there are none."""
    count = "1 weak finding" if len(findings) == 1 else f"{len(findings)} weak findings"
    return _folded_list(f"{count}, not verified", [(f, f.description) for f in findings])


def render_dismissed(findings: list[StoredFinding]) -> str:
    """Render the findings the critic rejected in this review as a folded
    list; "" when there are none.

    Shown so that a reader can notice a wrong rejection.
    """
    count = "1 possible issue was" if len(findings) == 1 else f"{len(findings)} possible issues were"
    return _folded_list(
        f"{count} checked and dismissed", [(f, f"Why: {f.rejection_reason}") for f in findings]
    )


def _folded_list(summary: str, findings: list[tuple[StoredFinding, str]]) -> str:
    """A collapsed section with a line and a detail per finding, to append to
    the comment; "" without findings."""
    if not findings:
        return ""
    listed = "\n".join(
        f"- **{f.id}** `{f.file}:{f.line}` — {_escape_markdown(_one_line(f.title))}\n"
        f"  - {_escape_markdown(_one_line(detail))}"
        for f, detail in findings
    )
    return f"\n\n<details>\n<summary>{summary}</summary>\n\n{listed}\n\n</details>"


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
    if finding.label == "suggestion" and finding.status in EXPLAINABLE_STATUSES:
        line += " · suggestion"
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
