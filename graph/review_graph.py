"""One review run as a LangGraph graph: one node per stage, in a fixed order.

This module wires the graph. The nodes are in ``graph/nodes.py``, and the data
they pass on is ``ReviewGraphState`` (``graph/graph_state.py``). The log tags
each node writes are listed in the design doc, section 7.

The paths a run can take:

- **Nothing new** (``diff_mode == "noop"``): the graph ends after
  ``build_pr_context``. No agent runs and nothing is posted.
- **New code**: the graph runs to the end. The re-check agent, the explanation
  judge and the critic are called only when they have something to check, but
  no edge skips ``run_logic_reviewer``, since a fix can introduce a new issue.
- **The critic is uncertain**: ``answer_critic_doubts`` and ``run_critic``
  repeat until the reviewer finds nothing new or the critic has run
  ``MAX_REVIEW_ITERATIONS`` times.

Errors from GitHub and the LLM propagate out of ``invoke`` unchanged, and
``orchestrator.main`` turns them into exit 1. A run that fails before
``post_summary_comment`` saves nothing, because posting is saving.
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
from review_limits import MAX_REVIEW_ITERATIONS

flow = logging.getLogger("pr-reviewer.flow")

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
    """Wrap ``node`` so the log lines between its start and done are its own work.

    A start without a done is the node that failed.
    """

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
