"""Read-only lookup tools over the repo from ``clients/download_reviewed_repo.py``.

The tools read what git stored for the commit and never open a path on disk.
A symlink therefore returns its own text, and ``../`` or ``.git/config`` do
not exist, so a PR cannot use a file to reach the runner's secrets.

The inner functions' docstrings are sent to the model as tool descriptions.
A bad request raises ``ToolException``, which reaches the model as an error
message instead of failing the review.
"""

import subprocess
from fnmatch import fnmatchcase
from pathlib import Path

from langchain_core.tools import BaseTool, ToolException, tool

__all__ = ["build_repo_tools"]

MAX_READ_LINES = 200
MAX_RESULTS = 50
MAX_LINE_CHARS = 300
MAX_RESULT_CHARS = 10_000
GIT_TIMEOUT_SECONDS = 30


def build_repo_tools(repo_folder: Path, commit_sha: str) -> list[BaseTool]:
    """Build the tools for ``commit_sha`` in the git repository at ``repo_folder``.

    Both are fixed here: the model chooses what to look up, never where.
    """

    def git(*args: str, ok_codes: tuple[int, ...] = (0,)) -> str:
        try:
            done = subprocess.run(
                # quotePath off: paths like café.md come back as they are.
                ["git", "-C", str(repo_folder), "-c", "core.quotePath=false", *args],
                capture_output=True,
                timeout=GIT_TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired as exc:
            raise ToolException("timed out, narrow it down") from exc
        # The model's arguments cannot form a command: too long, or a NUL character.
        except (OSError, ValueError) as exc:
            raise ToolException(f"invalid argument: {exc}") from exc
        if done.returncode not in ok_codes:
            raise ToolException(done.stderr.decode("utf-8", "replace").strip())
        return done.stdout.decode("utf-8", "replace")

    @tool
    def read_file(path: str, start_line: int = 1, line_count: int = MAX_READ_LINES) -> str:
        """Read numbered lines of one file in the PR's repository, at most 200 per call."""
        text = git("cat-file", "blob", f"{commit_sha}:{path.removeprefix('./')}")
        if "\0" in text:
            raise ToolException(f"{path} is a binary file")
        # Not splitlines(): it also breaks at form feeds and U+2028, which
        # would shift the numbers away from the diff's.
        lines = text.removesuffix("\n").split("\n") if text else []
        start = max(start_line, 1)
        wanted = [
            f"{number:>5} {line}"
            for number, line in enumerate(lines[start - 1 : start - 1 + max(line_count, 1)], start)
        ]
        shown = _fit(wanted, MAX_READ_LINES)
        if len(shown) < len(wanted):
            shown.append(f"… cut here, continue with start_line={start + len(shown)}")
        return "\n".join([f"{path} ({len(lines)} lines)", *shown])

    @tool
    def search_code(text: str, path_pattern: str = "*") -> str:
        """Find lines containing this exact, case-sensitive text in the PR's repository.

        Returns path:line:code in path order, at most 50 matches. For a common
        name, limit the files with path_pattern, such as *.py or src/billing/*.
        """
        # Git would treat two lines as two separate searches.
        if not text.strip() or "\n" in text:
            raise ToolException("text must be one non-empty line")
        matches = git(
            # One match per file more than fits, so _join can tell some are missing.
            "grep", "-n", "-I", "-F", "-m", str(MAX_RESULTS + 1), "-e", text,
            # :(top) keeps git from reading the pattern as one of its own
            # ":(…)" directives.
            commit_sha, "--", f":(top){_plain_pattern(path_pattern)}",
            ok_codes=(0, 1),  # 1 = no match
        )
        return _join([m.removeprefix(f"{commit_sha}:") for m in matches.split("\n") if m])

    @tool
    def list_files(pattern: str) -> str:
        """List file paths in the PR's repository matching a pattern, such as *billing* or src/*.py."""
        pattern = _plain_pattern(pattern)
        folder = pattern.rstrip("/") + "/"
        paths = git("ls-tree", "-r", "-z", "--name-only", commit_sha).split("\0")
        # Exact paths and folders count too, as they do for git in search_code.
        return _join(
            [p for p in paths if p == pattern or p.startswith(folder) or fnmatchcase(p, pattern)]
        )

    tools: list[BaseTool] = [read_file, search_code, list_files]
    for repo_tool in tools:
        repo_tool.handle_tool_error = True
        # str: tell the model which argument was wrong, not just that one was.
        repo_tool.handle_validation_error = str
    return tools


def _plain_pattern(pattern: str) -> str:
    """Reduce common pattern styles to the plain ``*`` both tools match with.

    ``*`` already crosses folders here, so ``src/**/*.py`` as written would
    skip ``src/a.py``. A missed file reads as "nobody uses this", so a style
    that is not supported is refused instead of finding nothing.
    """
    if "{" in pattern:
        raise ToolException("{a,b} is not supported, use one pattern per lookup")
    pattern = pattern.removeprefix("./").removeprefix("/").replace("**/", "*")
    return "*" if pattern in ("", ".") else pattern


def _fit(lines: list[str], max_lines: int) -> list[str]:
    """The first of ``lines`` that fit the result limits, long ones cut with "…"."""
    fitting: list[str] = []
    size = 0
    for line in lines[:max_lines]:
        if len(line) > MAX_LINE_CHARS:
            line = line[:MAX_LINE_CHARS] + "…"
        size += len(line) + 1
        if size > MAX_RESULT_CHARS:
            break
        fitting.append(line)
    return fitting


def _join(results: list[str]) -> str:
    """One result per line, saying when some were left out."""
    shown = _fit(results, MAX_RESULTS)
    hidden = len(results) - len(shown)
    if hidden:
        shown.append(f"… at least {hidden} more not shown, narrow it down")
    return "\n".join(shown) or "nothing found"
