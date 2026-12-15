"""Unit tests for clients.download_reviewed_repo. "GitHub" is a local folder; no network."""

import logging
import subprocess

import pytest

from clients import download_reviewed_repo as download_module
from clients.download_reviewed_repo import download_reviewed_repo
from tests.helpers import make_git_repo
from tools.repo_tools import build_repo_tools

TOKEN = "ghs_test_token"


@pytest.fixture
def head_sha(monkeypatch, tmp_path) -> str:
    """Serve a one-commit repo as owner/my-app; returns its head SHA."""
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/my-app")
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    monkeypatch.setattr(download_module, "GITHUB_URL", tmp_path.as_posix())
    return make_git_repo(tmp_path / "owner" / "my-app.git", {"file_2.py": "get_user(1)\n"})


def test_download_holds_the_commit_and_is_deleted_afterwards(head_sha) -> None:
    with download_reviewed_repo(head_sha) as folder:
        search_code = build_repo_tools(folder, head_sha)[1]
        assert search_code.invoke({"text": "get_user("}) == "file_2.py:1:get_user(1)"
    assert not folder.exists()


def test_download_is_none_when_the_commit_cannot_be_fetched(head_sha, caplog) -> None:
    with download_reviewed_repo("0" * 39 + "1") as folder:
        assert folder is None
    assert "[download] failed" in caplog.text


@pytest.mark.parametrize(
    "error", [FileNotFoundError("git"), subprocess.TimeoutExpired(["git", "fetch"], 120)]
)
def test_download_is_none_when_git_is_missing_or_too_slow(monkeypatch, head_sha, error) -> None:
    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(download_module.subprocess, "run", fail)
    with download_reviewed_repo(head_sha) as folder:
        assert folder is None


def test_token_reaches_git_only_through_the_environment(monkeypatch, head_sha, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    real_run, commands, environments = subprocess.run, [], []

    def record(command, **kwargs):
        commands.append(" ".join(command))
        environments.append(kwargs["env"])
        return real_run(command, **kwargs)

    monkeypatch.setattr(download_module.subprocess, "run", record)
    with download_reviewed_repo(head_sha) as folder:
        config = (folder / "config").read_text()

    header = environments[-1]["GIT_CONFIG_VALUE_1"]
    assert header.startswith("AUTHORIZATION: basic ")
    encoded = header.removeprefix("AUTHORIZATION: basic ")
    for text in (*commands, config, caplog.text):
        assert TOKEN not in text
        assert encoded not in text
