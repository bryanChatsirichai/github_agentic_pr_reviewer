"""Tests for graph/draw_graph.py — saving a picture of the review graph."""

from langchain_core.runnables.graph import Graph

from graph.draw_graph import draw_review_graph

NODES = [
    "load_review_state",
    "build_pr_context",
    "read_review_threads",
    "recheck_previous_findings",
    "check_developer_explanations",
    "run_logic_reviewer",
    "dedupe_and_file_new_findings",
    "run_critic",
    "post_summary_comment",
    "sync_inline_threads",
]


def test_draw_review_graph_writes_mermaid_and_png(monkeypatch, tmp_path) -> None:
    # The PNG comes from the mermaid.ink web service; stub it so the test stays offline.
    def fake_png(self, output_file_path=None, **kwargs):
        with open(output_file_path, "wb") as png:
            png.write(b"PNG")

    monkeypatch.setattr(Graph, "draw_mermaid_png", fake_png)

    mermaid_path, png_path = draw_review_graph(tmp_path / "out")

    mermaid = mermaid_path.read_text(encoding="utf-8")
    assert mermaid_path.name == "review-graph.mmd"
    assert all(node in mermaid for node in NODES)
    assert png_path.name == "review-graph.png"
    assert png_path.read_bytes() == b"PNG"
