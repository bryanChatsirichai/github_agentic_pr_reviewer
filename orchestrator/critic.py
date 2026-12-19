"""The critic: checks each new finding against the code before it is posted.

A second agent with the reviewer's lookup tools answers ``confirmed``,
``rejected`` or ``uncertain`` for every new finding. Without an answer, a
finding stays as the reviewer reported it.
"""

import logging
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.tools import BaseTool

from agents.llm import get_llm
from agents.reviewer_agents.factory import PROMPTS_DIR, render_pr_context
from agents.structured import ask_structured
from agents.tool_loop import look_up_code
from models.critic_verdict import CriticReview, CriticVerdict
from models.finding import Finding, FindingStatus
from models.pr_context import PRContext
from models.stored_finding import MAX_DESCRIPTION_CHARS, StoredFinding, cut_text
from orchestrator.memory import transition

flow = logging.getLogger("pr-reviewer.flow")

__all__ = ["Critic", "add_doubt", "apply_verdict", "build_critic", "critic_totals"]

#: For the run summary: how often the critic ran in this process (one review
#: run), and its latest answer by finding ID.
_iterations = 0
_answers: dict[str, str] = {}


def critic_totals() -> tuple[int, Counter[str]]:
    """How often the critic ran, failed runs included, and how many findings
    got each answer (``no answer`` for those without one)."""
    return _iterations, Counter(_answers.values())


@dataclass(frozen=True)
class Critic:
    """The critic agent: ``critic.md`` bound to a chat model and lookup tools."""

    system_prompt: str
    llm: BaseChatModel
    tools: Sequence[BaseTool]

    def check(self, context: PRContext, findings: list[Finding]) -> dict[str, CriticVerdict]:
        """Check ``findings`` in one conversation; return the verdicts by finding ID.

        A finding without an answer and a reason is left out, so after any
        error the result is empty. Never raises.
        """
        global _iterations
        _iterations += 1
        _answers.update({f.id: "no answer" for f in findings})
        messages = [
            SystemMessage(self.system_prompt),
            HumanMessage(f"{render_pr_context(context)}\n\n{_render_findings(findings)}"),
        ]
        try:
            conversation, _ = look_up_code(self.llm, messages, self.tools, "critic")
            review = ask_structured(self.llm, conversation, CriticReview)
        # Not only ModelError: providers also raise errors LangChain does not
        # map to it, and the critic must not cost a review that works without it.
        except Exception as exc:
            flow.warning("[critic] failed — %s: %s", type(exc).__name__, exc)
            return {}
        if review is None:
            flow.warning("[critic] no usable answer")
            return {}
        # The PR text also lists earlier findings, which are not the critic's to change.
        asked = {f.id for f in findings}
        # No reason means no proof, which a rejection needs.
        verdicts = {v.finding_id: v for v in review.verdicts if v.finding_id in asked and v.reason}
        _answers.update({i: v.answer for i, v in verdicts.items()})
        return verdicts


def build_critic(tools: Sequence[BaseTool]) -> Critic:
    """Build the critic from ``prompts/critic.md`` + ``get_llm()``."""
    prompt = (PROMPTS_DIR / "critic.md").read_text(encoding="utf-8").strip()
    return Critic(system_prompt=prompt, llm=get_llm("critic"), tools=tools)


def _render_findings(findings: list[Finding]) -> str:
    """One line per finding, without the reviewer's confidence, which would sway the critic."""
    lines = [
        f"- {f.id} {f.file}:{f.line} ({f.severity}) — {f.title}: {f.description}"
        for f in findings
    ]
    return "\n".join(["## Findings to check", *(" ".join(line.split()) for line in lines)])


def apply_verdict(finding: StoredFinding, verdict: CriticVerdict) -> StoredFinding:
    """Return ``finding`` as the critic's answer leaves it.

    Rejected → status ``rejected`` with the reason; uncertain → still open,
    with the doubt in its description; confirmed → unchanged.
    """
    if verdict.answer == "rejected":
        rejected = transition(finding, FindingStatus.REJECTED, rejected_by="critic")
        return rejected.model_copy(update={"rejection_reason": verdict.reason})
    if verdict.answer == "uncertain":
        # Cut: a description over the limit makes the saved state unreadable.
        description = cut_text(
            add_doubt(finding.description, verdict.reason), MAX_DESCRIPTION_CHARS
        )
        return finding.model_copy(update={"description": description})
    return finding


def add_doubt(description: str, reason: str) -> str:
    """Put the critic's doubt in front of a finding's description, so the
    summary comment and the inline thread both show it."""
    return f"⚠️ **Needs verification:** {reason}\n\n{description}"
