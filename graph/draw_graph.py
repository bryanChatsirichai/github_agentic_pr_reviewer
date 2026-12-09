"""Save a picture of the review graph: ``uv run python -m graph.draw_graph [OUT_DIR]``.

Writes ``review-graph.mmd`` (Mermaid source) and ``review-graph.png`` into
OUT_DIR, default ``docs/``. The PNG is rendered by the public mermaid.ink
service, so it needs internet; only the diagram text (node names and edges)
is sent. The ``.mmd`` is written first, so it is saved even offline.
"""

import sys
from pathlib import Path

from graph.review_graph import build_review_graph

DEFAULT_OUT_DIR = Path(__file__).resolve().parent.parent / "docs"


def draw_review_graph(out_dir: Path) -> tuple[Path, Path]:
    """Write the compiled review graph as Mermaid source and as a PNG."""
    drawable = build_review_graph().get_graph()
    out_dir.mkdir(parents=True, exist_ok=True)
    mermaid_path = out_dir / "review-graph.mmd"
    mermaid_path.write_text(drawable.draw_mermaid(), encoding="utf-8")
    png_path = out_dir / "review-graph.png"
    drawable.draw_mermaid_png(output_file_path=str(png_path))
    return mermaid_path, png_path


if __name__ == "__main__":
    out_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_OUT_DIR
    for path in draw_review_graph(out_dir):
        print(f"wrote {path}")
