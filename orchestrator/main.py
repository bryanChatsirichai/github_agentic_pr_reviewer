"""Entry point for the agentic PR reviewer: ``python -m orchestrator.main``.

Parses the CLI, checks the GitHub and LLM config, runs the review graph
(``graph/review_graph.py``) and turns fatal errors into exit 1.
"""

import argparse
import logging
import os
import tempfile
from pathlib import Path

from dotenv import load_dotenv
from github import GithubException
from langchain_core.exceptions import ModelError
from requests.exceptions import RequestException

from agents import llm
from agents.llm import resolve_model
from agents.reviewer_agents.parser import FindingParseError
from clients.github import verify_connection
from graph.graph_state import ReviewGraphState
from graph.review_graph import build_review_graph
from models.review_result import ReviewResult
from orchestrator.critic import critic_totals
from orchestrator.memory import StateTooLargeError
from review_limits import MAX_REVIEW_ITERATIONS

load_dotenv()

# The root level, so DEBUG also shows the libraries' logs. `or`, not a .get
# default: an unset repo variable arrives in CI as "", which is no valid level.
logging.basicConfig(
    level=(os.environ.get("LOG_LEVEL") or "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
# PyGithub pins its own "github" logger to INFO on import, so the root level
# alone never reaches it. It masks the Authorization header in debug logs.
logging.getLogger("github").setLevel(logging.getLogger().level)
# Pinned to INFO so the run's audit trail survives a quieter LOG_LEVEL.
logging.getLogger("pr-reviewer.flow").setLevel(logging.INFO)
logger = logging.getLogger("pr-reviewer")
flow = logging.getLogger("pr-reviewer.flow")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI args into ``.pr`` (int) and ``.event`` (str)."""
    parser = argparse.ArgumentParser(description="Agentic PR reviewer")
    # 0 is a manual workflow run, which has no PR.
    parser.add_argument("--pr", type=int, default=0, help="Pull request number")
    # Only logged: the saved state decides between a full and an incremental
    # review. "push" is what the workflows pass for a manual run.
    parser.add_argument(
        "--event",
        choices=["opened", "synchronize", "reopened", "push"],
        default="push",
        help="PR event that triggered the review",
    )
    return parser.parse_args(argv)


def run_review(pr_number: int) -> ReviewResult | None:
    """Review one PR through the review graph; None when there was nothing new.

    Raises whatever the config, GitHub and LLM layers raise; ``main`` turns
    those into exit 1.
    """
    # A config error raises here, before any GitHub write.
    provider, model = resolve_model()
    flow.info("[config] provider=%s model=%s", provider, model)
    # Built only to check the provider: a run with nothing new to review never
    # uses the model, and would otherwise succeed with a wrong setting.
    llm.get_llm()
    # The folder the graph downloads the reviewed repo into. Deleted here, because
    # a last node in the graph would not run after a failure.
    with tempfile.TemporaryDirectory(prefix="reviewed-repo-", ignore_cleanup_errors=True) as folder:
        output = build_review_graph().invoke(
            ReviewGraphState(pr_number=pr_number, repo_folder=Path(folder))
        )
    # A noop run ends before the reviewer, so review_result is never set.
    return output.get("review_result")


def _log_summary(result: ReviewResult | None) -> None:
    """Log what each agent used, how often the critic ran and what it answered.

    ``result`` is None when the run failed or had nothing new to review.
    """
    iterations, answers, checked_again = critic_totals()
    for agent, used in llm.agent_totals.items():
        line = _count(used.llm_calls, "LLM call")
        if used.lookup_rounds:
            rounds, lookups = _count(used.lookup_rounds, "lookup round"), _count(used.lookups, "lookup")
            line += f" ({rounds}, {lookups})"
        flow.info("[summary] %s: %s", agent, line)
    if iterations:
        if checked_again:
            why = f"{_count(checked_again, 'uncertain finding')} checked again"
        elif not answers["uncertain"]:
            why = "no uncertain findings"
        elif MAX_REVIEW_ITERATIONS == 1:
            why = "the loop is off"
        else:
            why = "the reviewer found nothing about the doubts"
        flow.info(
            "[summary] critic iterations: %d of %d, %s", iterations, MAX_REVIEW_ITERATIONS, why
        )
        shown = ["confirmed", "rejected", "uncertain"]
        if "no answer" in answers:
            shown.append("no answer")
        flow.info(
            "[summary] critic result: %s checked: %s",
            _count(answers.total(), "finding"),
            ", ".join(f"{answers[answer]} {answer}" for answer in shown),
        )
    elif result is not None:
        # The critic runs whenever there are findings and code to check them against.
        reason = "no downloaded code to check against" if result.findings else "no new findings"
        flow.info(
            "[summary] critic iterations: 0 of %d, skipped, %s", MAX_REVIEW_ITERATIONS, reason
        )


def _count(number: int, noun: str) -> str:
    """``1 lookup``, ``2 lookups``."""
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    flow.info("[start] PR #%s event=%s", args.pr, args.event)

    try:
        repo_full_name = verify_connection()
        flow.info("[github] connected to %s", repo_full_name)
        if args.pr == 0:
            flow.info("[route] manual dispatch (--pr 0) — LLM smoke test only")
            chat_model = llm.get_llm()
            response = chat_model.invoke("Testing what model is being used")
            logger.info("LLM replied: %.200s", response.content)
            logger.debug("Full LLM response: %r", response)
            flow.info(
                "[done] exit 0 — manual dispatch OK, no review, %d LLM call(s)",
                llm.llm_call_count(),
            )
            return 0
        result = run_review(args.pr)
    except (
        RuntimeError,  # missing config: token, repo, provider or API key
        GithubException,
        FindingParseError,
        StateTooLargeError,
        ModelError,  # the reviewer's LLM call failed; re-check/judge errors never get here
        RequestException,  # GitHub unreachable after PyGithub's retries (not wrapped by it)
    ) as exc:
        # Fail loudly: an empty or missing comment must never look like a
        # clean review. The message names the cause; the traceback is DEBUG only.
        _log_summary(None)
        flow.error(
            "[failed] exit 1, nothing posted, %s in total — %s: %s",
            _count(llm.llm_call_count(), "LLM call"),
            type(exc).__name__,
            exc,
            exc_info=logger.isEnabledFor(logging.DEBUG),
        )
        return 1
    _log_summary(result)
    flow.info(
        "[done] exit 0 — %s, %s in total",
        "skipped, nothing new" if result is None else "review posted",
        _count(llm.llm_call_count(), "LLM call"),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
