"""LLM factory — the one place that turns env config into a chat model."""

import logging
import os
from collections import defaultdict
from dataclasses import dataclass

from langchain.chat_models import init_chat_model
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage

logger = logging.getLogger("pr-reviewer.llm")

#: All required, with no defaults: without them the reviewer does not run.
#: Same names in .env and in the GitHub workflows. See docs/llm-providers.md.
_SETTINGS = ("LLM_API_KEY", "LLM_MODEL", "LLM_PROVIDER_OR_URL")

__all__ = [
    "AgentTotals",
    "agent_totals",
    "get_llm",
    "llm_call_count",
    "log_usage",
    "resolve_model",
]


@dataclass
class AgentTotals:
    """What one agent used so far, for the run summary."""

    llm_calls: int = 0
    #: Replies that asked for lookups; one reply can ask for several.
    lookup_rounds: int = 0
    lookups: int = 0


#: By agent name, for this process (one review run), in order of first use.
agent_totals: defaultdict[str, AgentTotals] = defaultdict(AgentTotals)


class _CallCounter(BaseCallbackHandler):
    """Counts one agent's chat model requests, retries and failed requests included.

    ``on_chat_model_start`` fires before the request is sent, once per
    ``invoke`` — also through ``with_structured_output``, which calls the
    same model underneath.
    """

    def __init__(self, agent: str) -> None:
        self.agent = agent

    def on_chat_model_start(self, serialized, messages, **kwargs) -> None:
        agent_totals[self.agent].llm_calls += 1


def llm_call_count() -> int:
    """Number of LLM requests made so far by models from ``get_llm``."""
    return sum(totals.llm_calls for totals in agent_totals.values())


def log_usage(reply: AIMessage) -> int:
    """Log a reply's token counts; return its input tokens (0 if not reported).

    The receipt that the context reached the model: input should scale with
    the diff (roughly chars/4), so a few hundred means it was dropped
    somewhere upstream. ``cached`` is the part billed at a discount.
    """
    usage = getattr(reply, "usage_metadata", None)
    if not usage:
        return 0
    logger.info(
        "LLM usage: input=%s (cached=%s) output=%s tokens",
        usage["input_tokens"],
        usage.get("input_token_details", {}).get("cache_read", 0),
        usage["output_tokens"],
    )
    return usage["input_tokens"]


def resolve_model() -> tuple[str, str]:
    """Check the LLM settings and return ``(provider_or_url, model)``.

    Raises RuntimeError when one is missing or the address is not https, so
    the run stops at startup. Whether the provider itself can be used is only
    known once ``get_llm`` builds the client.
    """
    settings = _read_settings()
    missing = [name for name, value in settings.items() if not value]
    if missing:
        raise RuntimeError(
            f"{', '.join(missing)} not set — add to .env (local) or to the "
            f"repo's Actions settings (CI): LLM_API_KEY as a secret, the "
            f"others as variables. See docs/llm-providers.md"
        )
    provider_or_url = settings["LLM_PROVIDER_OR_URL"]
    if "://" in provider_or_url and not _is_https(provider_or_url):
        raise RuntimeError(
            f"LLM_PROVIDER_OR_URL={provider_or_url!r} would send the API key "
            f"unencrypted — use an https:// address"
        )
    return provider_or_url, settings["LLM_MODEL"]


def get_llm(agent: str = "other") -> BaseChatModel:
    """Build the chat model from the LLM settings. Its calls count for ``agent``.

    A provider name goes to LangChain, which needs that provider's package
    installed. An address gets the OpenAI client, pointed at that address.
    Raises RuntimeError when a setting is missing or the provider can't be used.
    """
    provider_or_url, model = resolve_model()
    if _is_https(provider_or_url):
        target = {"model_provider": "openai", "base_url": provider_or_url}
    else:
        target = {"model_provider": provider_or_url}
    try:
        return init_chat_model(
            model, api_key=_read_settings()["LLM_API_KEY"], callbacks=[_CallCounter(agent)], **target
        )
    except (ValueError, ImportError):
        # `from None`: LangChain's message can contain the end of the API key.
        raise RuntimeError(
            f"LLM_PROVIDER_OR_URL={provider_or_url!r} can't be used — use openai, "
            f"anthropic or google_genai, or the https:// address of an "
            f"OpenAI-compatible API"
        ) from None


def _read_settings() -> dict[str, str]:
    """The LLM settings from the environment; a missing one is ``""``."""
    return {name: os.environ.get(name, "").strip() for name in _SETTINGS}


def _is_https(provider_or_url: str) -> bool:
    return provider_or_url.lower().startswith("https://")
