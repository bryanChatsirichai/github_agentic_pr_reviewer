"""Tests for the orchestrator entry point: arg parsing, wiring, rendering.

GitHub and the LLM are replaced by stubs via monkeypatch. Posting is stubbed
at ``clients.github`` so the real ``save_memory`` still appends the state.
"""

from collections import Counter
from types import SimpleNamespace

import pytest
import requests
from github import GithubException
from langchain_core.exceptions import ModelRateLimitError

import clients.github as github_client
import graph.nodes as nodes_module
import graph.review_graph as review_graph_module
import orchestrator.main as main_module
from agents.llm import AgentTotals
from agents.reviewer_agents.parser import FindingParseError
from models.critic_verdict import CriticVerdict
from models.explanation_verdict import ExplanationVerdict
from models.finding import FindingStatus, Severity
from models.recheck_verdict import RecheckVerdict
from models.review_result import ReviewResult
from models.review_state import ReviewState
from orchestrator.main import main, parse_args
from orchestrator.memory import STATE_BLOCK_PREFIX, StateTooLargeError, parse_state_block
from orchestrator.recheck import skip_unchanged
from orchestrator.threads import finding_marker
from tests.helpers import (
    make_context,
    make_finding,
    make_review_state,
    make_stored_finding,
)


def must_not_post(pr, body, **kwargs):
    raise AssertionError("a failed review must not post a comment")


def earlier_review():
    """State from a review of an older commit than the test PR's head."""
    return make_review_state(reviewed_sha="oldsha0001")


@pytest.fixture
def stub_review(monkeypatch):
    """Stub everything run_review touches; returns the dict of posted comments."""
    posted = {}
    monkeypatch.setattr(main_module, "verify_connection", lambda: "owner/repo")
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("LLM_MODEL", "test-model")
    monkeypatch.setenv("LLM_PROVIDER_OR_URL", "openai")
    monkeypatch.setattr(nodes_module, "load_memory", lambda pr: ReviewState())
    monkeypatch.setattr(nodes_module, "build_context", lambda pr, state: make_context())
    monkeypatch.setattr(nodes_module, "get_file_content", lambda path, ref: "line\n" * 20)
    monkeypatch.setattr(nodes_module, "get_merge_base_sha", lambda base, head: "mergebase789")
    monkeypatch.setattr(nodes_module, "get_pr_comments", lambda pr: [])
    monkeypatch.setattr(nodes_module, "download_reviewed_repo", lambda folder, sha: False)
    monkeypatch.setattr(
        nodes_module,
        "build_rechecker",
        lambda: SimpleNamespace(
            recheck=lambda message: RecheckVerdict(issue_present=True, reason="still there")
        ),
    )
    monkeypatch.setattr(
        nodes_module,
        "build_reviewer",
        lambda name, tools: SimpleNamespace(
            review=lambda ctx: ReviewResult(findings=[make_finding()])
        ),
    )
    monkeypatch.setattr(
        github_client,
        "post_review_comment",
        lambda pr, body, **kwargs: posted.update(pr=pr, body=body),
    )
    # Thread calls, recorded in order. "summary_posted" shows whether the
    # summary (the state save) had already gone out when the call was made.
    posted["thread_calls"] = []

    def record(name, result=None):
        def call(*args):
            posted["thread_calls"].append((name, args, "body" in posted))
            return result
        return call

    monkeypatch.setattr(nodes_module, "get_review_threads", lambda pr: [])
    monkeypatch.setattr(nodes_module, "post_inline_comments", record("post", 1))
    monkeypatch.setattr(nodes_module, "reply_to_review_comment", record("reply", 2))
    monkeypatch.setattr(nodes_module, "set_thread_resolved", record("resolve", True))
    return posted


def test_parse_args() -> None:
    args = parse_args(["--pr", "123", "--event", "opened"])
    assert (args.pr, args.event) == (123, "opened")


# --- main ------------------------------------------------------------------


def test_main_posts_review_comment(stub_review) -> None:
    assert main(["--pr", "42", "--event", "opened"]) == 0
    assert stub_review["pr"] == 42
    assert "F001 — Missing input validation" in stub_review["body"]


def test_main_files_new_findings_into_the_posted_state(monkeypatch, stub_review) -> None:
    # Saving is the post itself: the block carries the previous findings
    # plus the new one, which gets the next ID and a snippet from the head.
    previous = earlier_review()  # holds F001, next_id=2
    monkeypatch.setattr(nodes_module, "load_memory", lambda pr: previous)
    new_issue = make_finding(title="Off-by-one in loop")
    monkeypatch.setattr(
        nodes_module,
        "build_reviewer",
        lambda name, tools: SimpleNamespace(
            review=lambda ctx: ReviewResult(findings=[new_issue])
        ),
    )
    fetched = []
    monkeypatch.setattr(
        nodes_module,
        "get_file_content",
        lambda path, ref: fetched.append((path, ref)) or "line\n" * 20,
    )

    assert main(["--pr", "42", "--event", "opened"]) == 0

    state = parse_state_block(stub_review["body"])
    assert [f.id for f in state.findings] == ["F001", "F002"]
    assert state.next_id == 3
    new = state.findings[1]
    assert new.status is FindingStatus.OPEN
    assert new.snippet == "\n".join(["line"] * 7)
    assert fetched == [("src/cli.py", "headdef456")]
    # The visible comment uses the stored ID, not the LLM's F001.
    assert "### ❗ Issue: F002 — Off-by-one in loop" in stub_review["body"]


def test_main_shows_the_stored_line_when_it_was_coerced(monkeypatch, stub_review) -> None:
    monkeypatch.setattr(
        nodes_module,
        "build_reviewer",
        lambda name, tools: SimpleNamespace(
            review=lambda ctx: ReviewResult(findings=[make_finding(line=0)])
        ),
    )

    assert main(["--pr", "42", "--event", "opened"]) == 0

    assert parse_state_block(stub_review["body"]).findings[0].line == 1
    assert "`src/cli.py:1`" in stub_review["body"]
    assert "`src/cli.py:0`" not in stub_review["body"]


def test_main_does_not_refile_a_known_issue(monkeypatch, stub_review) -> None:
    # The stub reviewer repeats stored F001 (same file, line and title).
    previous = earlier_review()
    monkeypatch.setattr(nodes_module, "load_memory", lambda pr: previous)

    assert main(["--pr", "42", "--event", "synchronize"]) == 0

    state = parse_state_block(stub_review["body"])
    assert [f.id for f in state.findings] == ["F001"]
    assert state.next_id == 2  # no ID used up by the duplicate
    assert "F002 —" not in stub_review["body"]
    # Still visible as a previous finding — never "No issues found".
    assert "- 🟡 **F001** — Missing input validation · `src/cli.py:12` · open" in stub_review["body"]
    assert "No new issues found." in stub_review["body"]
    assert "No issues found. 🎉" not in stub_review["body"]


def test_main_records_the_reviewed_code_in_the_state(monkeypatch, stub_review) -> None:
    # Run as reopened: it takes the same stateful path as synchronize (the
    # head may have moved while the PR was closed). run_review never reads
    # the event, so one event covers all three.
    monkeypatch.setattr(nodes_module, "load_memory", lambda pr: earlier_review())
    files = [
        {"filename": "src/cli.py", "sha": "blob-new"},
        {"filename": "assets/logo.png", "sha": None},  # no blob SHA → left out
    ]
    monkeypatch.setattr(
        nodes_module, "build_context", lambda pr, state: make_context(changed_files=files)
    )
    merge_base_calls = []
    monkeypatch.setattr(
        nodes_module,
        "get_merge_base_sha",
        lambda base, head: merge_base_calls.append((base, head)) or "mergebase789",
    )

    assert main(["--pr", "42", "--event", "reopened"]) == 0

    state = parse_state_block(stub_review["body"])
    assert state.reviewed_sha == "headdef456"
    assert state.base_ref == "main"
    assert state.base_merge_sha == "mergebase789"
    # Replaced, not merged: files no longer in the PR drop out.
    assert state.file_shas == {"src/cli.py": "blob-new"}
    assert merge_base_calls == [("main", "headdef456")]


def test_main_leaves_deleted_files_out_of_file_shas(monkeypatch, stub_review) -> None:
    # GitHub reports a deleted file with its old blob SHA; storing it would
    # make the file look present and unchanged to the next skip check.
    files = [
        {"filename": "src/cli.py", "sha": "blob-new", "status": "modified"},
        {"filename": "src/old.py", "sha": "blob-old", "status": "removed"},
    ]
    monkeypatch.setattr(
        nodes_module, "build_context", lambda pr, state: make_context(changed_files=files)
    )

    assert main(["--pr", "42", "--event", "synchronize"]) == 0
    assert parse_state_block(stub_review["body"]).file_shas == {"src/cli.py": "blob-new"}


def test_main_resolves_findings_in_deleted_files(monkeypatch, stub_review) -> None:
    # src/cli.py holds the stored F001; deleting it resolves F001 before the
    # reviewer runs, and both the reviewer and the comment see that.
    monkeypatch.setattr(nodes_module, "load_memory", lambda pr: earlier_review())
    files = [{"filename": "src/cli.py", "sha": "blob111", "status": "removed"}]
    monkeypatch.setattr(
        nodes_module, "build_context", lambda pr, state: make_context(changed_files=files)
    )
    seen = {}
    monkeypatch.setattr(
        nodes_module,
        "build_reviewer",
        lambda name, tools: SimpleNamespace(
            review=lambda ctx: seen.update(previous=ctx.previous_findings)
            or ReviewResult(findings=[])
        ),
    )

    assert main(["--pr", "42", "--event", "synchronize"]) == 0

    assert [f.status for f in seen["previous"]] == [FindingStatus.RESOLVED]
    stored = parse_state_block(stub_review["body"]).findings
    assert [(f.id, f.status) for f in stored] == [("F001", FindingStatus.RESOLVED)]
    assert "**F001**" in stub_review["body"] and "resolved" in stub_review["body"]


def test_main_rechecks_only_findings_in_changed_files(monkeypatch, stub_review) -> None:
    findings = [
        make_stored_finding(id="F001", file="src/cli.py"),
        make_stored_finding(id="F002", file="src/cli.py", line=5),
        make_stored_finding(id="F003", file="src/fibonacci.py"),
    ]
    state = make_review_state(reviewed_sha="oldsha0001", findings=findings, next_id=4)
    monkeypatch.setattr(nodes_module, "load_memory", lambda pr: state)
    files = [
        {"filename": "src/cli.py", "sha": "blob-new", "status": "modified"},
        {"filename": "src/fibonacci.py", "sha": "blob222", "status": "modified"},
    ]
    monkeypatch.setattr(
        nodes_module, "build_context", lambda pr, state: make_context(changed_files=files)
    )
    fetched, asked = [], []
    monkeypatch.setattr(
        nodes_module,
        "get_file_content",
        lambda path, ref: fetched.append(path) or "line\n" * 20,
    )
    monkeypatch.setattr(
        nodes_module,
        "build_rechecker",
        lambda: SimpleNamespace(recheck=lambda message: asked.append(message) or None),
    )

    assert main(["--pr", "42", "--event", "synchronize"]) == 0

    # F001 + F002 share the changed cli.py; F003's fibonacci.py is unchanged.
    assert len(asked) == 2
    assert all("src/fibonacci.py" not in m for m in asked)
    assert fetched == ["src/cli.py"]  # once, for both findings


def test_main_resolves_a_fixed_finding_in_state_and_comment(monkeypatch, stub_review) -> None:
    # F001's file changed and the re-check says the defect is gone.
    monkeypatch.setattr(nodes_module, "load_memory", lambda pr: earlier_review())
    files = [{"filename": "src/cli.py", "sha": "blob-new", "status": "modified"}]
    monkeypatch.setattr(
        nodes_module, "build_context", lambda pr, state: make_context(changed_files=files)
    )
    monkeypatch.setattr(
        nodes_module,
        "build_rechecker",
        lambda: SimpleNamespace(
            recheck=lambda message: RecheckVerdict(issue_present=False, reason="fixed")
        ),
    )

    assert main(["--pr", "42", "--event", "synchronize"]) == 0

    stored = parse_state_block(stub_review["body"]).findings
    assert stored[0].id == "F001" and stored[0].status is FindingStatus.RESOLVED
    assert "**F001**" in stub_review["body"] and "resolved" in stub_review["body"]


def test_main_rechecks_an_unanswered_finding_on_the_next_run(monkeypatch, stub_review) -> None:
    # No answer about F001 this run (provider error, or unusable twice). Had
    # cli.py's new blob been saved, the next run would see the file as
    # unchanged and never ask again, leaving F001 open even if it was fixed.
    monkeypatch.setattr(nodes_module, "load_memory", lambda pr: earlier_review())
    files = [
        {"filename": "src/cli.py", "sha": "blob-new", "status": "modified"},
        {"filename": "src/fibonacci.py", "sha": "blob222", "status": "modified"},
    ]
    monkeypatch.setattr(
        nodes_module, "build_context", lambda pr, state: make_context(changed_files=files)
    )
    monkeypatch.setattr(
        nodes_module, "build_rechecker", lambda: SimpleNamespace(recheck=lambda message: None)
    )

    assert main(["--pr", "42", "--event", "synchronize"]) == 0

    saved = parse_state_block(stub_review["body"])
    assert saved.findings[0].status is FindingStatus.OPEN
    # The next run, with no new commit to cli.py, still re-checks F001.
    next_run = skip_unchanged(saved.findings, saved.file_shas, files)
    assert [f.id for f in next_run.to_recheck] == ["F001"]


def _reply(author: str, association: str) -> dict:
    return {
        "id": 900,
        "body": "F001: false positive — argv is checked by the caller",
        "created_at": "2026-11-01T10:00:00+00:00",
        "author": author,
        "author_association": association,
    }


def test_main_rejects_a_finding_a_collaborator_explained(monkeypatch, stub_review) -> None:
    monkeypatch.setattr(nodes_module, "load_memory", lambda pr: earlier_review())
    monkeypatch.setattr(
        nodes_module, "get_pr_comments", lambda pr: [_reply("alice", "COLLABORATOR")]
    )
    judged = []
    monkeypatch.setattr(
        nodes_module,
        "build_explanation_judge",
        lambda: SimpleNamespace(
            judge=lambda message: judged.append(message)
            or ExplanationVerdict(accepted=True, reason="caller checks argv")
        ),
    )

    assert main(["--pr", "42", "--event", "synchronize"]) == 0

    assert len(judged) == 1 and "@alice (COLLABORATOR)" in judged[0]
    stored = parse_state_block(stub_review["body"]).findings[0]
    assert (stored.id, stored.status, stored.rejected_by) == (
        "F001", FindingStatus.REJECTED, "developer"
    )
    assert (stored.explained_by, stored.rejection_reason) == (["alice"], "caller checks argv")
    assert (
        "· dismissed (developer explained)\n"
        "  - explained by `alice`: caller checks argv"
    ) in stub_review["body"]
    assert "@alice" not in stub_review["body"]  # would notify them every review


def test_main_ignores_an_explanation_from_an_outsider(monkeypatch, stub_review) -> None:
    monkeypatch.setattr(nodes_module, "load_memory", lambda pr: earlier_review())
    monkeypatch.setattr(
        nodes_module, "get_pr_comments", lambda pr: [_reply("stranger", "NONE")]
    )

    def must_not_judge():
        raise AssertionError("an outsider's reply must not reach the judge")

    monkeypatch.setattr(nodes_module, "build_explanation_judge", must_not_judge)

    assert main(["--pr", "42", "--event", "synchronize"]) == 0
    assert parse_state_block(stub_review["body"]).findings[0].status is FindingStatus.OPEN


def test_main_reviews_against_the_loaded_state(monkeypatch, stub_review) -> None:
    # build_context needs the state to choose full vs incremental.
    previous = earlier_review()
    monkeypatch.setattr(nodes_module, "load_memory", lambda pr: previous)
    seen = {}
    monkeypatch.setattr(
        nodes_module,
        "build_context",
        lambda pr, state: seen.update(state=state) or make_context(),
    )

    assert main(["--pr", "42", "--event", "synchronize"]) == 0
    assert seen["state"] is previous


@pytest.mark.parametrize(
    "downloaded, expected_tools",
    [
        (True, ["read_file", "search_code", "list_files"]),
        # The download failed: review from the diff, as without tools.
        (False, []),
    ],
)
def test_main_gives_the_reviewer_tools_for_the_head_commit(
    monkeypatch, stub_review, downloaded, expected_tools
) -> None:
    seen = {}

    def download(folder, commit_sha):
        seen["sha"] = commit_sha
        return downloaded

    def build(name, tools):
        seen["tools"] = [t.name for t in tools]
        return SimpleNamespace(review=lambda ctx: ReviewResult(findings=[]))

    monkeypatch.setattr(nodes_module, "download_reviewed_repo", download)
    monkeypatch.setattr(nodes_module, "build_reviewer", build)

    assert main(["--pr", "42", "--event", "opened"]) == 0
    assert seen == {"sha": make_context().head_sha, "tools": expected_tools}


def node_log_lines(caplog) -> list[str]:
    """The ``[node-x]`` lines of a run, without their times."""
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("[node-")]
    return [line.split(" in ")[0] for line in lines]


def test_main_logs_when_each_node_starts_and_finishes(stub_review, caplog) -> None:
    assert main(["--pr", "42", "--event", "opened"]) == 0

    lines = node_log_lines(caplog)
    assert lines[:4] == [
        "[node-1] load_review_state: start",
        "[node-1] load_review_state: done",
        "[node-2] build_pr_context: start",
        "[node-2] build_pr_context: done",
    ]
    assert len(lines) == 22
    assert lines[-1] == "[node-12] sync_inline_threads: done"


def stub_totals(monkeypatch, agents, iterations=0, checked_again=0, **answers) -> None:
    monkeypatch.setattr(main_module.llm, "agent_totals", agents)
    monkeypatch.setattr(
        main_module, "critic_totals", lambda: (iterations, Counter(answers), checked_again)
    )


def summary_lines(caplog) -> list[str]:
    lines = [r.getMessage() for r in caplog.records]
    return [line.removeprefix("[summary] ") for line in lines if line.startswith("[summary]")]


@pytest.mark.parametrize("provider_fails, tag", [(False, "[done]"), (True, "[failed]")])
def test_main_ends_with_the_totals_of_the_run(
    monkeypatch, stub_review, caplog, provider_fails, tag
) -> None:
    agents = {
        "re-check": AgentTotals(llm_calls=1),
        "logic-reviewer": AgentTotals(llm_calls=4, lookup_rounds=3, lookups=12),
        "critic": AgentTotals(llm_calls=3, lookup_rounds=1, lookups=2),
    }
    stub_totals(monkeypatch, agents, 1, confirmed=1, rejected=1)
    if provider_fails:
        def fail(ctx):
            raise ModelRateLimitError("slow down")

        monkeypatch.setattr(
            nodes_module, "build_reviewer", lambda name, tools: SimpleNamespace(review=fail)
        )

    main(["--pr", "42", "--event", "opened"])

    assert summary_lines(caplog) == [
        "re-check: 1 LLM call",
        "logic-reviewer: 4 LLM calls (3 lookup rounds, 12 lookups)",
        "critic: 3 LLM calls (1 lookup round, 2 lookups)",
        "critic iterations: 1 of 2, no uncertain findings",
        "critic result: 2 findings checked: 1 confirmed, 1 rejected, 0 uncertain",
    ]
    last = caplog.records[-1].getMessage()
    assert last.startswith(tag)
    assert "8 LLM calls in total" in last


def test_main_summary_counts_findings_without_an_answer(monkeypatch, stub_review, caplog) -> None:
    stub_totals(monkeypatch, {}, 1, **{"no answer": 1})
    main(["--pr", "42", "--event", "opened"])
    assert summary_lines(caplog)[-1] == (
        "critic result: 1 finding checked: 0 confirmed, 0 rejected, 0 uncertain, 1 no answer"
    )


@pytest.mark.parametrize(
    "limit, iterations, checked_again, answers, expected",
    [
        (2, 1, 0, {"confirmed": 7}, "1 of 2, no uncertain findings"),
        (2, 2, 1, {"confirmed": 1}, "2 of 2, 1 uncertain finding checked again"),
        (2, 1, 0, {"uncertain": 2}, "1 of 2, the reviewer found nothing about the doubts"),
        (1, 1, 0, {"uncertain": 1}, "1 of 1, the loop is off"),
    ],
)
def test_main_summary_says_how_often_the_critic_ran_and_why(
    monkeypatch, stub_review, caplog, limit, iterations, checked_again, answers, expected
) -> None:
    monkeypatch.setattr(main_module, "MAX_REVIEW_ITERATIONS", limit)
    stub_totals(monkeypatch, {}, iterations, checked_again, **answers)
    main(["--pr", "42", "--event", "opened"])
    assert f"critic iterations: {expected}" in summary_lines(caplog)


@pytest.mark.parametrize(
    "findings, reason",
    [([], "no new findings"), ([make_finding()], "no downloaded code to check against")],
)
def test_main_summary_says_why_the_critic_was_skipped(
    monkeypatch, stub_review, caplog, findings, reason
) -> None:
    stub_totals(monkeypatch, {})
    stub_critic(monkeypatch, findings, {}, downloaded=False)
    main(["--pr", "42", "--event", "opened"])
    assert summary_lines(caplog) == [f"critic iterations: 0 of 2, skipped, {reason}"]


def test_main_logs_no_done_line_for_the_node_that_failed(
    monkeypatch, stub_review, caplog
) -> None:
    def fail(pr, state):
        raise GithubException(500, {"message": "down"})

    monkeypatch.setattr(nodes_module, "build_context", fail)

    assert main(["--pr", "42", "--event", "opened"]) == 1
    assert node_log_lines(caplog)[-1] == "[node-2] build_pr_context: start"


def test_main_skips_a_noop_diff(monkeypatch, stub_review) -> None:
    # Nothing new to review (e.g. "Re-run job" at the same SHA): no LLM
    # call, no second comment, exit 0.
    monkeypatch.setattr(nodes_module, "load_memory", lambda pr: earlier_review())
    monkeypatch.setattr(
        nodes_module, "build_context", lambda pr, state: make_context(diff_mode="noop", diff="")
    )

    def must_not_review(name, tools):
        raise AssertionError("an already-reviewed commit must not reach the LLM")

    monkeypatch.setattr(nodes_module, "build_reviewer", must_not_review)
    monkeypatch.setattr(github_client, "post_review_comment", must_not_post)

    assert main(["--pr", "42", "--event", "synchronize"]) == 0


def test_main_does_not_post_when_the_merge_base_lookup_fails(monkeypatch, stub_review) -> None:
    def raise_not_found(base, head):
        raise GithubException(404, {"message": "Not Found"})

    monkeypatch.setattr(nodes_module, "get_merge_base_sha", raise_not_found)
    monkeypatch.setattr(github_client, "post_review_comment", must_not_post)

    assert main(["--pr", "42", "--event", "synchronize"]) == 1


def test_main_shows_previous_findings_to_the_reviewer(monkeypatch, stub_review) -> None:
    previous = earlier_review()
    monkeypatch.setattr(nodes_module, "load_memory", lambda pr: previous)
    seen = {}

    def review(ctx):
        seen["previous"] = ctx.previous_findings
        return ReviewResult(findings=[])

    monkeypatch.setattr(
        nodes_module, "build_reviewer", lambda name, tools: SimpleNamespace(review=review)
    )

    assert main(["--pr", "42", "--event", "synchronize"]) == 0
    assert seen["previous"] == previous.findings


def test_main_fetches_each_file_with_findings_once(monkeypatch, stub_review) -> None:
    findings = [
        make_finding(file="src/cli.py", line=3),
        make_finding(file="src/fibonacci.py", line=4),
        make_finding(file="src/cli.py", line=9, title="Unclosed file handle"),
    ]
    monkeypatch.setattr(
        nodes_module,
        "build_reviewer",
        lambda name, tools: SimpleNamespace(
            review=lambda ctx: ReviewResult(findings=findings)
        ),
    )
    fetched = []
    monkeypatch.setattr(
        nodes_module,
        "get_file_content",
        lambda path, ref: fetched.append(path) or "line\n" * 20,
    )

    assert main(["--pr", "42", "--event", "opened"]) == 0

    assert fetched == ["src/cli.py", "src/fibonacci.py"]
    state = parse_state_block(stub_review["body"])
    assert [f.id for f in state.findings] == ["F001", "F002", "F003"]


def test_main_does_not_list_a_new_finding_as_previous(monkeypatch, stub_review) -> None:
    # F001 is from an earlier review; F002 is filed this run. The comment's
    # "Previous findings" list holds only F001.
    monkeypatch.setattr(nodes_module, "load_memory", lambda pr: earlier_review())
    new_issue = make_finding(title="Off-by-one in loop")
    monkeypatch.setattr(
        nodes_module,
        "build_reviewer",
        lambda name, tools: SimpleNamespace(
            review=lambda ctx: ReviewResult(findings=[new_issue])
        ),
    )

    assert main(["--pr", "42", "--event", "synchronize"]) == 0

    body = stub_review["body"]
    assert "**Previous findings (1):**" in body
    assert "**F002**" not in body
    assert "### ❗ Issue: F002 — Off-by-one in loop" in body


def test_main_fetches_a_head_file_once_for_recheck_and_filing(monkeypatch, stub_review) -> None:
    # The re-check of F001 and the snippet of new F002 need the same file:
    # one GitHub fetch, shared between the two stages.
    monkeypatch.setattr(nodes_module, "load_memory", lambda pr: earlier_review())
    files = [{"filename": "src/cli.py", "sha": "blob-new", "status": "modified"}]
    monkeypatch.setattr(
        nodes_module, "build_context", lambda pr, state: make_context(changed_files=files)
    )
    new_issue = make_finding(title="Off-by-one in loop")
    monkeypatch.setattr(
        nodes_module,
        "build_reviewer",
        lambda name, tools: SimpleNamespace(
            review=lambda ctx: ReviewResult(findings=[new_issue])
        ),
    )
    fetched = []
    monkeypatch.setattr(
        nodes_module,
        "get_file_content",
        lambda path, ref: fetched.append(path) or "line\n" * 20,
    )

    assert main(["--pr", "42", "--event", "synchronize"]) == 0

    assert fetched == ["src/cli.py"]
    assert [f.id for f in parse_state_block(stub_review["body"]).findings] == ["F001", "F002"]


def test_main_manual_dispatch_does_not_review(monkeypatch, stub_review) -> None:
    # --pr 0 is the workflow_dispatch smoke test: it checks the token and
    # pings the LLM, but never builds a context or posts a review.
    monkeypatch.setattr(main_module.llm, "get_llm", lambda: SimpleNamespace(invoke=lambda msg: SimpleNamespace(content="ok")))
    monkeypatch.setattr(github_client, "post_review_comment", must_not_post)

    assert main(["--pr", "0", "--event", "push"]) == 0


def test_main_manual_dispatch_exits_1_on_config_error(monkeypatch, stub_review) -> None:
    # The --pr 0 smoke test takes the same logged failure path as a review.
    def raise_config_error():
        raise RuntimeError("LLM_MODEL not set")

    monkeypatch.setattr(main_module.llm, "get_llm", raise_config_error)

    assert main(["--pr", "0", "--event", "push"]) == 1


def test_main_exits_1_on_config_error(monkeypatch, stub_review) -> None:
    # Missing LLM config → exit 1 (fails the Action) before any GitHub write.
    def raise_config_error():
        raise RuntimeError("LLM_MODEL not set")

    monkeypatch.setattr(main_module, "resolve_model", raise_config_error)
    monkeypatch.setattr(github_client, "post_review_comment", must_not_post)

    assert main(["--pr", "42", "--event", "opened"]) == 1


def test_main_exits_1_on_an_unusable_provider_even_with_nothing_to_review(
    monkeypatch, stub_review
) -> None:
    # A noop run never uses the model, so without a check at startup a wrong
    # provider would end as a successful run.
    monkeypatch.setenv("LLM_PROVIDER_OR_URL", "google")
    monkeypatch.setattr(
        nodes_module, "build_context", lambda pr, state: make_context(diff_mode="noop", diff="")
    )

    assert main(["--pr", "42", "--event", "reopened"]) == 1


def test_main_exits_1_on_github_api_error(monkeypatch, stub_review) -> None:
    # PyGithub errors (forbidden, missing PR) take the logged failure path,
    # not an uncaught traceback.
    def raise_github_error(pr, body, **kwargs):
        raise GithubException(403, {"message": "Forbidden"})

    monkeypatch.setattr(github_client, "post_review_comment", raise_github_error)

    assert main(["--pr", "42", "--event", "opened"]) == 1


def test_main_exits_1_when_github_cannot_be_reached(monkeypatch, stub_review) -> None:
    # Repeated 503s use up PyGithub's retries and surface as requests'
    # RetryError, which is not a GithubException.
    def raise_retry_error(pr):
        raise requests.exceptions.RetryError("too many 503 error responses")

    monkeypatch.setattr(nodes_module, "load_memory", raise_retry_error)
    monkeypatch.setattr(github_client, "post_review_comment", must_not_post)

    assert main(["--pr", "42", "--event", "synchronize"]) == 1


def test_main_exits_1_on_unparseable_reviewer_output(monkeypatch, stub_review) -> None:
    # An empty comment must never look like a clean review — fail instead.
    def raise_parse_error(ctx):
        raise FindingParseError("invalid JSON")

    monkeypatch.setattr(
        nodes_module, "build_reviewer", lambda name, tools: SimpleNamespace(review=raise_parse_error)
    )
    monkeypatch.setattr(github_client, "post_review_comment", must_not_post)

    assert main(["--pr", "42", "--event", "opened"]) == 1


def test_main_exits_1_on_an_llm_provider_error(monkeypatch, stub_review) -> None:
    # A rate limit or outage on the reviewer call takes the logged failure
    # path, not an uncaught traceback.
    def raise_rate_limit(ctx):
        raise ModelRateLimitError("429 Too Many Requests")

    monkeypatch.setattr(
        nodes_module, "build_reviewer", lambda name, tools: SimpleNamespace(review=raise_rate_limit)
    )
    monkeypatch.setattr(github_client, "post_review_comment", must_not_post)

    assert main(["--pr", "42", "--event", "opened"]) == 1


def test_main_exits_1_when_the_state_block_is_too_large(monkeypatch, stub_review) -> None:
    # A review whose memory can't be saved must not be posted without it —
    # the next run would lose every open finding and restart at F001.
    def raise_too_large(pr):
        raise StateTooLargeError("state block is 30000 chars")

    monkeypatch.setattr(nodes_module, "save_memory", lambda pr, body, state: raise_too_large(pr))
    monkeypatch.setattr(github_client, "post_review_comment", must_not_post)

    assert main(["--pr", "42", "--event", "opened"]) == 1


# --- inline review threads (Step 9b) ---------------------------------------

#: F001 sits on src/cli.py line 12, inside this hunk (new-side lines 10–14).
CLI_IN_DIFF = {"filename": "src/cli.py", "sha": "blob-new", "status": "modified",
               "patch": "@@ -10,5 +10,5 @@\n a\n b\n-c\n+C\n d\n e\n"}


def _bot_thread(finding_id: str, *, resolved: bool, replies=()) -> dict:
    first = {"id": 501, "body": finding_marker(finding_id), "author": "github-actions[bot]",
             "created_at": "2026-11-01T09:00:00+00:00", "author_association": "NONE"}
    return {"id": f"T-{finding_id}", "is_resolved": resolved,
            "comments": [first, *replies]}


def test_main_posts_an_inline_thread_after_the_summary(monkeypatch, stub_review) -> None:
    monkeypatch.setattr(
        nodes_module, "build_context", lambda pr, state: make_context(changed_files=[CLI_IN_DIFF])
    )

    assert main(["--pr", "42", "--event", "opened"]) == 0

    [(name, (pr, head, _, comments), summary_first)] = stub_review["thread_calls"]
    assert (name, pr, head, summary_first) == ("post", 42, "headdef456", True)
    [comment] = comments
    assert (comment["path"], comment["line"], comment["side"]) == ("src/cli.py", 12, "RIGHT")
    assert comment["body"].startswith(finding_marker("F001"))


def test_main_posts_no_thread_for_a_finding_off_the_diff(stub_review) -> None:
    # make_context has no changed files, so nothing is commentable.
    assert main(["--pr", "42", "--event", "opened"]) == 0

    assert "body" in stub_review and stub_review["thread_calls"] == []


def test_main_resolves_the_thread_of_a_fixed_finding(monkeypatch, stub_review) -> None:
    monkeypatch.setattr(nodes_module, "load_memory", lambda pr: earlier_review())
    monkeypatch.setattr(
        nodes_module, "build_context", lambda pr, state: make_context(changed_files=[CLI_IN_DIFF])
    )
    monkeypatch.setattr(
        nodes_module, "get_review_threads", lambda pr: [_bot_thread("F001", resolved=False)]
    )
    monkeypatch.setattr(
        nodes_module,
        "build_rechecker",
        lambda: SimpleNamespace(
            recheck=lambda message: RecheckVerdict(issue_present=False, reason="fixed")
        ),
    )
    monkeypatch.setattr(  # nothing new: the only finding is the fixed one
        nodes_module,
        "build_reviewer",
        lambda name, tools: SimpleNamespace(
            review=lambda ctx: ReviewResult(findings=[])
        ),
    )

    assert main(["--pr", "42", "--event", "synchronize"]) == 0

    assert [(n, a) for n, a, _ in stub_review["thread_calls"]] == [
        ("reply", (42, 501, "✅ Fixed in `headdef456`.")),
        ("resolve", ("T-F001", True)),
    ]


def test_main_dismisses_a_finding_explained_in_its_thread(monkeypatch, stub_review) -> None:
    reply = {"id": 502, "body": "argv is checked by the caller",
             "created_at": "2026-11-01T10:00:00+00:00", "author": "alice",
             "author_association": "COLLABORATOR"}
    monkeypatch.setattr(nodes_module, "load_memory", lambda pr: earlier_review())
    monkeypatch.setattr(
        nodes_module, "build_context", lambda pr, state: make_context(changed_files=[CLI_IN_DIFF])
    )
    monkeypatch.setattr(
        nodes_module,
        "get_review_threads",
        lambda pr: [_bot_thread("F001", resolved=False, replies=[reply])],
    )
    judged = []
    monkeypatch.setattr(
        nodes_module,
        "build_explanation_judge",
        lambda: SimpleNamespace(
            judge=lambda message: judged.append(message)
            or ExplanationVerdict(accepted=True, reason="caller checks argv")
        ),
    )
    monkeypatch.setattr(
        nodes_module,
        "build_reviewer",
        lambda name, tools: SimpleNamespace(
            review=lambda ctx: ReviewResult(findings=[])
        ),
    )

    assert main(["--pr", "42", "--event", "synchronize"]) == 0

    assert len(judged) == 1 and "argv is checked by the caller" in judged[0]
    stored = parse_state_block(stub_review["body"]).findings[0]
    assert (stored.status, stored.explained_by) == (FindingStatus.REJECTED, ["alice"])
    assert [n for n, _, _ in stub_review["thread_calls"]] == ["reply", "resolve"]


def test_main_skips_thread_actions_when_threads_cannot_be_read(monkeypatch, stub_review) -> None:
    # An unread thread list must not look like "no threads": that would
    # post a duplicate inline comment for every open finding.
    def forbidden(pr):
        raise GithubException(403, {"message": "Resource not accessible by integration"})

    monkeypatch.setattr(nodes_module, "get_review_threads", forbidden)
    monkeypatch.setattr(
        nodes_module, "build_context", lambda pr, state: make_context(changed_files=[CLI_IN_DIFF])
    )

    assert main(["--pr", "42", "--event", "opened"]) == 0

    assert "body" in stub_review and stub_review["thread_calls"] == []


def test_main_survives_a_failed_thread_action(monkeypatch, stub_review) -> None:
    def rejected(*args):
        raise GithubException(422, {"message": "line must be part of the diff"})

    monkeypatch.setattr(nodes_module, "post_inline_comments", rejected)
    monkeypatch.setattr(
        nodes_module, "build_context", lambda pr, state: make_context(changed_files=[CLI_IN_DIFF])
    )

    assert main(["--pr", "42", "--event", "opened"]) == 0
    assert "body" in stub_review  # the summary, and so the state, still went out


def test_main_does_not_read_threads_on_a_noop(monkeypatch, stub_review) -> None:
    monkeypatch.setattr(nodes_module, "load_memory", lambda pr: earlier_review())
    monkeypatch.setattr(
        nodes_module, "build_context", lambda pr, state: make_context(diff_mode="noop", diff="")
    )

    def must_not_read(pr):
        raise AssertionError("a noop run must not read threads")

    monkeypatch.setattr(nodes_module, "get_review_threads", must_not_read)

    assert main(["--pr", "42", "--event", "synchronize"]) == 0


def test_main_keeps_the_reply_when_the_token_cannot_resolve(monkeypatch, stub_review, caplog) -> None:
    # Live on PR #10: GITHUB_TOKEN may reply but not resolve. The reply
    # still counts and the run succeeds; the warning says to resolve by hand.
    monkeypatch.setattr(nodes_module, "load_memory", lambda pr: earlier_review())
    monkeypatch.setattr(
        nodes_module, "build_context", lambda pr, state: make_context(changed_files=[CLI_IN_DIFF])
    )
    monkeypatch.setattr(
        nodes_module, "get_review_threads", lambda pr: [_bot_thread("F001", resolved=False)]
    )
    monkeypatch.setattr(
        nodes_module,
        "build_rechecker",
        lambda: SimpleNamespace(
            recheck=lambda message: RecheckVerdict(issue_present=False, reason="fixed")
        ),
    )
    monkeypatch.setattr(
        nodes_module,
        "build_reviewer",
        lambda name, tools: SimpleNamespace(
            review=lambda ctx: ReviewResult(findings=[])
        ),
    )

    def forbidden(thread_id, resolved):
        raise GithubException(400, {"errors": [{"type": "FORBIDDEN"}]})

    monkeypatch.setattr(nodes_module, "set_thread_resolved", forbidden)

    with caplog.at_level("WARNING", logger="pr-reviewer.flow"):
        assert main(["--pr", "42", "--event", "synchronize"]) == 0

    assert [n for n, _, _ in stub_review["thread_calls"]] == ["reply"]
    assert "F001 replied, but the thread could not be resolved" in caplog.text

# --- the critic ------------------------------------------------------------


def stub_critic(monkeypatch, findings, answers, *, downloaded=True) -> list:
    """Let the reviewer report ``findings`` and the critic give ``answers`` by
    finding ID. Returns the IDs of each critic call."""
    asked = []

    def check(context, new_findings, doubts, evidence):
        asked.append([f.id for f in new_findings])
        return {
            i: CriticVerdict(finding_id=i, answer=answer, reason=f"why {i}")
            for i, answer in answers.items()
        }

    monkeypatch.setattr(nodes_module, "download_reviewed_repo", lambda folder, sha: downloaded)
    monkeypatch.setattr(nodes_module, "build_critic", lambda tools: SimpleNamespace(check=check))
    # No evidence, so the critic is not asked again: see stub_loop for that.
    monkeypatch.setattr(
        nodes_module,
        "build_doubt_answerer",
        lambda tools: SimpleNamespace(answer=lambda context, findings, doubts: {}),
    )
    monkeypatch.setattr(
        nodes_module,
        "build_reviewer",
        lambda name, tools: SimpleNamespace(
            review=lambda ctx: ReviewResult(findings=findings)
        ),
    )
    return asked


def visible(posted) -> str:
    """The posted comment without the hidden state block."""
    return posted["body"].split(STATE_BLOCK_PREFIX)[0]


def test_main_applies_the_critics_answers(monkeypatch, stub_review, caplog) -> None:
    findings = [
        make_finding(title="Crashes if user is None", line=2),
        make_finding(title="Divides by zero", line=9),
        make_finding(title="May send twice", line=16),
    ]
    answers = {"F001": "confirmed", "F002": "rejected", "F003": "uncertain"}
    asked = stub_critic(monkeypatch, findings, answers)
    files = [{"filename": "src/cli.py", "sha": "b", "patch": "@@ -0,0 +1,20 @@"}]
    monkeypatch.setattr(
        nodes_module, "build_context", lambda pr, state: make_context(changed_files=files)
    )

    assert main(["--pr", "42", "--event", "opened"]) == 0

    assert asked == [["F001", "F002", "F003"]]
    assert "[status] F002 open → rejected (critic)" in caplog.text
    assert "[judge] F003 → suggestion (critic: uncertain, confidence: 0.90)" in caplog.text
    assert "[judge] overall: request_changes — open: F001 normal medium, F003" in caplog.text
    shown, folded = visible(stub_review).split("<details>")
    assert "### ❗ Issue: F001" in shown and "F002" not in shown
    assert shown.count("Needs verification") == 1
    assert "⚠️ **Needs verification:** why F003" in shown.split("### 💡 Suggestion: F003")[1]
    assert "**F002**" in folded and "why F002" in folded
    saved = parse_state_block(stub_review["body"]).findings
    assert [(f.status, f.rejected_by) for f in saved] == [
        (FindingStatus.OPEN, None),
        (FindingStatus.REJECTED, "critic"),
        (FindingStatus.OPEN, None),
    ]
    [(_, post_args, _)] = stub_review["thread_calls"]
    threads = post_args[-1]
    assert [t["line"] for t in threads] == [2, 16]
    assert "💡 Suggestion: F003" in threads[1]["body"]
    assert "⚠️ **Needs verification:** why F003" in threads[1]["body"]
    assert [f.label for f in saved] == ["normal", "normal", "suggestion"]


@pytest.mark.parametrize("post_fails, exit_code", [(False, 0), (True, 1)])
def test_main_downloads_once_for_both_agents_and_deletes_it_at_the_end(
    monkeypatch, stub_review, post_fails, exit_code
) -> None:
    stub_critic(monkeypatch, [make_finding()], {})
    downloads, critic_saw_the_code = [], []

    def download(folder, commit_sha):
        (folder / "code.py").write_text("x = 1")
        downloads.append(folder)
        return True

    def check(context, findings, doubts, evidence):
        critic_saw_the_code.append((downloads[0] / "code.py").exists())
        return {}

    def fail(*args, **kwargs):
        raise GithubException(500, {"message": "down"})

    monkeypatch.setattr(nodes_module, "download_reviewed_repo", download)
    monkeypatch.setattr(nodes_module, "build_critic", lambda tools: SimpleNamespace(check=check))
    if post_fails:
        monkeypatch.setattr(github_client, "post_review_comment", fail)

    assert main(["--pr", "42", "--event", "opened"]) == exit_code

    assert critic_saw_the_code == [True]
    assert len(downloads) == 1
    assert not downloads[0].exists()


def test_main_approves_when_the_critic_rejected_everything(monkeypatch, stub_review) -> None:
    finding = make_finding(severity=Severity.HIGH)
    stub_critic(monkeypatch, [finding], {"F001": "rejected"})

    assert main(["--pr", "42", "--event", "opened"]) == 0

    assert "**Overall: approve**" in visible(stub_review)
    assert "No issues found. 🎉" in visible(stub_review)
    assert "1 possible issue was checked and dismissed" in visible(stub_review)


def test_main_keeps_labels_and_rates_earlier_findings_on_the_next_push(
    monkeypatch, stub_review
) -> None:
    files = [{"filename": "src/cli.py", "sha": "blob111", "patch": "@@ -0,0 +1,20 @@"}]
    # Confidence alone would make both normal: their saved label must win.
    earlier = [
        make_stored_finding(label="suggestion", severity=Severity.HIGH, confidence=0.99),
        make_stored_finding(id="F002", label="weak", severity=Severity.HIGH, confidence=0.99),
    ]
    state = make_review_state(reviewed_sha="oldsha0001", next_id=3, findings=earlier)
    monkeypatch.setattr(nodes_module, "load_memory", lambda pr: state)
    monkeypatch.setattr(
        nodes_module, "build_context", lambda pr, state: make_context(changed_files=files)
    )
    asked = stub_critic(monkeypatch, [], {})

    assert main(["--pr", "42", "--event", "synchronize"]) == 0

    assert asked == []
    shown, folded = visible(stub_review).split("<details>")
    assert "**Overall: comment**" in shown
    assert "open · suggestion" in shown and "F002" not in shown
    assert "**F002**" in folded
    saved = parse_state_block(stub_review["body"]).findings
    assert [f.label for f in saved] == ["suggestion", "weak"]
    [(_, post_args, _)] = stub_review["thread_calls"]
    assert ["F001" in t["body"] for t in post_args[-1]] == [True]  # none for the weak one


def test_main_does_not_report_a_rejected_finding_again(monkeypatch, stub_review) -> None:
    rejected = make_stored_finding(status=FindingStatus.REJECTED, rejected_by="critic")
    state = make_review_state(reviewed_sha="oldsha0001", findings=[rejected])
    monkeypatch.setattr(nodes_module, "load_memory", lambda pr: state)
    monkeypatch.setattr(
        nodes_module,
        "build_context",
        lambda pr, state: make_context(previous_findings=state.findings),
    )
    asked = stub_critic(monkeypatch, [make_finding()], {})

    assert main(["--pr", "42", "--event", "synchronize"]) == 0

    assert asked == []
    assert visible(stub_review).count("F001") == 1
    assert "dismissed (critic)" in visible(stub_review)
    assert "checked and dismissed" not in visible(stub_review)


@pytest.mark.parametrize("downloaded, calls", [(False, []), (True, [["F001"]])])
def test_main_shows_findings_as_usual_without_the_critics_answer(
    monkeypatch, stub_review, downloaded, calls
) -> None:
    asked = stub_critic(monkeypatch, [make_finding()], {}, downloaded=downloaded)

    assert main(["--pr", "42", "--event", "opened"]) == 0

    assert asked == calls
    assert "### ❗ Issue: F001 — Missing input validation" in visible(stub_review)
    assert parse_state_block(stub_review["body"]).findings[0].status is FindingStatus.OPEN


# --- the critic's loop -----------------------------------------------------


def stub_loop(monkeypatch, findings, critic_answers, evidence, *, limit) -> list:
    """As ``stub_critic``, with one dict of answers per critic run and the
    reviewer's ``evidence`` by finding ID. A run too many raises IndexError.

    Returns the calls in order: ``("critic", ids, doubts, evidence)`` and
    ``("reviewer", ids, doubts)``. Reasons read ``why F001 (1)`` for run 1.
    """
    calls = []

    def check(context, asked, doubts, evidence):
        calls.append(("critic", [f.id for f in asked], doubts, evidence))
        run = sum(call[0] == "critic" for call in calls)
        return {
            i: CriticVerdict(finding_id=i, answer=answer, reason=f"why {i} ({run})")
            for i, answer in critic_answers[run - 1].items()
        }

    def answer(context, asked, doubts):
        calls.append(("reviewer", [f.id for f in asked], doubts))
        return evidence

    stub_critic(monkeypatch, findings, {})
    monkeypatch.setattr(nodes_module, "build_critic", lambda tools: SimpleNamespace(check=check))
    monkeypatch.setattr(
        nodes_module, "build_doubt_answerer", lambda tools: SimpleNamespace(answer=answer)
    )
    monkeypatch.setattr(review_graph_module, "MAX_REVIEW_ITERATIONS", limit)
    return calls


def test_main_sends_only_uncertain_findings_back(monkeypatch, stub_review) -> None:
    findings = [
        make_finding(title="Crashes if user is None", line=2),
        make_finding(title="Divides by zero", line=9),
        make_finding(title="May send twice", line=16),
    ]
    first = {"F001": "confirmed", "F002": "rejected", "F003": "uncertain"}
    evidence = {"F003": "retry.py:21 retries after a timeout"}
    calls = stub_loop(monkeypatch, findings, [first, {"F003": "confirmed"}], evidence, limit=2)

    assert main(["--pr", "42", "--event", "opened"]) == 0

    doubts = {"F003": "why F003 (1)"}
    assert calls == [
        ("critic", ["F001", "F002", "F003"], {}, {}),
        ("reviewer", ["F003"], doubts),
        ("critic", ["F003"], doubts, evidence),
    ]
    assert "### ❗ Issue: F003" in visible(stub_review)
    saved = parse_state_block(stub_review["body"]).findings
    assert [(f.status, f.label) for f in saved] == [
        (FindingStatus.OPEN, "normal"),
        (FindingStatus.REJECTED, "normal"),
        (FindingStatus.OPEN, "normal"),
    ]


@pytest.mark.parametrize("limit", [1, 2, 3])
def test_main_runs_the_critic_at_most_limit_times(monkeypatch, stub_review, limit) -> None:
    # A limit of 1 turns the loop off: the reviewer is never asked.
    calls = stub_loop(
        monkeypatch, [make_finding()], [{"F001": "uncertain"}] * 5, {"F001": "x"}, limit=limit
    )

    assert main(["--pr", "42", "--event", "opened"]) == 0

    assert [call[0] for call in calls] == ["critic", *["reviewer", "critic"] * (limit - 1)]
    assert f"**Needs verification:** why F001 ({limit})" in visible(stub_review)


@pytest.mark.parametrize(
    "evidence, runs",
    [({}, ["critic", "reviewer"]), ({"F001": "x"}, ["critic", "reviewer", "critic"])],
    ids=["the reviewer found nothing", "the second check failed"],
)
def test_main_keeps_the_first_answer_when_a_try_brings_nothing(
    monkeypatch, stub_review, evidence, runs
) -> None:
    calls = stub_loop(
        monkeypatch, [make_finding()], [{"F001": "uncertain"}, {}], evidence, limit=2
    )

    assert main(["--pr", "42", "--event", "opened"]) == 0

    assert [call[0] for call in calls] == runs
    assert "**Needs verification:** why F001 (1)" in visible(stub_review)


def test_main_does_not_loop_when_every_finding_is_settled(monkeypatch, stub_review) -> None:
    calls = stub_loop(monkeypatch, [make_finding()], [{"F001": "confirmed"}], {}, limit=3)

    assert main(["--pr", "42", "--event", "opened"]) == 0

    assert [call[0] for call in calls] == ["critic"]
