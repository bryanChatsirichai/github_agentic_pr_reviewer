"""One review run as a LangGraph graph: one node per stage, in a fixed order.

This module wires the graph (nodes, edges, the noop branch, the critic's loop).
The data passed between nodes is ``ReviewGraphState`` in
``graph/graph_state.py``; the nodes are in ``graph/nodes.py``, in run order.

Each node reads the whole ``ReviewGraphState`` and returns only the fields it
changed; LangGraph merges them in (replace, not append) and passes the result
to the next node. Flow-log tags per node, so a CI log line leads back to it:

============================  ==========================================
node                          log tags
============================  ==========================================
load_review_state             ``[memory]``
build_pr_context              ``[route]`` ``[context]``, ``[exit]`` on noop
read_review_threads           ``[threads]``
recheck_previous_findings     ``[skip-check]`` ``[recheck]`` ``[status]``
check_developer_explanations  ``[explain]`` ``[status]``
run_logic_reviewer            ``[download]`` ``[tool]`` ``[review]``
dedupe_and_file_new_findings  ``[dedupe]`` ``[file]``
run_critic                    ``[tool]`` ``[critic]``
answer_critic_doubts          ``[tool]`` ``[doubt]``
judge_findings                ``[judge]`` ``[status]``
post_summary_comment          ``[post]`` ``[exit]``
sync_inline_threads           ``[threads]``
============================  ==========================================

Each node's lines sit between ``[node-x] <name>: start`` and ``… done in 1.2 s``.
A start without a done is the node that failed.

Every LLM agent built or skipped logs an ``[agent]`` line, and every status
change a ``[status]`` line.

A run takes one of three paths, decided by what changed since the last
posted review:

- **Nothing new** (``diff_mode == "noop"``): the head was already reviewed
  (e.g. "Re-run job"), or the new commits touch no file still in the PR.
  The graph ends after ``build_pr_context``: no agent runs, nothing is posted.
- **New code, no previous finding in a changed file**: first review, or the
  edits are elsewhere. The re-check agent does not run. Findings in untouched
  files keep their status; findings in deleted files are resolved without
  an LLM.
- **New code touching a file with a previous finding**: the re-check agent
  runs once per such finding ("is it still there?"), then the reviewer.

With new code, the explanation judge also runs once per open finding that
the PR author or a collaborator explained since the last review
("F003: false positive because …"); an accepted explanation dismisses it.
A reply alone does not start a run, so it is read on the next run with
new code.

When the reviewer found something new, the critic checks those findings
before they are posted: one run for all of them. Findings it is uncertain
about go back to the reviewer, which looks up the critic's doubt, and then to
the critic again, until it has run ``MAX_REVIEW_ITERATIONS`` times. The judge
(plain code) then labels the findings, and sets the PR's overall rating from
all open ones.

Neither the re-check agent nor the explanation judge runs alone: whenever
there is new code, the reviewer looks at it for new issues, since a fix can
introduce one. That is why no edge skips ``run_logic_reviewer``.

Errors from GitHub and the LLM layers propagate out of ``invoke`` unchanged;
``orchestrator.main`` turns them into exit 1. Nothing is posted on failure,
so the review state is not saved either.
"""

import logging
import time
from collections.abc import Callable

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from graph.graph_state import ReviewGraphState
from graph.nodes import (
    answer_critic_doubts_node,
    build_pr_context_node,
    check_developer_explanations_node,
    dedupe_and_file_new_findings_node,
    judge_findings_node,
    load_review_state_node,
    post_summary_comment_node,
    read_review_threads_node,
    recheck_previous_findings_node,
    run_critic_node,
    run_logic_reviewer_node,
    sync_inline_threads_node,
)

flow = logging.getLogger("pr-reviewer.flow")

#: How often the critic may run in one review. 1 turns the loop off: findings
#: it is uncertain about then go straight to the judge. Every extra run costs a
#: reviewer and a critic conversation, but only when a finding is uncertain.
MAX_REVIEW_ITERATIONS = 2

#: In run order: the position is the number in the node's ``[node-x]`` log lines.
NODES: list[tuple[str, Callable[[ReviewGraphState], dict]]] = [
    ("load_review_state", load_review_state_node),
    ("build_pr_context", build_pr_context_node),
    ("read_review_threads", read_review_threads_node),
    ("recheck_previous_findings", recheck_previous_findings_node),
    ("check_developer_explanations", check_developer_explanations_node),
    ("run_logic_reviewer", run_logic_reviewer_node),
    ("dedupe_and_file_new_findings", dedupe_and_file_new_findings_node),
    ("run_critic", run_critic_node),
    ("answer_critic_doubts", answer_critic_doubts_node),
    ("judge_findings", judge_findings_node),
    ("post_summary_comment", post_summary_comment_node),
    ("sync_inline_threads", sync_inline_threads_node),
]


def build_review_graph() -> CompiledStateGraph:
    """Wire the nodes in run order, with two exceptions: a noop run ends early,
    and the critic's doubts loop through the reviewer."""
    builder = StateGraph(ReviewGraphState)
    for number, (name, node) in enumerate(NODES, start=1):
        builder.add_node(name, _with_start_and_done_logs(number, name, node))

    builder.add_edge(START, "load_review_state")
    builder.add_edge("load_review_state", "build_pr_context")
    builder.add_conditional_edges(
        "build_pr_context", route_after_pr_context, ["read_review_threads", END]
    )
    builder.add_edge("read_review_threads", "recheck_previous_findings")
    builder.add_edge("recheck_previous_findings", "check_developer_explanations")
    builder.add_edge("check_developer_explanations", "run_logic_reviewer")
    builder.add_edge("run_logic_reviewer", "dedupe_and_file_new_findings")
    builder.add_edge("dedupe_and_file_new_findings", "run_critic")
    builder.add_conditional_edges(
        "run_critic", route_after_critic, ["answer_critic_doubts", "judge_findings"]
    )
    builder.add_conditional_edges(
        "answer_critic_doubts", route_after_doubts, ["run_critic", "judge_findings"]
    )
    builder.add_edge("judge_findings", "post_summary_comment")
    builder.add_edge("post_summary_comment", "sync_inline_threads")
    builder.add_edge("sync_inline_threads", END)
    return builder.compile()


def _with_start_and_done_logs(
    number: int, name: str, node: Callable[[ReviewGraphState], dict]
) -> Callable[[ReviewGraphState], dict]:
    """Wrap ``node`` so the log lines between its start and done are its own work."""

    def logged_node(graph_state: ReviewGraphState) -> dict:
        flow.info("[node-%d] %s: start", number, name)
        started = time.monotonic()
        update = node(graph_state)
        flow.info("[node-%d] %s: done in %.1f s", number, name, time.monotonic() - started)
        return update

    return logged_node


def route_after_pr_context(graph_state: ReviewGraphState) -> str:
    """End the run when there is nothing new to review."""
    return END if graph_state.pr_context.diff_mode == "noop" else "read_review_threads"


def route_after_critic(graph_state: ReviewGraphState) -> str:
    """Send uncertain findings back to the reviewer while runs are left."""
    uncertain = any(v.answer == "uncertain" for v in graph_state.critic_answers.values())
    runs_left = graph_state.critic_runs < MAX_REVIEW_ITERATIONS
    return "answer_critic_doubts" if uncertain and runs_left else "judge_findings"


def route_after_doubts(graph_state: ReviewGraphState) -> str:
    """Ask the critic again only when the reviewer found something new."""
    return "run_critic" if graph_state.critic_evidence else "judge_findings"
