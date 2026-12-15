"""Download the repo under review at one commit, for the lookup tools to search.

The runner holds only the reviewer's own code: when another repo calls the
reusable workflow, that repo is never checked out. Fetching the PR's head
commit here works the same in both workflows and locally, and gives the tools
exactly the commit the diff was made from.
"""

import base64
import logging
import os
import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

flow = logging.getLogger("pr-reviewer.flow")

__all__ = ["download_reviewed_repo"]

GITHUB_URL = "https://github.com"
FETCH_TIMEOUT_SECONDS = 120


@contextmanager
def download_reviewed_repo(commit_sha: str) -> Iterator[Path | None]:
    """Yield a bare git repository holding only ``commit_sha``, then delete it.

    Yields None when the download fails: the review then runs without
    lookups instead of failing.
    """
    with tempfile.TemporaryDirectory(prefix="reviewed-repo-", ignore_cleanup_errors=True) as name:
        folder = Path(name)
        yield folder if _fetch(folder, commit_sha) else None


def _fetch(folder: Path, commit_sha: str) -> bool:
    """Fetch ``commit_sha`` without history into ``folder``; False on any git failure."""
    url = f"{GITHUB_URL}/{os.environ.get('GITHUB_REPOSITORY')}.git"
    login = base64.b64encode(f"x-access-token:{os.environ.get('GITHUB_TOKEN')}".encode()).decode()
    # Settings passed through the environment keep the token out of the
    # command line and out of the folder the model's tools read.
    env = os.environ | {
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_COUNT": "2",
        # No credential helper: a local git login must not replace the token.
        "GIT_CONFIG_KEY_0": "credential.helper",
        "GIT_CONFIG_VALUE_0": "",
        "GIT_CONFIG_KEY_1": f"http.{GITHUB_URL}/.extraheader",
        "GIT_CONFIG_VALUE_1": f"AUTHORIZATION: basic {login}",
    }
    commands = (
        ["init", "--quiet", "--bare"],
        ["fetch", "--quiet", "--no-tags", "--depth=1", url, commit_sha],
    )
    try:
        for command in commands:
            subprocess.run(
                ["git", "-C", str(folder), *command],
                env=env,
                check=True,
                capture_output=True,
                text=True,
                timeout=FETCH_TIMEOUT_SECONDS,
            )
    except (OSError, subprocess.SubprocessError) as exc:
        reason = getattr(exc, "stderr", None) or exc
        flow.warning("[download] failed, reviewing without lookups — %s", reason)
        return False
    flow.info("[download] %s ready for lookups", commit_sha[:10])
    return True
