"""Entry point for the agentic PR reviewer.

Parses the CLI, checks the GitHub and LLM config, runs the review graph and
turns fatal errors into exit 1. The review's stages, and the flow-log tags
each writes, are in ``graph/review_graph.py``; this module writes
``[start]``, ``[github]``, ``[config]``, ``[summary]`` and the final
``[done]`` / ``[failed]``. Run as a module from the repo root:
``python -m orchestrator.main``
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

# LOG_LEVEL sets the ROOT level, so DEBUG traces everything: our pr-reviewer.*
# loggers plus libraries (httpx, openai, langchain, PyGithub, …) — very
# verbose. `or` (not a .get default) so an empty value — e.g. an unset repo
# variable in CI — falls back to INFO instead of crashing on level "".
logging.basicConfig(
    level=(os.environ.get("LOG_LEVEL") or "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
# PyGithub pins its own "github" logger to INFO on import, so the root level
# alone never reaches it. It masks the Authorization header in debug logs.
logging.getLogger("github").setLevel(logging.getLogger().level)
# Flow trace: one line per pipeline stage plus the route taken (skip /
# review, later full / incremental / noop). Pinned to INFO so the run's
# audit trail survives a quieter LOG_LEVEL (WARNING, ERROR).
logging.getLogger("pr-reviewer.flow").setLevel(logging.INFO)
logger = logging.getLogger("pr-reviewer")
flow = logging.getLogger("pr-reviewer.flow")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI args. Returns Namespace with `.pr` (int) and `.event` (str)."""
    parser = argparse.ArgumentParser(description="Agentic PR reviewer")
    # Which PR to review — GitHub PR number, e.g. 123 in github.com/you/repo/pull/123.
    # Defaults to 0 for manual dispatch runs (no PR context).
    parser.add_argument("--pr", type=int, default=0, help="Pull request number")
    # Why we're running — the GitHub Actions event types the workflow sends:
    #   opened      → pull_request trigger: PR created (full review).
    #   synchronize → pull_request trigger: commit pushed to open PR branch
    #                 (incremental review + re-check of previous findings).
    #   reopened    → pull_request trigger: closed PR opened again (full review).
    #   push        → manual dispatch only: "Run workflow" button / gh CLI
    #                 (testing path — the push trigger itself is not enabled).
    parser.add_argument(
        "--event",
        choices=["opened", "synchronize", "reopened", "push"],
        default="push",
        help="PR event that triggered the review",
    )
    return parser.parse_args(argv)


def run_review(pr_number: int) -> ReviewResult | None:
    """Review one PR through the review graph; None when there was nothing new.

    The stages and their log tags are described in ``graph/review_graph.py``.
    Raises whatever the config, GitHub and LLM layers raise; ``main`` turns
    those into exit 1.
    """
    # Config errors (a missing setting, an unusable provider) raise here, before
    # any GitHub write: fail fast rather than half way through a review.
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
            # Manual workflow-dispatch test path: proves the runner boots,
            # without needing a real PR to review.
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
