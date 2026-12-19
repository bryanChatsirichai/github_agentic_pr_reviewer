"""Unit tests for orchestrator.critic. The chat model is scripted; no network."""

from collections import Counter
from types import SimpleNamespace

import pytest
from langchain_core.exceptions import ModelRateLimitError
from langchain_core.messages import AIMessage
from langchain_core.tools import tool

from models.critic_verdict import CriticReview, CriticVerdict
from models.doubt_answer import DoubtAnswer, DoubtAnswers
from orchestrator import critic as critic_module
from orchestrator.critic import Critic, DoubtAnswerer, critic_totals
from tests.helpers import (
    ScriptedToolModel,
    lookup_request,
    make_context,
    make_finding,
)


@pytest.fixture(autouse=True)
def no_totals_yet(monkeypatch) -> None:
    monkeypatch.setattr(critic_module, "_iterations", 0)
    monkeypatch.setattr(critic_module, "_answers", {})
    monkeypatch.setattr(critic_module, "_checked_again", set())


def verdict(
    answer: str, reason: str = "line 10\nblocks zero", finding_id: str = "F001"
) -> CriticVerdict:
    return CriticVerdict(finding_id=finding_id, answer=answer, reason=reason)


# --- Critic.check ----------------------------------------------------------


class FakeChatModel(ScriptedToolModel):
    """Replays ``replies`` for the lookups, then ``form`` (None = always unusable)."""

    def __init__(self, *replies, form=None):
        super().__init__(*replies)
        self.form = form

    def with_structured_output(self, schema, *, include_raw=False):
        def fill_in(messages):
            self.calls.append(messages)
            return {"raw": AIMessage(""), "parsed": self.form, "parsing_error": None}

        return SimpleNamespace(invoke=fill_in)


@tool
def search(text: str) -> str:
    """Search."""
    return f"result for {text}"


def review(*verdicts: CriticVerdict) -> CriticReview:
    return CriticReview(verdicts=list(verdicts))


def check(llm: FakeChatModel, *finding_ids: str) -> dict[str, CriticVerdict]:
    findings = [make_finding(id=i, title=f"Title {i}", confidence=0.87) for i in finding_ids]
    return Critic(system_prompt="prompt", llm=llm, tools=[search]).check(make_context(), findings)


def test_check_answers_from_its_lookups() -> None:
    answers = [verdict("confirmed", finding_id="F002"), verdict("rejected", finding_id="F003")]
    llm = FakeChatModel(lookup_request("get_user"), AIMessage("done"), form=review(*answers))

    assert check(llm, "F002", "F003") == {"F002": answers[0], "F003": answers[1]}
    assert critic_totals() == (1, Counter(confirmed=1, rejected=1), 0)

    asked = llm.calls[0][1].content
    assert make_context().diff.splitlines()[0] in asked
    assert "Title F002" in asked and "Title F003" in asked
    # The reviewer's confidence would sway the critic.
    assert "0.87" not in asked
    assert "result for get_user" in [m.content for m in llm.calls[-1]]


def test_check_ignores_findings_it_was_not_asked_about() -> None:
    # The PR text lists earlier findings too; their status is not the critic's to change.
    form = review(verdict("rejected", finding_id="F001"), verdict("rejected", finding_id="F002"))
    assert set(check(FakeChatModel(AIMessage("done"), form=form), "F002")) == {"F002"}


def test_an_answer_without_a_reason_counts_as_no_answer() -> None:
    # Otherwise a finding could be rejected without any proof.
    form = review(verdict("rejected", " \n"), verdict("rejected", finding_id="F002"))
    assert set(check(FakeChatModel(AIMessage("done"), form=form), "F001", "F002")) == {"F002"}
    assert critic_totals() == (1, Counter({"no answer": 1, "rejected": 1}), 0)


@pytest.mark.parametrize(
    "llm",
    [
        FakeChatModel(lookup_request("a"), ModelRateLimitError("slow down")),
        FakeChatModel(ValueError("request too large")),
        FakeChatModel(AIMessage("done")),
    ],
    ids=["provider error", "unmapped error", "unusable form"],
)
def test_a_failure_gives_no_verdicts(llm, caplog) -> None:
    assert check(llm, "F001") == {}
    assert "[critic]" in caplog.text
    assert critic_totals() == (1, Counter({"no answer": 1}), 0)  # it cost calls too


# --- a second check, after the reviewer answered the critic's doubt ----------

DOUBTS = {"F003": "can't tell if the retry runs"}


def test_a_second_check_shows_the_doubt_and_the_evidence() -> None:
    llm = FakeChatModel(AIMessage("done"), form=review(verdict("confirmed", finding_id="F003")))
    critic = Critic(system_prompt="prompt", llm=llm, tools=[search])

    critic.check(make_context(), [make_finding(id="F003")], DOUBTS, {"F003": "retry.py:21 retries"})

    asked = llm.calls[0][1].content
    assert "can't tell if the retry runs" in asked
    assert "retry.py:21 retries" in asked


def test_a_failed_second_check_keeps_the_first_answer_in_the_totals() -> None:
    check(FakeChatModel(AIMessage("done"), form=review(verdict("uncertain"))), "F001")
    assert check(FakeChatModel(ValueError("request too large")), "F001") == {}
    assert critic_totals() == (2, Counter(uncertain=1), 1)


# --- DoubtAnswerer.answer ----------------------------------------------------


def answer_doubts(llm: FakeChatModel, *finding_ids: str) -> dict[str, str]:
    findings = [make_finding(id=i, title=f"Title {i}") for i in finding_ids]
    answerer = DoubtAnswerer(system_prompt="prompt", llm=llm, tools=[search])
    return answerer.answer(make_context(), findings, DOUBTS)


def test_doubts_are_answered_from_lookups() -> None:
    form = DoubtAnswers(answers=[DoubtAnswer(finding_id="F003", evidence="retry.py:21\nretries")])
    llm = FakeChatModel(lookup_request("retry"), AIMessage("done"), form=form)

    assert answer_doubts(llm, "F003") == {"F003": "retry.py:21 retries"}

    asked = llm.calls[0][1].content
    assert "Title F003" in asked and "can't tell if the retry runs" in asked
    assert "result for retry" in [m.content for m in llm.calls[-1]]


def test_evidence_that_is_empty_or_not_asked_for_is_ignored() -> None:
    # Either would send the critic to check a finding without anything new.
    answers = [DoubtAnswer(finding_id="F003", evidence=" \n"), DoubtAnswer(finding_id="F001", evidence="x")]
    llm = FakeChatModel(AIMessage("done"), form=DoubtAnswers(answers=answers))
    assert answer_doubts(llm, "F003") == {}


@pytest.mark.parametrize(
    "llm",
    [FakeChatModel(ValueError("request too large")), FakeChatModel(AIMessage("done"))],
    ids=["provider error", "unusable form"],
)
def test_a_failure_gives_no_evidence(llm, caplog) -> None:
    assert answer_doubts(llm, "F003") == {}
    assert "[doubt]" in caplog.text
