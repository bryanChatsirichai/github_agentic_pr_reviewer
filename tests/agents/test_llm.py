"""Tests for agents.llm: the three env settings → a chat model.

The clients are real but never called, so nothing here touches the network.
"""

import logging

import pytest
from langchain_anthropic import ChatAnthropic
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import AIMessage
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_openai import ChatOpenAI

from agents.llm import agent_totals, get_llm, llm_call_count, log_usage, resolve_model

SETTINGS = {
    "LLM_API_KEY": "test-key",
    "LLM_MODEL": "some-model",
    "LLM_PROVIDER_OR_URL": "openai",
}


@pytest.fixture(autouse=True)
def settings(monkeypatch):
    """Start every test from a complete, valid set of settings."""
    # The OpenAI client also reads its address from these.
    for name in ("OPENAI_BASE_URL", "OPENAI_API_BASE"):
        monkeypatch.delenv(name, raising=False)
    for name, value in SETTINGS.items():
        monkeypatch.setenv(name, value)


@pytest.mark.parametrize(
    "provider, client_class",
    [
        ("openai", ChatOpenAI),
        ("anthropic", ChatAnthropic),
        ("google_genai", ChatGoogleGenerativeAI),
    ],
)
def test_a_provider_name_builds_that_providers_client(monkeypatch, provider, client_class) -> None:
    monkeypatch.setenv("LLM_PROVIDER_OR_URL", provider)

    llm = get_llm()

    assert isinstance(llm, client_class)
    assert llm.model == "some-model"


def test_a_web_address_gets_the_openai_client_at_that_address(monkeypatch) -> None:
    monkeypatch.setenv("LLM_PROVIDER_OR_URL", "https://llm.example/v1")
    # Gateways use names like this; the ":" must not be read as "provider:model".
    monkeypatch.setenv("LLM_MODEL", "vendor/model:free")

    llm = get_llm()

    assert isinstance(llm, ChatOpenAI)
    assert str(llm.root_client.base_url) == "https://llm.example/v1/"
    assert llm.root_client.api_key == "test-key"
    assert llm.model_name == "vendor/model:free"


def test_spaces_around_a_setting_are_ignored(monkeypatch) -> None:
    for name, value in SETTINGS.items():
        monkeypatch.setenv(name, f" {value}\n")

    assert resolve_model() == ("openai", "some-model")
    assert get_llm().root_client.api_key == "test-key"


@pytest.mark.parametrize("missing", SETTINGS)
@pytest.mark.parametrize("value", [None, "", " "])  # Actions passes an unset one as ""
def test_a_missing_setting_stops_the_run_and_is_named(monkeypatch, missing, value) -> None:
    if value is None:
        monkeypatch.delenv(missing)
    else:
        monkeypatch.setenv(missing, value)

    with pytest.raises(RuntimeError) as error:
        resolve_model()

    not_set = str(error.value).split(" not set")[0]
    assert [name for name in SETTINGS if name in not_set] == [missing]


def test_all_missing_settings_are_named_at_once(monkeypatch) -> None:
    for name in SETTINGS:
        monkeypatch.delenv(name)

    with pytest.raises(RuntimeError) as error:
        resolve_model()

    assert all(name in str(error.value) for name in SETTINGS)


@pytest.mark.parametrize("address", ["http://llm.example/v1", "HTTP://llm.example/v1", "ftp://x"])
def test_an_unencrypted_address_is_rejected(monkeypatch, address) -> None:
    # It would send the API key and the code in plain text.
    monkeypatch.setenv("LLM_PROVIDER_OR_URL", address)

    with pytest.raises(RuntimeError, match="https://"):
        resolve_model()


@pytest.mark.parametrize(
    "provider",
    [
        "opnai",  # typo: LangChain raises ValueError
        "xai",  # known, but its package is not installed: ImportError
        "azure_openai",  # needs more than the three settings: ValidationError
    ],
)
def test_an_unusable_provider_is_a_config_error_without_the_key(monkeypatch, provider) -> None:
    # main() turns RuntimeError into a clean exit 1, anything else crashes.
    # LangChain's own azure_openai message ends with the last characters of the key.
    monkeypatch.setenv("LLM_PROVIDER_OR_URL", provider)
    monkeypatch.setenv("LLM_API_KEY", "secret-ENDING")

    with pytest.raises(RuntimeError, match=provider) as error:
        get_llm()

    assert "ING" not in str(error.value)
    assert error.value.__suppress_context__  # nor in a DEBUG traceback


def test_counts_each_call_of_built_models_by_agent() -> None:
    def model_of(agent):
        return FakeListChatModel(responses=["a"], callbacks=get_llm(agent).callbacks)

    before = llm_call_count()
    model_of("agent-a").invoke("first")
    model_of("agent-a").invoke("second")
    model_of("agent-b").invoke("first")

    assert (agent_totals["agent-a"].llm_calls, agent_totals["agent-b"].llm_calls) == (2, 1)
    assert llm_call_count() - before == 3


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
