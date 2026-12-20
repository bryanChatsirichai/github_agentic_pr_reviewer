"""Save a picture of the review graph: ``uv run python -m graph.draw_graph [OUT_DIR]``.

Writes ``review-graph.mmd`` (Mermaid source) and ``review-graph.png`` into
OUT_DIR, default ``docs/``. The PNG is rendered by the public mermaid.ink
service, so it needs internet; only the diagram text (node names, edges and the
notes below) is sent. The ``.mmd`` is written first, so it is saved even offline.

Nodes and edges come from the compiled graph. What a node does, which AI agent
it may call and how it uses the downloaded repo are written down here, because
the graph does not know them; ``tests/graph/test_draw_graph.py`` compares them
with the code.
"""

import base64
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import requests

from graph.review_graph import NODES, build_review_graph

DEFAULT_OUT_DIR = Path(__file__).resolve().parent.parent / "docs"


@dataclass(frozen=True)
class NodeNote:
    """What the picture says about one node."""

    does: str
    #: The AI agent it may call, and when: "only if …" or always. Empty for plain code.
    agent: str = ""
    when: str = ""
    #: What it does with the downloaded repo under review.
    repo: str = ""
    #: What happens when it has nothing to do, or can't. Left empty for an agent
    #: called "only if …": the graph's edges then tell.
    otherwise: str = ""


NODE_NOTES: dict[str, NodeNote] = {
    "load_review_state": NodeNote(
        "read the bot's earlier findings", otherwise="first review: there are none"
    ),
    "build_pr_context": NodeNote(
        "get the PR and its diff",
        otherwise="nothing new: the run ends here and nothing is posted",
    ),
    "read_review_threads": NodeNote(
        "read the inline comment threads",
        otherwise="can't be read: sync_inline_threads does nothing",
    ),
    "recheck_previous_findings": NodeNote(
        "are earlier findings fixed?", "Re-check agent", "only if an earlier finding's file changed"
    ),
    "check_developer_explanations": NodeNote(
        "did a developer explain a finding?",
        "Explanation judge",
        "only if a trusted developer explained an open finding",
    ),
    "run_logic_reviewer": NodeNote(
        "find new logic and security bugs",
        "Logic reviewer",
        "every review with new code",
        "DOWNLOAD the PR's head commit (git fetch), then look up code in it",
        "download fails: reviews from the diff alone",
    ),
    "dedupe_and_file_new_findings": NodeNote(
        "drop repeats, give IDs", otherwise="no findings: nothing to do"
    ),
    "run_critic": NodeNote(
        "are the new findings real?",
        "Critic",
        "only if there are new findings and the download worked",
        "look up code in the download",
    ),
    "answer_critic_doubts": NodeNote(
        "what does the code say about the doubt?",
        "Doubt answerer",
        "only if the critic is uncertain and tries are left",
        "look up code in the download",
    ),
    "judge_findings": NodeNote(
        "label findings, set the overall rating (fixed rules)",
        otherwise="no new findings: still rates the earlier open ones",
    ),
    "post_summary_comment": NodeNote(
        "post the review and save the findings",
        otherwise="no new findings: still posts",
    ),
    "sync_inline_threads": NodeNote(
        "update the inline comments", otherwise="nothing changed: nothing to do"
    ),
}

#: When each conditional edge is taken, by (source, target).
BRANCH_LABELS: dict[tuple[str, str], str] = {
    ("build_pr_context", "read_review_threads"): "new code",
    ("build_pr_context", "__end__"): "nothing new",
    ("run_critic", "answer_critic_doubts"): "uncertain, tries left",
    ("run_critic", "judge_findings"): "nothing to check, all settled, or no tries left",
    ("answer_critic_doubts", "run_critic"): "evidence found",
    ("answer_critic_doubts", "judge_findings"): "nothing found",
}

#: What happens around the graph: the workflow and ``run_review`` in ``orchestrator/main.py``.
_BEFORE = [
    ("checkout", "GitHub workflow", "check out github_agentic_pr_reviewer, the reviewer's own code"),
    ("make_folder", "main.py · run_review", "make an empty temporary folder for the repo under review"),
]
_AFTER = ("delete_folder", "main.py · run_review", "DELETE the folder with the download, also after an error")

#: Seconds to wait before each new try when mermaid.ink is busy (HTTP 5xx).
_RETRY_WAITS = (3, 10, 20)

#: Mermaid wraps text at 200 px by default, which makes the boxes narrow and tall.
_CONFIG = """\
---
config:
  flowchart:
    curve: linear
    wrappingWidth: 620
---"""

_STYLES = """\
    classDef code fill:#f3f4f6,stroke:#9ca3af,color:#111827
    classDef ai fill:#fff4d6,stroke:#c99a1d,stroke-width:3px,color:#111827
    classDef outside fill:#e8f0fe,stroke:#4a74c9,stroke-dasharray:5 4,color:#1a3a7a
    classDef ends fill:#e0e7ff,stroke:#6366f1,color:#312e81"""


def render_mermaid() -> str:
    """The compiled review graph as Mermaid source, with the notes above.

    Raises KeyError for a node or conditional edge without a note.
    """
    number = {name: n for n, (name, _) in enumerate(NODES, start=1)}
    edges = build_review_graph().get_graph().edges
    always_entered = {e.target for e in edges if not e.conditional}
    lines = [_CONFIG, "flowchart TD"]
    for box, title, does in [*_BEFORE, _AFTER]:
        lines.append(f'    {box}["<b>{title}</b><br/>{does}"]:::outside')
    lines += ["    __start__([start]):::ends", "    __end__([end]):::ends"]
    for name, n in number.items():
        note = NODE_NOTES[name]
        text = [f"<b>{n} {name}</b>", note.does]
        otherwise = note.otherwise
        if note.agent:
            text.append(f"<b>AI agent: {note.agent}</b>, {note.when}")
            if note.when.startswith("only if"):
                otherwise = (
                    "otherwise no AI call, goes straight on"
                    if name in always_entered
                    else "otherwise the graph skips this node"
                )
        if note.repo:
            text.append(f"<b>Repo:</b> {note.repo}")
        text.append(f"<i>{otherwise}</i>")
        lines.append(f'    {name}["{"<br/>".join(text)}"]:::{"ai" if note.agent else "code"}')

    lines += ["    checkout --> make_folder", "    make_folder --> __start__"]
    # LangGraph sorts edges by name; run order gives a top-to-bottom layout.
    order = {"__start__": 0, **number, "__end__": len(number) + 1}
    for edge in sorted(edges, key=lambda e: (order[e.source], order[e.target])):
        if edge.conditional:
            label = BRANCH_LABELS[edge.source, edge.target]
            lines.append(f'    {edge.source} -.->|"{label}"| {edge.target}')
        else:
            lines.append(f"    {edge.source} --> {edge.target}")
    lines += ["    __end__ --> delete_folder", _STYLES]
    return "\n".join(lines) + "\n"


def save_png(mermaid: str, path: Path) -> None:
    """Render ``mermaid`` with mermaid.ink and write the PNG to ``path``.

    Not LangChain's ``draw_mermaid_png``: it puts plain base64 in the address,
    and mermaid.ink answers 404 when that contains a ``/``.

    Raises ``requests.RequestException`` when the service can't be reached or
    refuses the diagram.
    """
    encoded = base64.urlsafe_b64encode(mermaid.encode("utf-8")).decode("ascii")
    for wait in (*_RETRY_WAITS, None):
        reply = requests.get(
            f"https://mermaid.ink/img/{encoded}",
            params={"type": "png", "bgColor": "!white"},
            timeout=60,
        )
        if reply.status_code < 500 or wait is None:
            break
        time.sleep(wait)
    reply.raise_for_status()
    path.write_bytes(reply.content)


def draw_review_graph(out_dir: Path) -> tuple[Path, Path]:
    """Write the review graph as Mermaid source and as a PNG."""
    mermaid = render_mermaid()
    out_dir.mkdir(parents=True, exist_ok=True)
    mermaid_path = out_dir / "review-graph.mmd"
    mermaid_path.write_text(mermaid, encoding="utf-8")
    png_path = out_dir / "review-graph.png"
    save_png(mermaid, png_path)
    return mermaid_path, png_path


if __name__ == "__main__":
    out_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_OUT_DIR
    for path in draw_review_graph(out_dir):
        print(f"wrote {path}")
