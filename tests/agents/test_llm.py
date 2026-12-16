"""Tests for agents.llm env-driven provider resolution.

init_chat_model is stubbed, so these cover only env → (model string, key)
resolution — no network, no real provider clients.
"""

import logging
from unittest import mock

import pytest
from langchain.chat_models import init_chat_model
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import AIMessage

from agents.llm import PROVIDERS, get_llm, llm_call_count, log_usage


@pytest.fixture
def init_spy(monkeypatch):
    """Clear every LLM env var and stub init_chat_model."""
    for var in [
        "MODEL_PROVIDER",
        "GOOGLE_MODEL",
        "OPENAI_MODEL",
        "CLAUDE_MODEL",
        "GOOGLE_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
    ]:
        monkeypatch.delenv(var, raising=False)
    with mock.patch("agents.llm.init_chat_model") as spy:
        yield spy


@pytest.mark.parametrize(
    "provider, env, expected_model",
    [
        # Default model when no *_MODEL override is set.
        ("google", {"GOOGLE_API_KEY": "k"}, "google_genai:gemini-3.5-flash-lite"),
        # Provider name is case-insensitive.
        ("Google", {"GOOGLE_API_KEY": "k"}, "google_genai:gemini-3.5-flash-lite"),
        # *_MODEL overrides the default, for each provider.
        ("google", {"GOOGLE_API_KEY": "k", "GOOGLE_MODEL": "gemini-x"}, "google_genai:gemini-x"),
        ("openai", {"OPENAI_API_KEY": "k", "OPENAI_MODEL": "gpt-x"}, "openai:gpt-x"),
        ("claude", {"ANTHROPIC_API_KEY": "k", "CLAUDE_MODEL": "claude-x"}, "anthropic:claude-x"),
    ],
)
def test_resolves_model_and_key(init_spy, monkeypatch, provider, env, expected_model):
    monkeypatch.setenv("MODEL_PROVIDER", provider)
    for key, value in env.items():
        monkeypatch.setenv(key, value)

    get_llm()

    init_spy.assert_called_once_with(expected_model, api_key="k", callbacks=mock.ANY)


@pytest.mark.parametrize(
    "provider, error",
    [
        (None, "MODEL_PROVIDER is not set"),
        ("deepseek", "not a known provider"),
        ("openai", "OPENAI_API_KEY is not set"),  # provider set, key missing
    ],
)
def test_config_errors_raise(init_spy, monkeypatch, provider, error):
    if provider:
        monkeypatch.setenv("MODEL_PROVIDER", provider)
    with pytest.raises(RuntimeError, match=error):
        get_llm()


def test_counts_each_call_of_built_models(init_spy, monkeypatch):
    """Every model from get_llm shares the counter llm_call_count reads."""
    monkeypatch.setenv("MODEL_PROVIDER", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    get_llm()
    callbacks = init_spy.call_args.kwargs["callbacks"]
    model = FakeListChatModel(responses=["a", "b"], callbacks=callbacks)
    before = llm_call_count()

    model.invoke("first")
    model.invoke("second")

    assert llm_call_count() - before == 2


def test_log_usage_reports_cached_tokens_and_returns_the_input(caplog) -> None:
    caplog.set_level(logging.INFO)
    usage = {
        "input_tokens": 900, "output_tokens": 40, "total_tokens": 940,
        "input_token_details": {"cache_read": 700},
    }

    assert log_usage(AIMessage("", usage_metadata=usage)) == 900
    assert "input=900 (cached=700) output=40" in caplog.text


def test_log_usage_accepts_a_reply_without_counts() -> None:
    assert log_usage(AIMessage("")) == 0


@pytest.mark.parametrize("provider", PROVIDERS)
def test_default_models_are_known_to_their_langchain_package(provider) -> None:
    # A misspelled name still builds a client and only fails on the first
    # real call, but it has no entry in the package's model list.
    spec = PROVIDERS[provider]
    model = init_chat_model(f"{spec['prefix']}:{spec['default_model']}", api_key="test-key")
    assert model.profile
