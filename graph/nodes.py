"""The review graph's nodes, in run order (wired in ``graph/review_graph.py``).

Each node reads the whole ``ReviewGraphState`` and returns only the fields it
changed. The node → log tag table and the run's three paths are described in
``graph/review_graph.py``.
"""

import logging

from github import GithubException

from agents.reviewer_agents.factory import build_reviewer
from clients.download_reviewed_repo import download_reviewed_repo
from clients.github import (
    get_file_content,
    get_merge_base_sha,
    get_pr_comments,
    get_review_threads,
    post_inline_comments,
    reply_to_review_comment,
    set_thread_resolved,
)
from graph.graph_state import ReviewGraphState
from models.finding import FindingStatus
from models.pr_context import PRContext
from models.review_state import ReviewState
from models.stored_finding import StoredFinding
from orchestrator.comment import render_comment
from orchestrator.context_builder import build_context
from orchestrator.critic import build_critic, build_doubt_answerer
from orchestrator.explanations import (
    EXPLAINABLE_STATUSES,
    apply_explanations,
    build_explanation_judge,
    collect_explanations,
    developer_replies,
)
from orchestrator.judge import judge_finding, overall_rating
from orchestrator.memory import (
    drop_duplicates,
    file_new_findings,
    load_memory,
    resolve_bot_login,
    save_memory,
)
from orchestrator.recheck import (
    apply_outcomes,
    build_rechecker,
    recheck_findings,
    skip_unchanged,
)
from orchestrator.threads import (
    commentable_lines,
    plan_thread_actions,
    thread_replies,
    threads_by_finding,
)
from tools.repo_tools import build_repo_tools

flow = logging.getLogger("pr-reviewer.flow")


def load_review_state_node(graph_state: ReviewGraphState) -> dict:
    """Load the review state from the bot's last comment (empty on a first review)."""
    return {"review_state": load_memory(graph_state.pr_number)}


def build_pr_context_node(graph_state: ReviewGraphState) -> dict:
    """Fetch the PR; the review state decides whether the diff is full,
    incremental (commits since the last review) or noop (nothing new)."""
    pr_context = build_context(graph_state.pr_number, graph_state.review_state)
    if pr_context.diff_mode == "noop":
        # reviewed_sha stays put, so the next run's range still covers any
        # commits that were skipped here.
        flow.info(
            "[exit] nothing new to review — no agent called, nothing posted "
            "(reviewed_sha stays %s)",
            (graph_state.review_state.reviewed_sha or "none")[:10],
        )
    return {"pr_context": pr_context}


def read_review_threads_node(graph_state: ReviewGraphState) -> dict:
    """Read the bot's inline threads, before the explanations: a reply in a
    finding's thread counts as one.

    A failed read leaves ``finding_threads`` None rather than empty, since
    "no threads" would post a duplicate inline comment for every open finding.
    """
    try:
        finding_threads = threads_by_finding(
            get_review_threads(graph_state.pr_number), resolve_bot_login()
        )
    except GithubException as exc:
        flow.warning("[threads] could not read review threads, skipping them — %s", exc)
        return {"finding_threads": None}
    flow.info("[threads] %d finding thread(s) on the PR", len(finding_threads))
    return {"finding_threads": finding_threads}


def recheck_previous_findings_node(graph_state: ReviewGraphState) -> dict:
    """Bring previous findings up to date with the head code, before the
    reviewer runs, so it sees current statuses and does not repeat them.
    Three stages, cheapest first: see ``orchestrator/recheck.py``."""
    review_state, pr_context = graph_state.review_state, graph_state.pr_context
    skipped = skip_unchanged(review_state.findings, review_state.file_shas, pr_context.changed_files)
    review_state, pr_context = _with_findings(review_state, pr_context, skipped.findings)
    flow.info(
        "[skip-check] %d finding(s) to re-check: %s",
        len(skipped.to_recheck),
        ", ".join(f.id for f in skipped.to_recheck) or "none",
    )

    if not skipped.to_recheck:
        flow.info("[agent] recheck_agent not built — no previous finding in a changed file")
        return {"review_state": review_state, "pr_context": pr_context}

    head_file_texts = _fetch_head_file_texts(
        graph_state.head_file_texts, [f.file for f in skipped.to_recheck], pr_context.head_sha
    )
    recheck_agent = build_rechecker()
    flow.info(
        "[agent] calling recheck_agent for %d finding(s): %s",
        len(skipped.to_recheck),
        ", ".join(f.id for f in skipped.to_recheck),
    )
    # One LLM call per finding, not per file: a changed file holding three
    # findings costs three calls (each retried once on unparseable output).
    outcomes = recheck_findings(skipped.to_recheck, head_file_texts, pr_context, recheck_agent)
    flow.info(
        "[agent] recheck_agent done — %d answered, %d unanswered (status kept)",
        len(outcomes),
        len(skipped.to_recheck) - len(outcomes),
    )

    unanswered_files = {f.file for f in skipped.to_recheck if f.id not in outcomes}
    if unanswered_files:
        flow.info(
            "[recheck] not recording %s as reviewed, so the next run asks again",
            ", ".join(sorted(unanswered_files)),
        )
    findings = apply_outcomes(skipped.findings, outcomes, head_file_texts)
    review_state, pr_context = _with_findings(review_state, pr_context, findings)
    return {
        "review_state": review_state,
        "pr_context": pr_context,
        "recheck_unanswered_files": unanswered_files,
        "head_file_texts": head_file_texts,
    }


def check_developer_explanations_node(graph_state: ReviewGraphState) -> dict:
    """Dismiss findings a developer explained, if the judge agrees. Runs
    after the re-check, so a finding that was just resolved is not judged.
    A reply in a finding's inline thread counts like an ``F003: …`` PR
    comment; whose replies count: see ``orchestrator/explanations.py``."""
    review_state, pr_context = graph_state.review_state, graph_state.pr_context
    if not any(f.status in EXPLAINABLE_STATUSES for f in review_state.findings):
        flow.info("[explain] no open finding to explain — comments not read")
        return {}

    in_thread_replies = thread_replies(graph_state.finding_threads or {}, resolve_bot_login())
    # Oldest first, as developer_replies expects, with both sources mixed.
    comments = sorted(
        get_pr_comments(graph_state.pr_number) + in_thread_replies,
        key=lambda c: c["created_at"],
    )
    replies = developer_replies(
        comments,
        pr_author=pr_context.author,
        bot_login=resolve_bot_login(),
    )
    explanations = collect_explanations(replies, review_state.findings)
    if not explanations:
        flow.info(
            "[explain] explanation judge not built — no trusted reply since the "
            "last review names an open finding"
        )
        return {}

    head_file_texts = _fetch_head_file_texts(
        graph_state.head_file_texts,
        [f.file for f in review_state.findings if f.id in explanations],
        pr_context.head_sha,
    )
    judge = build_explanation_judge()
    flow.info(
        "[agent] calling explanation judge for %d finding(s): %s",
        len(explanations),
        ", ".join(explanations),
    )
    findings = apply_explanations(review_state.findings, explanations, head_file_texts, judge)
    review_state, pr_context = _with_findings(review_state, pr_context, findings)
    return {"review_state": review_state, "pr_context": pr_context, "head_file_texts": head_file_texts}


def run_logic_reviewer_node(graph_state: ReviewGraphState) -> dict:
    """Ask the logic reviewer for new issues in the diff. It can look up
    other code of the repo at the head commit, if that could be downloaded.
    The critic uses the same download."""
    pr_context, repo_folder = graph_state.pr_context, graph_state.repo_folder
    reviewer_name = "logic-reviewer"
    if not download_reviewed_repo(repo_folder, pr_context.head_sha):
        repo_folder = None
    tools = build_repo_tools(repo_folder, pr_context.head_sha) if repo_folder else []
    reviewer_agent = build_reviewer(reviewer_name, tools)
    flow.info(
        "[agent] calling reviewer_agent (%s) on the %s diff, %d chars, %d tool(s)",
        reviewer_name,
        pr_context.diff_mode,
        len(pr_context.diff),
        len(tools),
    )
    review_result = reviewer_agent.review(pr_context)
    flow.info("[review] %d finding(s)", len(review_result.findings))
    return {"review_result": review_result, "repo_folder": repo_folder}


def dedupe_and_file_new_findings_node(graph_state: ReviewGraphState) -> dict:
    """Drop repeats of known findings, then file the rest under new IDs.

    Leaves ``pr_context.previous_findings`` as it was: the comment lists
    only earlier findings as "previous".
    """
    review_state, review_result = graph_state.review_state, graph_state.review_result
    # The prompt asks the reviewer not to repeat known issues; this enforces
    # it before any ID is handed out.
    new_findings = drop_duplicates(review_state.findings, review_result.findings)
    flow.info(
        "[dedupe] %d duplicate(s) dropped, %d new",
        len(review_result.findings) - len(new_findings),
        len(new_findings),
    )

    # New findings get the next IDs and a snippet cut from the head file,
    # which a later re-check compares against.
    head_file_texts = _fetch_head_file_texts(
        graph_state.head_file_texts,
        [f.file for f in new_findings],
        graph_state.pr_context.head_sha,
    )
    filed, review_state = file_new_findings(review_state, new_findings, head_file_texts)
    flow.info("[file] %s", ", ".join(f.id for f in filed) or "nothing to file")
    # Show the stored IDs and lines, not the LLM's own, so the visible
    # comment matches the state block. Descriptions stay full-length here.
    review_result = review_result.model_copy(
        update={
            "findings": [
                f.model_copy(update={"id": stored.id, "line": stored.line})
                for f, stored in zip(new_findings, filed)
            ]
        }
    )
    return {
        "review_state": review_state,
        "review_result": review_result,
        "head_file_texts": head_file_texts,
    }


def run_critic_node(graph_state: ReviewGraphState) -> dict:
    """Ask the critic whether the new findings are real. It only answers;
    ``judge_findings`` decides what that means for each finding.

    When it runs again, it checks only the findings the reviewer has brought
    evidence for; the other answers stand.
    """
    pr_context, new_findings = graph_state.pr_context, graph_state.review_result.findings
    if not new_findings:
        flow.info("[agent] critic not called — no new finding")
        return {}
    if graph_state.repo_folder is None:
        flow.warning("[critic] not called — no downloaded code to check against")
        return {}

    evidence = graph_state.critic_evidence
    asked = [f for f in new_findings if f.id in evidence] if evidence else new_findings
    doubts = {i: graph_state.critic_answers[i].reason for i in evidence}
    critic = build_critic(build_repo_tools(graph_state.repo_folder, pr_context.head_sha))
    flow.info("[agent] calling critic for %d finding(s)", len(asked))
    verdicts = critic.check(pr_context, asked, doubts, evidence)
    for finding in asked:
        if verdict := verdicts.get(finding.id):
            flow.info("[critic] %s %s — %s", finding.id, verdict.answer, verdict.reason)
        else:
            flow.info("[critic] %s no answer", finding.id)
    return {
        "critic_answers": graph_state.critic_answers | verdicts,
        "critic_runs": graph_state.critic_runs + 1,
    }


def answer_critic_doubts_node(graph_state: ReviewGraphState) -> dict:
    """Let the reviewer look up what the critic was uncertain about. What it
    finds goes back to the critic; if it finds nothing, the critic's answers stand."""
    pr_context = graph_state.pr_context
    doubts = {i: v.reason for i, v in graph_state.critic_answers.items() if v.answer == "uncertain"}
    findings = [f for f in graph_state.review_result.findings if f.id in doubts]
    flow.info(
        "[agent] calling doubt answerer for %d finding(s): %s", len(findings), ", ".join(doubts)
    )
    answerer = build_doubt_answerer(build_repo_tools(graph_state.repo_folder, pr_context.head_sha))
    evidence = answerer.answer(pr_context, findings, doubts)
    for finding in findings:
        flow.info("[doubt] %s %s", finding.id, evidence.get(finding.id, "nothing found"))
    return {"critic_evidence": evidence}


def judge_findings_node(graph_state: ReviewGraphState) -> dict:
    """Label the new findings, then rate the PR from all open ones. Rules, not
    AI: see ``orchestrator/judge.py``. Earlier findings keep their label."""
    new_ids = {f.id for f in graph_state.review_result.findings}
    findings = []
    for finding in graph_state.review_state.findings:
        if finding.id in new_ids:
            verdict = graph_state.critic_answers.get(finding.id)
            finding = judge_finding(finding, verdict)
            rejected = finding.status is FindingStatus.REJECTED
            flow.info(
                "[judge] %s → %s (critic: %s, confidence: %.2f)",
                finding.id,
                "dismissed" if rejected else finding.label,
                verdict.answer if verdict else "no answer",
                finding.confidence,
            )
            if rejected:
                flow.info("[status] %s open → rejected (critic)", finding.id)
        findings.append(finding)

    rating = overall_rating(findings)
    still_open = [f for f in findings if f.status in EXPLAINABLE_STATUSES]
    flow.info(
        "[judge] overall: %s — open: %s",
        rating,
        ", ".join(f"{f.id} {f.label} {f.severity}" for f in still_open) or "none",
    )
    return {
        "review_state": graph_state.review_state.model_copy(update={"findings": findings}),
        "overall_rating": rating,
    }


def post_summary_comment_node(graph_state: ReviewGraphState) -> dict:
    """Post the summary comment. Posting is saving: the comment carries the
    review state block, so a failed post records nothing and the next run
    starts from the old state."""
    pr_context, review_result = graph_state.pr_context, graph_state.review_result
    review_state = _record_reviewed_code(
        graph_state.review_state, pr_context, graph_state.recheck_unanswered_files
    )
    stored = {f.id: f for f in review_state.findings}
    # Saved descriptions are cut to a limit; the comment shows them in full.
    new_findings = [
        stored[f.id].model_copy(update={"description": f.description})
        for f in review_result.findings
    ]
    comment = render_comment(pr_context, new_findings, graph_state.overall_rating)
    save_memory(graph_state.pr_number, comment, review_state)
    flow.info(
        "[exit] review posted at %s — %d new finding(s), %d in state",
        pr_context.head_sha[:10],
        len(review_result.findings),
        len(review_state.findings),
    )
    return {"review_state": review_state}


def sync_inline_threads_node(graph_state: ReviewGraphState) -> dict:
    """Bring the inline threads in line with the saved review state.

    Runs after the post, so threads follow what was saved. Never raises on
    a GitHub error: the review is already out. A failed post or reply is
    planned again by the next run with new code.
    """
    finding_threads, pr_context = graph_state.finding_threads, graph_state.pr_context
    if finding_threads is None:
        return {}
    pr_number = graph_state.pr_number
    plan = plan_thread_actions(
        graph_state.review_state.findings,
        finding_threads,
        commentable_lines(pr_context.changed_files),
        pr_context.head_sha,
    )
    if plan.new_threads:
        try:
            post_inline_comments(
                pr_number,
                pr_context.head_sha,
                "🤖 AI Review: findings on their lines. The summary comment lists all of them.",
                [t.as_review_comment() for t in plan.new_threads],
            )
            flow.info(
                "[threads] posted %s", ", ".join(t.finding_id for t in plan.new_threads)
            )
        except GithubException as exc:
            flow.warning("[threads] inline comments not posted — %s", exc)
    for update in plan.updates:
        try:
            reply_to_review_comment(pr_number, update.comment_id, update.reply)
        except GithubException as exc:
            flow.warning("[threads] %s reply not posted, retried by the next run with new code — %s", update.finding_id, exc)
            continue
        # Best effort, not retried: the reply already records the status,
        # and GITHUB_TOKEN without contents: write may not (un)resolve.
        action = "resolved" if update.resolve else "unresolved"
        try:
            set_thread_resolved(update.thread_id, update.resolve)
            flow.info("[threads] %s replied and %s", update.finding_id, action)
        except GithubException as exc:
            flow.warning(
                "[threads] %s replied, but the thread could not be %s "
                "(do it by hand) — %s",
                update.finding_id,
                action,
                exc,
            )
    if not plan.new_threads and not plan.updates:
        flow.info("[threads] threads already match the state — nothing to do")
    return {}


def _fetch_head_file_texts(
    head_file_texts: dict[str, str | None], paths: list[str], head_sha: str
) -> dict[str, str | None]:
    """Return a new dict: ``head_file_texts`` plus each of ``paths`` not fetched yet.

    The re-check, the judge and new-finding snippets often need the same
    file, so each is fetched from GitHub at most once per run. Values are as
    ``get_file_content`` returns them: None when the file is missing at
    head, a directory, or too large.
    """
    fetched = dict(head_file_texts)
    for path in paths:
        if path not in fetched:
            fetched[path] = get_file_content(path, ref=head_sha)
    return fetched


def _with_findings(
    review_state: ReviewState, pr_context: PRContext, findings: list[StoredFinding]
) -> tuple[ReviewState, PRContext]:
    """Return ``review_state`` and ``pr_context`` both holding ``findings``.

    For changes to *existing* findings, which must change together: the
    review state is what gets saved, while ``pr_context.previous_findings``
    is what the reviewer and the comment show. Updating only one would post
    statuses that differ from the saved ones.
    """
    return (
        review_state.model_copy(update={"findings": findings}),
        pr_context.model_copy(update={"previous_findings": findings}),
    )


def _record_reviewed_code(
    review_state: ReviewState, pr_context: PRContext, unanswered_files: set[str]
) -> ReviewState:
    """Return ``review_state`` stamped with the code this review covered.

    The next run reads these back: Step 8 diffs from ``reviewed_sha`` and
    checks ``base_ref`` / ``base_merge_sha`` to see if an incremental diff
    is safe; the skip check compares ``file_shas`` to find changed files.

    ``file_shas`` leaves out a file without a blob SHA (if GitHub ever
    sends none) rather than failing the run, and deleted files: GitHub
    reports those with their old blob SHA, which would make them look
    present and unchanged. It also leaves out ``unanswered_files``: with no
    stored SHA, the next skip check re-checks their findings instead of
    calling the file unchanged, which would keep a finding the re-check
    never answered in its old status until the file changes again.
    """
    return review_state.model_copy(
        update={
            "reviewed_sha": pr_context.head_sha,
            "base_ref": pr_context.base_branch,
            "base_merge_sha": get_merge_base_sha(
                pr_context.base_branch, pr_context.head_sha
            ),
            "file_shas": {
                f["filename"]: f["sha"]
                for f in pr_context.changed_files
                if f.get("sha")
                and f.get("status") != "removed"
                and f["filename"] not in unanswered_files
            },
        }
    )
