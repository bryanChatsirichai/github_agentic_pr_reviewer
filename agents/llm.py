"""LLM factory — the one place that turns env config into a chat model."""

import logging
import os

from langchain.chat_models import init_chat_model
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage

logger = logging.getLogger("pr-reviewer.llm")

#: All required, with no defaults: without them the reviewer does not run.
#: Same names in .env and in the GitHub workflows. See docs/llm-providers.md.
_SETTINGS = ("LLM_API_KEY", "LLM_MODEL", "LLM_PROVIDER_OR_URL")

__all__ = ["get_llm", "llm_call_count", "log_usage", "resolve_model"]


class _CallCounter(BaseCallbackHandler):
    """Counts chat model requests, retries and failed requests included.

    ``on_chat_model_start`` fires before the request is sent, once per
    ``invoke`` — also through ``with_structured_output``, which calls the
    same model underneath.
    """

    def __init__(self) -> None:
        self.calls = 0

    def on_chat_model_start(self, serialized, messages, **kwargs) -> None:
        self.calls += 1


#: Shared by every model ``get_llm`` builds, so one process (one review
#: run) gets one total across all agents.
_counter = _CallCounter()


def llm_call_count() -> int:
    """Number of LLM requests made so far by models from ``get_llm``."""
    return _counter.calls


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


def get_llm() -> BaseChatModel:
    """Build the chat model from the LLM settings.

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
            model, api_key=_read_settings()["LLM_API_KEY"], callbacks=[_counter], **target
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
