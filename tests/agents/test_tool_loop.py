"""Unit tests for agents.tool_loop, with a scripted model and toy tools."""

import itertools
import logging

import pytest
from langchain_core.exceptions import ModelRateLimitError
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import ToolException, tool

from agents import tool_loop
from agents.llm import AgentTotals, agent_totals
from agents.tool_loop import look_up_code
from tests.helpers import ScriptedToolModel, lookup_request

QUESTION = [HumanMessage("the diff")]


@tool
def search(text: str) -> str:
    """Toy search."""
    if text == "boom":
        raise ToolException("search failed")
    return f"found {text}"


search.handle_tool_error = True


@pytest.fixture(autouse=True)
def no_totals_yet() -> None:
    agent_totals.pop("toy agent", None)


def run(*replies):
    model = ScriptedToolModel(*replies)
    conversation, reply = look_up_code(model, QUESTION, [search], "toy agent")
    return model, conversation, reply


def test_no_lookup_costs_one_call_and_leaves_the_conversation_alone() -> None:
    model, conversation, reply = run(AIMessage("my review"))

    assert len(model.calls) == 1
    assert conversation == QUESTION
    assert reply.content == "my review"


def test_results_of_a_round_go_back_to_the_model_together() -> None:
    model, conversation, reply = run(lookup_request("a", "b"), AIMessage("done"))

    assert len(model.calls) == 2
    assert [m.content for m in model.calls[1][2:]] == ["found a", "found b"]
    # Providers match each result to its request by ID.
    requested = [call["id"] for call in model.calls[1][1].tool_calls]
    assert [m.tool_call_id for m in model.calls[1][2:]] == requested
    assert conversation == model.calls[1]
    assert reply.content == "done"


def test_a_failed_or_unknown_tool_is_reported_to_the_model() -> None:
    unknown = AIMessage("", tool_calls=[{"name": "delete_repo", "args": {}, "id": "x"}])
    model, _, _ = run(lookup_request("boom"), unknown, AIMessage("done"))

    assert model.calls[1][-1].content == "search failed"
    assert model.calls[2][-1].content == "there is no tool named delete_repo"


def test_stops_at_the_round_limit(monkeypatch, caplog) -> None:
    monkeypatch.setattr(tool_loop, "MAX_ROUNDS", 2)
    model, conversation, reply = run(*[lookup_request("a")] * 5)

    assert len(model.calls) == 2
    assert reply is None
    assert conversation[-1].content == "found a"
    assert "limit reached" in caplog.text


def test_stops_at_the_lookup_limit_and_still_answers_every_request(monkeypatch) -> None:
    monkeypatch.setattr(tool_loop, "MAX_LOOKUPS", 2)
    model, conversation, reply = run(lookup_request("a", "b", "c"), lookup_request("d"))

    assert len(model.calls) == 1
    assert reply is None
    assert [m.content for m in conversation[2:]] == [
        "found a", "found b", "lookup limit reached",
    ]


def test_refused_lookups_are_not_counted(monkeypatch, caplog) -> None:
    caplog.set_level(logging.INFO)
    monkeypatch.setattr(tool_loop, "MAX_LOOKUPS", 2)
    run(lookup_request("a", "b", "c"))

    assert agent_totals["toy agent"].lookups == 2
    assert "1 round(s), 2 lookup(s)" in caplog.text


def test_stops_at_the_time_limit(monkeypatch) -> None:
    # Every look at the clock finds it 2,000 seconds later.
    clock = itertools.count(0, 2000)
    monkeypatch.setattr(tool_loop.time, "monotonic", lambda: next(clock))
    model, _, reply = run(lookup_request("a"), lookup_request("b"))

    assert len(model.calls) == 1
    assert reply is None


def test_lookups_are_logged_on_one_line(caplog) -> None:
    caplog.set_level(logging.INFO)
    run(lookup_request("a\n::error::forged"), AIMessage("done"))

    [line] = [r.getMessage() for r in caplog.records if "forged" in r.getMessage()]
    assert line.startswith("[tool] ")
    assert "\n" not in line


def test_the_summary_line_counts_rounds_and_lookups(caplog) -> None:
    caplog.set_level(logging.INFO)
    run(lookup_request("a", "b"), lookup_request("c"), AIMessage("done"))

    assert "2 round(s), 3 lookup(s)" in caplog.text


def test_totals_add_up_over_the_run_even_when_the_provider_fails() -> None:
    run(lookup_request("a", "b"), AIMessage("done"))
    with pytest.raises(ModelRateLimitError):
        run(lookup_request("c"), ModelRateLimitError("slow down"))

    assert agent_totals["toy agent"] == AgentTotals(lookup_rounds=2, lookups=3)
