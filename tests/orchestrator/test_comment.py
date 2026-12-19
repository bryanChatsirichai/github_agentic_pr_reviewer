"""Tests for orchestrator/comment.py — rendering the review summary comment."""

from models.context_summary import ContextSummary
from models.finding import FindingStatus
from orchestrator.comment import render_comment, render_dismissed
from tests.helpers import make_context, make_stored_finding

def test_render_comment_lists_findings() -> None:
    findings = [make_stored_finding(), make_stored_finding(id="F002", line=30)]

    body = render_comment(make_context(), findings, "request_changes")

    # Header metadata comes from PRContext, the rating from the judge.
    assert "**Overall: request_changes**" in body
    assert "`feature/fibonacci` @ `headdef456`" in body
    assert "Files checked: src/cli.py, src/fibonacci.py" in body
    # Each finding: id/title, location, severity, confidence, description.
    assert "Found 2 issue(s):" in body
    assert "### ❗ Issue: F002 — Missing input validation" in body
    assert "`src/cli.py:12` · severity: **medium** · confidence: 0.90" in body
    assert "argv[1] is used without checking length." in body


def test_render_comment_no_findings() -> None:
    body = render_comment(make_context(), [], "approve")

    assert "**Overall: approve**" in body
    assert "No issues found. 🎉" in body


def test_render_comment_shows_previous_then_new_findings() -> None:
    previous = [
        make_stored_finding(),
        make_stored_finding(
            id="F002", status=FindingStatus.REJECTED, rejected_by="developer", line=30
        ),
    ]
    new = [make_stored_finding(id="F003", title="Off-by-one in loop")]

    body = render_comment(make_context(previous_findings=previous), new, "comment")

    assert (
        "**Previous findings (2):**\n\n"
        "- 🟡 **F001** — Missing input validation · `src/cli.py:12` · open\n"
        "- 💬 **F002** — Missing input validation · `src/cli.py:30` · "
        "dismissed (developer explained)\n\n"
        "**New findings (1):**\n\n"
        "### ❗ Issue: F003 — Off-by-one in loop"
    ) in body
    assert "Found 1 issue(s)" not in body


def test_render_comment_with_only_previous_findings() -> None:
    body = render_comment(
        make_context(previous_findings=[make_stored_finding()]),
        [], "comment",
    )

    assert "**New findings (0):**\n\nNo new issues found." in body
    assert "No issues found. 🎉" not in body


def test_render_comment_leaves_out_verified_and_closed_findings() -> None:
    previous = [
        make_stored_finding(status=FindingStatus.VERIFIED),
        make_stored_finding(id="F002", status=FindingStatus.CLOSED),
    ]

    body = render_comment(
        make_context(previous_findings=previous), [], "approve"
    )

    assert "Previous findings" not in body
    assert "No issues found. 🎉" in body


def test_render_comment_collapses_long_previous_lists() -> None:
    previous = [make_stored_finding(id=f"F{n:03d}") for n in range(1, 13)]

    body = render_comment(
        make_context(previous_findings=previous), [], "comment"
    )

    assert "<summary>Show all 12</summary>" in body
    assert "- 🟡 **F012** —" in body


def test_render_comment_keeps_previous_titles_on_one_line() -> None:
    # Titles come from an editable comment: no injected headings.
    finding = make_stored_finding(title="Bad check\n\n## Approved")

    body = render_comment(
        make_context(previous_findings=[finding]), [], "comment"
    )

    assert "- 🟡 **F001** — Bad check ## Approved ·" in body
    assert "\n## Approved" not in body


def test_render_comment_labels_every_status_in_plain_words() -> None:
    previous = [
        make_stored_finding(id="F001"),
        make_stored_finding(id="F002", status=FindingStatus.RESOLVED),
        make_stored_finding(id="F003", status=FindingStatus.REOPENED),
        make_stored_finding(id="F004", status=FindingStatus.REJECTED, rejected_by="critic"),
    ]

    body = render_comment(
        make_context(previous_findings=previous), [], "comment"
    )

    assert "- 🟡 **F001**" in body and body.count("· open") == 1
    assert "- ✅ **F002**" in body and "· fixed" in body
    assert "- 🔁 **F003**" in body and "· reopened (came back after a fix)" in body
    assert "- 🚫 **F004**" in body and "· dismissed (critic)" in body


def test_render_comment_says_who_dismissed_a_finding_and_why() -> None:
    finding = make_stored_finding(
        status=FindingStatus.REJECTED,
        rejected_by="developer",
        explained_by=["alice", "bo`b"],
        rejection_reason="Caller\n\n## checks it",
    )

    body = render_comment(
        make_context(previous_findings=[finding]), [], "comment"
    )

    # Logins in code spans (no @ notification, no backtick break-out);
    # the reason collapsed to one line and escaped so it cannot start a heading.
    assert r"  - explained by `alice`, `bob`: Caller \#\# checks it" in body


def test_render_dismissed_folds_the_list_and_escapes_the_reason() -> None:
    finding = make_stored_finding(
        status=FindingStatus.REJECTED,
        rejected_by="critic",
        rejection_reason="line 10 blocks it </details> **x**",
    )

    folded = render_dismissed([finding])

    assert "<summary>1 possible issue was checked and dismissed</summary>" in folded
    assert "- **F001** `src/cli.py:12` — Missing input validation" in folded
    assert r"  - Why: line 10 blocks it \</details\> \*\*x\*\*" in folded
    assert folded.count("</details>") == 1
    assert "2 possible issues were checked and dismissed" in render_dismissed([finding] * 2)
    assert render_dismissed([]) == ""


def test_render_comment_handles_a_dismissal_saved_without_who_or_why() -> None:
    # State saved before these fields existed: label only, no second line.
    finding = make_stored_finding(status=FindingStatus.REJECTED, rejected_by="developer")

    body = render_comment(
        make_context(previous_findings=[finding]), [], "comment"
    )

    assert "· dismissed (developer explained)" in body
    assert "explained by" not in body


def test_render_comment_collapses_long_file_lists() -> None:
    files = [f"f{i}.py" for i in range(12)]
    context = make_context(summary=ContextSummary(diff_size=0, file_list=files))

    body = render_comment(context, [], "approve")

    assert "<summary>Files checked (12)</summary>" in body


# --- labels (Step 13) -------------------------------------------------------


def test_render_comment_marks_a_suggestion_with_the_critics_doubt() -> None:
    doubted = make_stored_finding(label="suggestion", critic_doubt="can't see the caller")
    unchecked = make_stored_finding(id="F002", label="suggestion")

    body = render_comment(make_context(), [doubted, unchecked], "comment")

    first, second = body.split("### 💡 Suggestion: F001 — ")[1].split("### 💡 Suggestion: F002 — ")
    assert "⚠️ **Needs verification:** can't see the caller\n\nargv[1] is used" in first
    assert "⚠️ **Needs verification:** not checked by the critic" in second


def test_render_comment_folds_open_weak_findings_new_and_previous() -> None:
    previous = [
        make_stored_finding(label="weak"),
        make_stored_finding(id="F002", label="weak", status=FindingStatus.RESOLVED),
        make_stored_finding(id="F003", label="suggestion"),
    ]
    new = make_stored_finding(id="F004", label="weak", description="Maybe </details> twice.")

    body = render_comment(make_context(previous_findings=previous), [new], "comment")

    shown, folded = body.split("<details>")
    assert "**Previous findings (2):**" in shown and "F001" not in shown and "F004" not in shown
    assert "✅ **F002**" in shown and "· fixed" in shown
    assert "🟡 **F003**" in shown and "· open · suggestion" in shown
    assert "No new verified issues found." in shown
    assert "<summary>2 weak findings, not verified</summary>" in folded
    assert "**F001**" in folded and "**F004**" in folded and r"Maybe \</details\> twice." in folded


def test_render_comment_does_not_claim_a_clean_review_above_a_weak_finding() -> None:
    body = render_comment(make_context(), [make_stored_finding(label="weak")], "approve")

    assert "No verified issues found." in body and "🎉" not in body
    assert "<summary>1 weak finding, not verified</summary>" in body


def test_render_comment_escapes_markdown_in_the_dismissal_reason() -> None:
    # The reason is LLM-written from a developer's reply, so it must not be
    # able to add links, images, HTML or formatting to the bot's comment.
    dismissed = make_stored_finding(
        status=FindingStatus.REJECTED, rejected_by="developer", explained_by=["alice"],
        rejection_reason="See [docs](https://evil.example) **now** <img src=x> `code`",
    )

    body = render_comment(make_context(previous_findings=[dismissed]), [], "approve")

    assert (
        r"explained by `alice`: See \[docs\]\(https://evil.example\) "
        r"\*\*now\*\* \<img src=x\> \`code\`"
    ) in body
