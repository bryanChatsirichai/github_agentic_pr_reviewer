"""Reviewer factory — binds a prompt file to a chat model.

``build_reviewer(name)`` turns a prompt file in
``agents/reviewer_agents/prompts/`` into a runnable reviewer. No tools
and no conversation history yet — the prompt stays a single turn.
"""

import logging
import re
from dataclasses import dataclass
from pathlib import Path

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage

from agents.llm import get_llm
from agents.reviewer_agents.parser import FindingParseError, parse_review
from models.finding import Finding
from models.pr_context import PRContext
from models.review_result import ReviewResult
from models.stored_finding import KNOWN_ISSUE_STATUSES

logger = logging.getLogger("pr-reviewer.reviewer")

PROMPTS_DIR = Path(__file__).parent / "prompts"


@dataclass(frozen=True)
class Reviewer:
    """A reviewer agent: one system prompt bound to one chat model.

    ``name`` is the prompt file's stem (e.g. ``"logic-reviewer"``); with
    multiple reviewers it becomes each finding's ``source_reviewer`` tag.
    """

    name: str
    system_prompt: str
    llm: BaseChatModel

    def review(self, context: PRContext) -> ReviewResult:
        """Review a PR and return the verdict: overall rating + findings.

        The schema is enforced by the provider via ``with_structured_output``
        (json_schema for OpenAI/Google, a forced tool call for Anthropic).
        When that yields nothing usable, the raw reply goes through
        ``parse_review``'s text repair. If both fail, retries once with the
        error fed back; a second failure raises ``FindingParseError`` — a
        fatal review error, reported to the user as a failed run.
        """
        user_message = render_pr_context(context)
        # DEBUG preview of what we actually send: length + head. The tail is
        # just more diff, so truncating keeps the log useful without dumping
        # the full multi-file diff into it.
        logger.debug(
            "Sending reviewer prompt (%d chars):\n%s…",
            len(user_message),
            user_message[:1500],
        )
        messages = [SystemMessage(self.system_prompt), HumanMessage(user_message)]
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
                    f"with an overall_rating and a findings array: {error}. "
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
        # Token counts are the receipt that the context actually reached the
        # model: input_tokens should scale with the diff size (roughly
        # chars/4). A few hundred input tokens means the context was dropped
        # somewhere upstream.
        usage = getattr(reply, "usage_metadata", None) or {}
        if usage:
            logger.info(
                "LLM usage: input=%s output=%s tokens",
                usage.get("input_tokens"),
                usage.get("output_tokens"),
            )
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


def build_reviewer(name: str) -> Reviewer:
    """Build a reviewer from ``agents/reviewer_agents/prompts/<name>.md`` + ``get_llm()``.

    Raises FileNotFoundError if no prompt file exists for ``name``.
    """
    prompt_path = PROMPTS_DIR / f"{name}.md"
    return Reviewer(
        name=name,
        system_prompt=prompt_path.read_text().strip(),
        llm=get_llm(),
    )


def render_pr_context(context: PRContext) -> str:
    """Render a PRContext into the reviewer's user message.

    Plain text on purpose: the only JSON in the exchange is the findings
    object the model must reply with, so parsing never has to distinguish
    output JSON from prompt text.
    """
    lines = [
        f"# PR #{context.pr_number}: {context.title}",
        f"Author: {context.author}",
        # Base → head with short SHAs: the agent needs branch/commit context
        # to reference them in its verdict.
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

    The reviewer must report new-file line numbers. Left to count them from
    the ``@@`` headers, the LLM drifts a line or more per hunk (known
    issue 1), so the number is written out for it to copy::

        @@ -1,3 +1,3 @@
            1  context
              -removed
            2 +added

    Only lines inside a hunk are numbered, so file headers such as
    ``+++ b/x.py`` are left alone even though they start with ``+``.
    Removed lines and ``\\ No newline at end of file`` get no number: they
    are not in the new file. Applied only when rendering the prompt;
    ``PRContext.diff`` stays raw, since the re-check parses it.
    """
    numbered: list[str] = []
    new_line = 0
    in_hunk = False
    # Not splitlines(): it also breaks at U+2028, form feed and other
    # characters that are legal inside a source line, which would shift every
    # later number. Diff lines, like GitHub's line numbers, end at "\n" only.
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
