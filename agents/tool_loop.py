"""Let a chat model look things up with tools before it answers."""

import json
import logging
import time
from collections.abc import Sequence

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.tools import BaseTool

from agents.llm import log_usage

flow = logging.getLogger("pr-reviewer.flow")

__all__ = ["look_up_code", "lookup_totals"]

# A safety stop for a model that never stops asking, set high on purpose:
# lower them once the [tool] summary lines show what real PRs need.
MAX_ROUNDS = 20
MAX_LOOKUPS = 100
MAX_SECONDS = 60 * 60

#: Rounds and lookups of every loop in this process (one review run).
_totals = {"rounds": 0, "lookups": 0}


def lookup_totals() -> tuple[int, int]:
    """Rounds and lookups made so far, across all agents."""
    return _totals["rounds"], _totals["lookups"]


def look_up_code(
    llm: BaseChatModel, messages: Sequence[BaseMessage], tools: Sequence[BaseTool]
) -> tuple[list[BaseMessage], AIMessage | None]:
    """Run the model's lookups until it stops asking or reaches a limit.

    A round is one model reply, which may ask for several lookups at once.
    Returns the conversation including every lookup, and the model's first
    reply without one (not part of the conversation), or None at a limit.
    Provider errors propagate.
    """
    tools_by_name = {tool.name: tool for tool in tools}
    llm_with_tools = llm.bind_tools(tools)
    conversation = list(messages)
    rounds = lookups = input_tokens = 0
    started = time.monotonic()
    answer = None
    while (
        rounds < MAX_ROUNDS
        and lookups < MAX_LOOKUPS
        and time.monotonic() - started < MAX_SECONDS
    ):
        reply = llm_with_tools.invoke(conversation)
        input_tokens += log_usage(reply)
        if not reply.tool_calls:
            answer = reply
            break
        rounds += 1
        # Counted as they happen, so a provider error later on keeps them.
        _totals["rounds"] += 1
        _totals["lookups"] += len(reply.tool_calls)
        conversation.append(reply)
        # Providers reject a conversation where a request has no result, so
        # those over the limit are answered too.
        for call in reply.tool_calls:
            lookups += 1
            if lookups > MAX_LOOKUPS:
                result = ToolMessage("lookup limit reached", tool_call_id=call["id"])
            else:
                result = _run_tool(call, tools_by_name)
            conversation.append(result)
    else:  # no break: a limit ended the loop, not the model
        flow.warning("[tool] limit reached, asking for the review now")
    flow.info(
        "[tool] %d round(s), %d lookup(s), %.0f s, %d input tokens",
        rounds,
        lookups,
        time.monotonic() - started,
        input_tokens,
    )
    return conversation, answer


def _run_tool(call: dict, tools_by_name: dict[str, BaseTool]) -> ToolMessage:
    """Run one requested lookup; a mistake comes back as a message to the model."""
    # JSON keeps text from the model on one line, so it cannot start a fake
    # log line or a GitHub "::command::".
    flow.info("[tool] %.300s", json.dumps({call["name"]: call["args"]}))
    tool = tools_by_name.get(call["name"])
    if tool is None:
        return ToolMessage(
            f"there is no tool named {call['name']}", tool_call_id=call["id"], status="error"
        )
    return tool.invoke(call)
