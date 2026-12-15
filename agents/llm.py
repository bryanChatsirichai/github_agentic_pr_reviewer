"""LLM factory — the one place that turns env config into a chat model."""

import logging
import os

from langchain.chat_models import init_chat_model
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage

logger = logging.getLogger("pr-reviewer.llm")

#: Per-provider env wiring. MODEL_PROVIDER picks the entry; prefix is the
#: langchain provider id for init_chat_model's "provider:model" string.
#: Defaults per docs/llm-providers.md.
PROVIDERS: dict[str, dict[str, str]] = {
    "google": {
        "prefix": "google_genai",
        "key_env": "GOOGLE_API_KEY",
        "model_env": "GOOGLE_MODEL",
        "default_model": "gemini-3.5-flash-lite",  # free tier, PoC dev speed
    },
    "openai": {
        "prefix": "openai",
        "key_env": "OPENAI_API_KEY",
        "model_env": "OPENAI_MODEL",
        "default_model": "gpt-5.6-luna",  # cheapest paid, docs/llm-providers.md
    },
    "claude": {
        "prefix": "anthropic",
        "key_env": "ANTHROPIC_API_KEY",
        "model_env": "CLAUDE_MODEL",
        "default_model": "claude-haiku-4-5",  # safest tool-calling
    },
}

__all__ = ["PROVIDERS", "get_llm", "llm_call_count", "log_usage", "resolve_model"]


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
    """Validate ``MODEL_PROVIDER`` and return ``(provider, model)``.

    ``MODEL_PROVIDER`` (required, case-insensitive) picks the provider:
    ``google`` | ``openai`` | ``claude``. ``<PROVIDER>_MODEL`` overrides
    the provider's default. Raises RuntimeError on missing/unknown
    provider so config errors surface at startup, not mid-review.
    """
    provider = os.environ.get("MODEL_PROVIDER", "").strip()
    if not provider:
        raise RuntimeError(
            "MODEL_PROVIDER is not set — set it in .env (local) or as the "
            "repo variable / model_provider input (CI). Valid values: "
            + ", ".join(sorted(PROVIDERS))
        )
    provider = provider.lower()
    if provider not in PROVIDERS:
        raise RuntimeError(
            f"MODEL_PROVIDER={provider!r} is not a known provider — "
            f"expected one of: {', '.join(sorted(PROVIDERS))}"
        )
    spec = PROVIDERS[provider]
    model = os.environ.get(spec["model_env"]) or spec["default_model"]
    return provider, model


def get_llm() -> BaseChatModel:
    """Build the reviewer's chat model from env config.

    See ``resolve_model`` for provider/model selection. The matching
    ``<PROVIDER>_API_KEY`` env var is required; raises RuntimeError when
    missing.
    """
    provider, model = resolve_model()
    spec = PROVIDERS[provider]
    api_key = os.environ.get(spec["key_env"])
    if not api_key:
        raise RuntimeError(
            f"{spec['key_env']} is not set — add it to .env or the CI "
            f"secret (selected via MODEL_PROVIDER={provider})"
        )
    return init_chat_model(
        f"{spec['prefix']}:{model}", api_key=api_key, callbacks=[_counter]
    )
