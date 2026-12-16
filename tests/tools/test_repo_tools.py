"""Unit tests for tools.repo_tools, run against a small real git repo."""

import pytest

from tests.helpers import make_git_repo
from tools.repo_tools import build_repo_tools

FILES = {
    "src/users.py": "def get_user(id):\n    return db.find(id) or None\n",
    "src/billing.py": "\n\nsend(get_user(1).email)\n",
    "docs/café.md": "call get_user( to load one\n",
    # \f and U+2028 are legal inside a line and must not shift line numbers.
    "odd_breaks.py": "a = '\f'\nb = '\u2028'\nc = 3\n",
    "long.txt": "".join(f"needle {n}\n" for n in range(1, 301)),
    "wide.txt": ("x" * 1000 + "\n") * 100,
    "binary.bin": "\0\1",
    "web/app.ts": "load()\n",
    "web/pages/[id]/view.ts": "load()\n",
    "busy.txt": "hit\n" * 60,
    "empty.txt": "",
    "blank_line.txt": "\n",
    **{f"many/file_{n:02}.txt": "common\n" for n in range(60)},
}


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    """Call a tool the way the model does; returns ``(status, text)``."""
    folder = tmp_path_factory.mktemp("repo")
    sha = make_git_repo(folder, FILES, symlinks={"notes.txt": "/proc/self/environ"})
    tools = {t.name: t for t in build_repo_tools(folder, sha)}

    def call(name: str, **args) -> tuple[str, str]:
        message = tools[name].invoke({"name": name, "args": args, "id": "c1", "type": "tool_call"})
        return message.status, message.content

    return call


# --- read_file ---------------------------------------------------------------


def test_read_file_numbers_the_lines(run) -> None:
    assert run("read_file", path="src/billing.py") == (
        "success",
        "src/billing.py (3 lines)\n    1 \n    2 \n    3 send(get_user(1).email)",
    )


def test_read_file_tells_an_empty_file_from_a_blank_line(run) -> None:
    assert run("read_file", path="empty.txt") == ("success", "empty.txt (0 lines)")
    assert run("read_file", path="blank_line.txt") == ("success", "blank_line.txt (1 lines)\n    1 ")


def test_read_file_returns_only_the_requested_lines(run) -> None:
    _, text = run("read_file", path="long.txt", start_line=250, line_count=2)
    assert text == "long.txt (300 lines)\n  250 needle 250\n  251 needle 251"


def test_read_file_splits_only_at_newlines(run) -> None:
    _, text = run("read_file", path="odd_breaks.py")
    assert text.endswith("\n    3 c = 3")


def test_read_file_says_where_to_continue_when_cut_by_the_line_limit(run) -> None:
    _, text = run("read_file", path="long.txt", line_count=300)
    assert "  200 needle 200" in text
    assert "needle 201" not in text
    assert text.endswith("… cut here, continue with start_line=201")


def test_read_file_says_where_to_continue_when_cut_by_the_size_limit(run) -> None:
    _, text = run("read_file", path="wide.txt")
    assert len(text) < 10_200
    last_line_shown = int(text.split("\n")[-2].split()[0])
    assert text.endswith(f"… cut here, continue with start_line={last_line_shown + 1}")


def test_read_file_marks_a_cut_line(run) -> None:
    _, text = run("read_file", path="wide.txt", line_count=1)
    assert text.split("\n")[1].endswith("xxx…")


def test_read_file_returns_a_symlinks_own_text(run) -> None:
    # Following it would hand the runner's API keys to the model.
    _, text = run("read_file", path="notes.txt")
    assert text == "notes.txt (1 lines)\n    1 /proc/self/environ"


@pytest.mark.parametrize("path", [".git/config", "../outside.txt", "nope.py", "src", "bad\0path"])
def test_read_file_refuses_anything_that_is_not_a_file_in_the_commit(run, path) -> None:
    status, _ = run("read_file", path=path)
    assert status == "error"


def test_read_file_refuses_binary_files(run) -> None:
    assert run("read_file", path="binary.bin") == ("error", "binary.bin is a binary file")


def test_bad_arguments_are_explained_to_the_model(run) -> None:
    status, text = run("read_file")
    assert status == "error"
    assert "path" in text


# --- search_code -------------------------------------------------------------


def test_search_code_finds_every_use_with_path_and_line(run) -> None:
    _, text = run("search_code", text="get_user(")
    assert text.split("\n") == [
        "docs/café.md:1:call get_user( to load one",
        "src/billing.py:3:send(get_user(1).email)",
        "src/users.py:1:def get_user(id):",
    ]


def test_search_code_can_be_limited_to_some_paths(run) -> None:
    _, text = run("search_code", text="get_user(", path_pattern="*.py")
    assert "docs/" not in text
    assert "src/billing.py:3" in text


def test_search_code_says_when_nothing_matches(run) -> None:
    assert run("search_code", text="no_such_name") == ("success", "nothing found")


def test_search_code_says_how_many_matches_are_hidden(run) -> None:
    _, text = run("search_code", text="common")
    assert len(text.split("\n")) == 51
    assert text.endswith("… at least 10 more not shown, narrow it down")


def test_search_code_treats_option_like_text_as_text(run) -> None:
    assert run("search_code", text="--open-files-in-pager=x") == ("success", "nothing found")


def test_search_code_says_when_one_file_has_too_many_matches(run) -> None:
    _, text = run("search_code", text="hit")
    assert "more not shown" in text


# Git would treat two lines as two separate searches.
@pytest.mark.parametrize("text", ["", " ", "get_user(\nsend("])
def test_search_code_refuses_text_that_is_not_one_line(run, text) -> None:
    assert run("search_code", text=text) == ("error", "text must be one non-empty line")


def test_search_code_survives_text_too_long_for_a_command_line(run) -> None:
    status, _ = run("search_code", text="x" * 3_000_000)
    assert status == "error"


# --- path patterns, shared by search_code and list_files ---------------------


@pytest.mark.parametrize(
    "pattern",
    ["web/*.ts", "web/**/*.ts", "**/*.ts", "web", "web/", "./web/*.ts", "/web/*.ts"],
)
def test_common_pattern_styles_find_files_at_every_depth(run, pattern) -> None:
    # A style that silently misses files reads as "nobody uses this".
    files = ["web/app.ts", "web/pages/[id]/view.ts"]
    assert run("list_files", pattern=pattern)[1].split("\n") == files
    _, found = run("search_code", text="load(", path_pattern=pattern)
    assert [line.split(":")[0] for line in found.split("\n")] == files


@pytest.mark.parametrize("pattern", [".", "./", "/", ""])
def test_the_root_folder_means_the_whole_repo(run, pattern) -> None:
    everything = run("list_files", pattern="*")
    assert run("list_files", pattern=pattern) == everything
    assert "web/app.ts:1:load()" in run("search_code", text="load(", path_pattern=pattern)[1]


def test_a_path_with_brackets_matches_itself(run) -> None:
    path = "web/pages/[id]/view.ts"
    assert run("list_files", pattern=path) == ("success", path)
    assert run("search_code", text="load(", path_pattern=path) == ("success", f"{path}:1:load()")


@pytest.mark.parametrize(
    "name, args",
    [
        ("list_files", {"pattern": "*.{ts,tsx}"}),
        ("search_code", {"text": "load(", "path_pattern": "*.{ts,tsx}"}),
    ],
)
def test_brace_patterns_are_refused_rather_than_finding_nothing(run, name, args) -> None:
    status, text = run(name, **args)
    assert status == "error"
    assert "one pattern per lookup" in text


# --- list_files --------------------------------------------------------------


def test_list_files_matches_across_folders(run) -> None:
    _, text = run("list_files", pattern="*.py")
    assert text.split("\n") == ["odd_breaks.py", "src/billing.py", "src/users.py"]


def test_list_files_says_how_many_are_hidden(run) -> None:
    _, text = run("list_files", pattern="many/*")
    assert text.endswith("… at least 10 more not shown, narrow it down")
