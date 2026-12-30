"""The reviewer agent: a prompt file bound to a chat model, optionally with
tools to look up code outside the diff.
"""

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage
from langchain_core.tools import BaseTool

from agents.llm import get_llm, log_usage
from agents.reviewer_agents.parser import (
    FindingParseError,
    parse_complete_review,
    parse_review,
)
from agents.tool_loop import look_up_code
from models.pr_context import PRContext
from models.review_result import ReviewResult
from models.stored_finding import KNOWN_ISSUE_STATUSES

logger = logging.getLogger("pr-reviewer.reviewer")
flow = logging.getLogger("pr-reviewer.flow")

PROMPTS_DIR = Path(__file__).parent / "prompts"


@dataclass(frozen=True)
class Reviewer:
    """A reviewer agent: one system prompt bound to one chat model.

    ``name`` is the prompt file's stem (e.g. ``"logic-reviewer"``), shown in
    log lines. Without ``tools`` it reviews from the diff alone.
    """

    name: str
    system_prompt: str
    llm: BaseChatModel
    tools: Sequence[BaseTool] = ()

    def review(self, context: PRContext) -> ReviewResult:
        """Review a PR and return the findings.

        With tools, the model may look up other code first. If that ends in
        a provider error (rate limit, conversation too long, no tool support)
        or an unusable answer, it starts again from the diff alone, so
        lookups never cost a review that would work without them.
        """
        user_message = render_pr_context(context)
        logger.debug(
            "Sending reviewer prompt (%d chars):\n%s…",
            len(user_message),
            user_message[:1500],
        )
        messages = [SystemMessage(self.system_prompt), HumanMessage(user_message)]
        if self.tools:
            try:
                return self._review_with_lookups(messages)
            # Not only ModelError: providers also raise errors LangChain does not
            # map to it, such as "request too large" after many lookups.
            except Exception as exc:
                flow.warning(
                    "[tool] no review with lookups, reviewing from the diff only — %s: %s",
                    type(exc).__name__,
                    exc,
                )
        return self._ask_for_review(messages)

    def _review_with_lookups(self, messages: list[BaseMessage]) -> ReviewResult:
        """Look up code, then return the review.

        Two stages, because a structured call leaves the model no way to ask for a
        lookup. The second is skipped when the model already replied with a
        complete review.
        """
        conversation, reply = look_up_code(self.llm, messages, self.tools, self.name)
        result = parse_complete_review(reply.content) if reply else None
        return result or self._ask_for_review(conversation)

    def _ask_for_review(self, messages: list[BaseMessage]) -> ReviewResult:
        """Ask for the review as a ``ReviewResult``, a schema the provider enforces.

        An unusable reply first goes through ``parse_review``'s text repair, then is
        retried once with the error fed back. A second failure raises
        ``FindingParseError``, which fails the run.
        """
        result, error = self._invoke(messages)
        if result is not None:
            return result
        logger.warning(
            "Reviewer %s produced unparseable output (%s) — retrying once",
            self.name,
            error,
        )
        # The bad reply is described, not replayed as an assistant turn: an
        # Anthropic tool_use reply must be followed by a tool_result, so
        # replaying it would turn a parse failure into an API error.
        result, error = self._invoke(
            messages
            + [
                HumanMessage(
                    f"Your previous reply could not be parsed as a JSON object "
                    f"with a findings array: {error}. "
                    f"Respond again with ONLY the JSON object, no prose and "
                    f"no code fences."
                )
            ]
        )
        if result is None:
            raise FindingParseError(error)
        return result

    def _invoke(self, messages: list[BaseMessage]) -> tuple[ReviewResult | None, str]:
        """One structured LLM call. Returns ``(result, "")`` or ``(None, error)``."""
        output = self.llm.with_structured_output(ReviewResult, include_raw=True).invoke(
            messages
        )
        reply = output["raw"]
        log_usage(reply)
        if output["parsed"] is not None:
            return output["parsed"], ""
        # No schema-valid output (e.g. the model answered in text instead of
        # the tool call, or fenced its JSON): fall back to text repair.
        try:
            return parse_review(reply.content), ""
        except FindingParseError as exc:
            # The structured parser's error is the more specific one when the
            # model did attempt the schema (e.g. a field failed validation).
            return None, str(output["parsing_error"] or exc)


def build_reviewer(name: str, tools: Sequence[BaseTool] = ()) -> Reviewer:
    """Build a reviewer from ``prompts/<name>.md`` + ``get_llm()``.

    Raises FileNotFoundError if no prompt file exists for ``name``.
    """
    prompt_path = PROMPTS_DIR / f"{name}.md"
    return Reviewer(
        name=name,
        system_prompt=prompt_path.read_text().strip(),
        llm=get_llm(name),
        tools=tools,
    )


def render_pr_context(context: PRContext) -> str:
    """Render a PRContext into the reviewer's user message.

    Plain text on purpose: the only JSON in the exchange is the reply.
    """
    lines = [
        f"# PR #{context.pr_number}: {context.title}",
        f"Author: {context.author}",
        f"Base: {context.base_branch} @ {context.base_sha[:10]}",
        f"Head: {context.head_branch} @ {context.head_sha[:10]}",
        f"Changed files ({len(context.summary.file_list)}): "
        + ", ".join(context.summary.file_list),
    ]
    if context.body.strip():
        lines += ["", "## PR description", context.body.strip()]
    listed = [
        f for f in context.previous_findings if f.status in KNOWN_ISSUE_STATUSES
    ]
    if listed:
        lines += ["", "## Previous findings"]
        # One line each, whitespace collapsed: the fields come from an
        # editable PR comment, so a newline must not start a fake section.
        lines += [
            _one_line(f"- {f.id} [{f.status}] {f.file}:{f.line} — {f.title}")
            for f in listed
        ]
    lines += ["", "## Diff", "```diff", number_diff_lines(context.diff), "```"]
    return "\n".join(lines)


#: A unified-diff hunk header's new-side start: "@@ -10,2 +12,3 @@" → 12.
_HUNK_NEW_START = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def number_diff_lines(diff: str) -> str:
    """Prefix each hunk line of ``diff`` with its line number in the new file.

    Left to count from the ``@@`` headers, the LLM drifts a line or more per
    hunk (known issue 1), so the number is written out for it to copy::

        @@ -1,3 +1,3 @@
            1  context
              -removed
            2 +added

    Removed lines, file headers and ``\\ No newline at end of file`` get no
    number: they are not lines of the new file. Only for the prompt:
    ``PRContext.diff`` stays raw, since the re-check parses it.
    """
    numbered: list[str] = []
    new_line = 0
    in_hunk = False
    # Not splitlines(): it also breaks at U+2028 and form feed, which are legal
    # inside a source line, and would shift every later number.
    for line in diff.removesuffix("\n").split("\n"):
        header = _HUNK_NEW_START.match(line)
        if header:
            new_line = int(header.group(1))
            in_hunk = True
            numbered.append(line)
            continue
        if line.startswith("diff --git "):
            in_hunk = False
        if not in_hunk or line.startswith("\\"):
            numbered.append(line)
        elif line.startswith("-"):
            # Blank gutter keeps removed lines aligned with numbered ones.
            numbered.append(f"{'':>5} {line}")
        else:
            numbered.append(f"{new_line:>5} {line}")
            new_line += 1
    return "\n".join(numbered)


def _one_line(text: str) -> str:
    """Collapse all whitespace, newlines included, to single spaces."""
    return " ".join(text.split())
