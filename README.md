# Agentic PR Reviewer.......

An agentic pull-request review system: GitHub PR events trigger LLM-driven reviewers with memory of previous findings and incremental diffs, run as a LangGraph graph. A critic/judge loop is planned (roadmap Steps 12–13).

Design: [`docs/agentic-pr-review-system-design.v1.md`](docs/agentic-pr-review-system-design.v1.md)
Roadmap: [`docs/implementation-roadmap.md`](docs/implementation-roadmap.md)
Framework decision: [`docs/framework-decision.md`](docs/framework-decision.md)
Multi-repo integration: [`docs/multi-repo-integration.md`](docs/multi-repo-integration.md)

## Quickstart

Requires [uv](https://docs.astral.sh/uv/).

```bash
cp .env.example .env   # fill in GITHUB_TOKEN, GITHUB_REPOSITORY, and the LLM key for your provider
uv sync                # install deps (Python 3.12 managed by uv)
uv run pytest          # test suite
uv run python -m orchestrator.main --pr 123 --event opened
```

## How it works

Each review run is one [LangGraph](https://docs.langchain.com/oss/python/langgraph/graph-api) graph. `orchestrator/main.py` parses the command line, checks the config and starts the graph; the review itself happens in the graph's nodes, in this order:

```text
load_review_state → build_pr_context ──(nothing new)──→ end
  → read_review_threads → recheck_previous_findings → check_developer_explanations
  → run_logic_reviewer → dedupe_and_file_new_findings → post_summary_comment
  → sync_inline_threads → end
```

| Where | What |
|---|---|
| `orchestrator/main.py` | Entry point: CLI, config check, starts the graph, exit codes |
| `graph/review_graph.py` | Wires the graph: nodes, edges, the "nothing new" branch. Its docstring maps each node to the log tags it writes |
| `graph/nodes.py` | The 9 nodes, in run order |
| `graph/graph_state.py` | `ReviewGraphState`: the data passed between nodes during one run |
| `orchestrator/`, `agents/`, `clients/github.py` | What the nodes call: memory, diff choice, re-check, explanations, inline threads, comment rendering, the LLM agents, GitHub |

The bot's findings are not saved by LangGraph: they live in a hidden block in the bot's own PR comment. Each run loads them first and saves them by posting its comment. Full design: [`docs/agentic-pr-review-system-design.v1.md`](docs/agentic-pr-review-system-design.v1.md), sections 7 (review flow) and 11.3 (the graph).

### Draw the graph

```bash
uv run python -m graph.draw_graph            # writes docs/review-graph.mmd and docs/review-graph.png
uv run python -m graph.draw_graph <folder>   # the same two files in <folder>
```

The picture is drawn from the compiled graph, so it always matches the code; re-run it after changing nodes or edges. The PNG is rendered by the public [mermaid.ink](https://mermaid.ink) service, so it needs internet; only the node names and edges are sent. The `.mmd` Mermaid source is written first, so it is saved even offline.

## Usage

Run as a module from the repo root with `uv run` (activating `.venv` manually also works — `uv run` handles it):

```bash
uv run python -m orchestrator.main --pr <PR_NUMBER> --event <EVENT>
```

### Examples

```bash
# Full review of PR #123 (as if the PR was just opened)
uv run python -m orchestrator.main --pr 123 --event opened

# Incremental review of PR #123 (as if a new commit was pushed)
uv run python -m orchestrator.main --pr 123 --event synchronize

# Manual dispatch path — no PR context, LLM + GitHub connectivity check only
uv run python -m orchestrator.main
```

Omitting both arguments is equivalent to `--pr 0 --event push` (the defaults).

| Argument | Required | Values | Meaning |
|---|---|---|---|
| `--pr` | no (default `0`) | any integer | Pull request number to review (the number in the GitHub URL: `github.com/you/repo/pull/123`). In CI this is filled in automatically by the GitHub Actions workflow. `0` means no PR context (manual dispatch run). |
| `--event` | no (default `push`) | see table below | The GitHub event that triggered the review. |

**Event values** (exactly what the GitHub Actions workflow can send):

| Value | Sent by | When |
|---|---|---|
| `opened` | `pull_request` trigger | PR created |
| `synchronize` | `pull_request` trigger | Commit pushed to open PR branch |
| `reopened` | `pull_request` trigger | Closed PR opened again |
| `push` | `workflow_dispatch` (manual "Run workflow") | Manual test run with no PR context |

The workflow has **no `push` trigger** — commits to branches without an open PR trigger nothing. Manual testing uses the "Run workflow" button (or `gh workflow run pr-review.yml`), which runs the `push` code path with `--pr 0`. Rapid pushes to a PR branch cancel superseded in-flight runs via `concurrency`.

**On/off switch (default off):** the review job runs only when the repo has an Actions *variable* `PR_REVIEW_ENABLED` set to `on`, in any case (Settings → Secrets and variables → Actions → *Variables* tab). Unset or any other value → the run shows the job as **skipped**: no runner, no LLM call. It must be a variable, not a secret: GitHub doesn't allow secrets in `if:`. Repos using the caller template have the same switch, read from their own variables.

Invalid values (e.g. `--pr abc`, or an unknown event) are rejected with a usage message and exit code 2. A successful run logs a startup line and exits 0.

### Required environment variables

Read from `.env` (loaded automatically) or the surrounding environment. See [`.env.example`](.env.example) and [`docs/llm-providers.md`](docs/llm-providers.md) for the full LLM provider scheme.

| Variable | Required | Meaning |
|---|---|---|
| `GITHUB_TOKEN` | yes | GitHub token with repo/PR access (`gh auth token` locally, `secrets.GITHUB_TOKEN` in CI) |
| `GITHUB_REPOSITORY` | yes | Repo under review, as `owner/repo` — set automatically by GitHub Actions |
| `MODEL_PROVIDER` | yes | `google` \| `openai` \| `claude` — selects the LLM provider; if unset (or unknown) the run logs an error and exits 1 |
| `GOOGLE_API_KEY` / `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` | one, matching `MODEL_PROVIDER` | API key for the chosen provider |
| `GOOGLE_MODEL` / `OPENAI_MODEL` / `CLAUDE_MODEL` | no | Model override; a sensible default per provider is used when unset. In CI these are repo *variables* (not secrets) |

## Dismissing a finding

If a finding is intentional, reply in its inline thread (or write `F003: <reason>` in a PR comment) explaining why. The bot reads replies on its next run with new code; if the explanation holds up, the finding is dismissed and the summary shows who explained it and why. Only the PR author and repo collaborators (owner, member, collaborator) can dismiss findings. Details: [design doc, section 8.3](docs/agentic-pr-review-system-design.v1.md#83-developer-explanations-orchestratorexplanationspy).

## Using the reviewer on other repositories

Any repo can be reviewed. It needs one workflow file, a copy of
[`templates/pr-review-caller.yml`](templates/pr-review-caller.yml), and one
API key secret.

- **Repo owner**: target repos call this repo directly.
- **Everyone else**: fork this repo and point the template at your fork.

Step-by-step setup for both, with diagrams and who can trigger a review:
[`docs/multi-repo-integration.md`](docs/multi-repo-integration.md).