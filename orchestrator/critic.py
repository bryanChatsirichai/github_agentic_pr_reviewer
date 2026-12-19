"""The critic: checks each new finding against the code before it is posted.

A second agent with the reviewer's lookup tools answers ``confirmed``,
``rejected`` or ``uncertain`` for every new finding. What each answer does to
a finding is decided by the judge (``orchestrator/judge.py``).

``DoubtAnswerer`` is the other half of the critic's loop: the reviewer looks up
what the critic was uncertain about, and the critic checks again with that
evidence. How often is decided in ``graph/review_graph.py``.
"""

import logging
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TypeVar

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.tools import BaseTool
from pydantic import BaseModel

from agents.llm import get_llm
from agents.reviewer_agents.factory import PROMPTS_DIR, render_pr_context
from agents.structured import ask_structured
from agents.tool_loop import look_up_code
from models.critic_verdict import CriticReview, CriticVerdict
from models.doubt_answer import DoubtAnswers
from models.finding import Finding
from models.pr_context import PRContext

flow = logging.getLogger("pr-reviewer.flow")

__all__ = ["Critic", "DoubtAnswerer", "build_critic", "build_doubt_answerer", "critic_totals"]

T = TypeVar("T", bound=BaseModel)

#: For the run summary: how often the critic ran in this process (one review
#: run), its latest answer by finding ID, and the findings it checked again.
_iterations = 0
_answers: dict[str, str] = {}
_checked_again: set[str] = set()


def critic_totals() -> tuple[int, Counter[str], int]:
    """How often the critic ran, failed runs included; how many findings got
    each answer (``no answer`` for those without one); and how many findings it
    checked more than once."""
    return _iterations, Counter(_answers.values()), len(_checked_again)


@dataclass(frozen=True)
class _LookupAgent:
    """A prompt bound to a chat model and lookup tools."""

    system_prompt: str
    llm: BaseChatModel
    tools: Sequence[BaseTool]

    def _look_up_and_fill_in(
        self, schema: type[T], context: PRContext, findings_text: str, *, name: str, tag: str
    ) -> T | None:
        """Look up code, then return the answer as a ``schema`` object; None after any error.

        ``name`` is the agent's in the run summary, ``tag`` its log tag.
        """
        messages = [
            SystemMessage(self.system_prompt),
            HumanMessage(f"{render_pr_context(context)}\n\n{findings_text}"),
        ]
        try:
            conversation, _ = look_up_code(self.llm, messages, self.tools, name)
            answer = ask_structured(self.llm, conversation, schema)
        # Not only ModelError: providers also raise errors LangChain does not
        # map to it, and these agents must not cost a review that works without them.
        except Exception as exc:
            flow.warning("[%s] failed — %s: %s", tag, type(exc).__name__, exc)
            return None
        if answer is None:
            flow.warning("[%s] no usable answer", tag)
        return answer


class Critic(_LookupAgent):
    """The critic agent: ``critic.md`` bound to a chat model and lookup tools."""

    def check(
        self,
        context: PRContext,
        findings: list[Finding],
        doubts: Mapping[str, str] | None = None,
        evidence: Mapping[str, str] | None = None,
    ) -> dict[str, CriticVerdict]:
        """Check ``findings`` in one conversation; return the verdicts by finding ID.

        For a second check, ``doubts`` holds the critic's earlier reasons and
        ``evidence`` the reviewer's answers to them, both by finding ID.

        A finding without an answer and a reason is left out, so after any
        error the result is empty. Never raises.
        """
        global _iterations
        _iterations += 1
        for finding in findings:
            if finding.id in _answers:
                _checked_again.add(finding.id)  # its earlier answer stands until a new one
            else:
                _answers[finding.id] = "no answer"
        review = self._look_up_and_fill_in(
            CriticReview,
            context,
            _render_findings(findings, doubts or {}, evidence or {}),
            name="critic",
            tag="critic",
        )
        if review is None:
            return {}
        # The PR text also lists earlier findings, which are not the critic's to change.
        asked = {f.id for f in findings}
        # No reason means no proof, which a rejection needs.
        verdicts = {v.finding_id: v for v in review.verdicts if v.finding_id in asked and v.reason}
        _answers.update({i: v.answer for i, v in verdicts.items()})
        return verdicts


class DoubtAnswerer(_LookupAgent):
    """The reviewer answering the critic: ``answer-critic-doubts.md`` bound to
    a chat model and lookup tools."""

    def answer(
        self, context: PRContext, findings: list[Finding], doubts: Mapping[str, str]
    ) -> dict[str, str]:
        """Return what the code says about each doubt, by finding ID.

        ``doubts`` holds the critic's reasons by finding ID. A doubt that could
        not be settled is left out, so after any error the result is empty.
        Never raises.
        """
        form = self._look_up_and_fill_in(
            DoubtAnswers,
            context,
            _render_findings(findings, doubts, {}),
            name="doubt answerer",
            tag="doubt",
        )
        if form is None:
            return {}
        asked = {f.id for f in findings}
        return {a.finding_id: a.evidence for a in form.answers if a.finding_id in asked and a.evidence}


def build_critic(tools: Sequence[BaseTool]) -> Critic:
    """Build the critic from ``prompts/critic.md`` + ``get_llm()``."""
    prompt = (PROMPTS_DIR / "critic.md").read_text(encoding="utf-8").strip()
    return Critic(system_prompt=prompt, llm=get_llm("critic"), tools=tools)


def build_doubt_answerer(tools: Sequence[BaseTool]) -> DoubtAnswerer:
    """Build the doubt answerer from ``prompts/answer-critic-doubts.md`` + ``get_llm()``."""
    prompt = (PROMPTS_DIR / "answer-critic-doubts.md").read_text(encoding="utf-8").strip()
    return DoubtAnswerer(system_prompt=prompt, llm=get_llm("doubt answerer"), tools=tools)


def _render_findings(
    findings: list[Finding], doubts: Mapping[str, str], evidence: Mapping[str, str]
) -> str:
    """One line per finding, followed by its doubt and evidence, if any.

    Without the reviewer's confidence, which would sway the critic.
    """
    lines = ["## Findings to check"]
    for f in findings:
        text = f"{f.id} {f.file}:{f.line} ({f.severity}) — {f.title}: {f.description}"
        lines.append(f"- {' '.join(text.split())}")
        # Both already fit on one line: their models collapse whitespace.
        if f.id in doubts:
            lines.append(f"  - The critic's doubt: {doubts[f.id]}")
        if f.id in evidence:
            lines.append(f"  - The reviewer's evidence: {evidence[f.id]}")
    return "\n".join(lines)
