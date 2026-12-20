"""Tests for graph/draw_graph.py — saving a picture of the review graph."""

import base64
from types import SimpleNamespace

import pytest

import graph.draw_graph as draw_graph_module
from graph.draw_graph import BRANCH_LABELS, NODE_NOTES, draw_review_graph, render_mermaid, save_png
from graph.review_graph import NODES, build_review_graph

#: What a node calls to build the agent it may run.
AGENT_BUILDERS = {
    "build_rechecker",
    "build_explanation_judge",
    "build_reviewer",
    "build_critic",
    "build_doubt_answerer",
}


def nodes_that_call(*functions: str) -> set[str]:
    """The nodes whose own code mentions one of ``functions``."""
    return {name for name, node in NODES if set(functions) & set(node.__code__.co_names)}


def line_of(node: str) -> str:
    """The line of the diagram that draws ``node``'s box."""
    [line] = [x for x in render_mermaid().splitlines() if x.strip().startswith(f"{node}[")]
    return line


def test_the_notes_match_the_graph() -> None:
    # A node or branch added, renamed or removed without its note would leave
    # the picture wrong or undrawable.
    branches = {(e.source, e.target) for e in build_review_graph().get_graph().edges if e.conditional}
    assert set(NODE_NOTES) == {name for name, _ in NODES}
    assert set(BRANCH_LABELS) == branches


def test_the_notes_match_what_the_nodes_call() -> None:
    assert {n for n, note in NODE_NOTES.items() if note.agent} == nodes_that_call(*AGENT_BUILDERS)
    assert {n for n, note in NODE_NOTES.items() if note.repo} == nodes_that_call("build_repo_tools")
    fetching = {n for n, note in NODE_NOTES.items() if "git fetch" in note.repo}
    assert fetching == nodes_that_call("download_reviewed_repo")


def test_the_diagram_shows_agents_branches_and_the_download() -> None:
    diagram = render_mermaid()

    assert "8 run_critic" in line_of("run_critic") and "Critic" in line_of("run_critic")
    assert line_of("run_critic").endswith(":::ai")
    assert line_of("judge_findings").endswith(":::code")
    assert "git fetch" in line_of("run_logic_reviewer")
    assert 'run_critic -.->|"uncertain, tries left"| answer_critic_doubts' in diagram
    assert "judge_findings --> post_summary_comment" in diagram
    # The folder is made before the graph starts and deleted after it ends.
    assert "make_folder --> __start__" in diagram
    assert "__end__ --> delete_folder" in diagram


def test_the_diagram_tells_a_node_that_does_nothing_from_one_that_is_skipped() -> None:
    # The run always goes through these three; they just make no AI call.
    for node in ("recheck_previous_findings", "check_developer_explanations", "run_critic"):
        assert "otherwise no AI call, goes straight on" in line_of(node)
    # Only conditional edges lead here, so the graph goes around it.
    assert "otherwise the graph skips this node" in line_of("answer_critic_doubts")
    # Always calls its agent.
    assert "otherwise" not in line_of("run_logic_reviewer")


def test_every_box_says_what_happens_when_it_has_nothing_to_do() -> None:
    assert [name for name, _ in NODES if "<i>" not in line_of(name)] == []


@pytest.fixture
def mermaid_ink(monkeypatch) -> list[str]:
    """Stands in for the mermaid.ink web service; returns the requested addresses."""
    addresses = []

    def get(url, **kwargs):
        addresses.append(url)
        return SimpleNamespace(status_code=200, content=b"PNG", raise_for_status=lambda: None)

    monkeypatch.setattr(draw_graph_module.requests, "get", get)
    return addresses


def test_a_diagram_never_puts_a_slash_in_the_address(mermaid_ink, tmp_path) -> None:
    # Plain base64 turns "???" into "Pz8/". mermaid.ink reads the slash as part
    # of the path and answers 404.
    save_png("???", tmp_path / "x.png")

    encoded = mermaid_ink[0].removeprefix("https://mermaid.ink/img/")
    assert "/" not in encoded
    assert base64.urlsafe_b64decode(encoded) == b"???"


def test_a_busy_service_is_asked_again(monkeypatch, tmp_path) -> None:
    # mermaid.ink often answers 503 for a moment.
    statuses, waits = [503, 503, 200], []

    def get(url, **kwargs):
        status = statuses.pop(0)
        return SimpleNamespace(
            status_code=status, content=b"PNG %d" % status, raise_for_status=lambda: None
        )

    monkeypatch.setattr(draw_graph_module.requests, "get", get)
    monkeypatch.setattr(draw_graph_module.time, "sleep", waits.append)

    save_png("flowchart TD", tmp_path / "x.png")

    assert (tmp_path / "x.png").read_bytes() == b"PNG 200"
    assert len(waits) == 2


def test_draw_review_graph_writes_mermaid_and_png(mermaid_ink, tmp_path) -> None:
    mermaid_path, png_path = draw_review_graph(tmp_path / "out")

    assert mermaid_path.name == "review-graph.mmd"
    assert mermaid_path.read_text(encoding="utf-8") == render_mermaid()
    assert png_path.name == "review-graph.png"
    assert png_path.read_bytes() == b"PNG"
