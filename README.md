# Agentic PR Reviewer.

An LLM reviewer for GitHub pull requests. It remembers its earlier findings, reviews only new changes, can look up code outside the diff, double-checks its new findings with a second agent, marks the ones it can't prove, and runs as a LangGraph graph.

Docs: [multi-repo setup](docs/multi-repo-integration.md) · [LLM providers](docs/llm-providers.md) · [design](docs/agentic-pr-review-system-design.v1.md) · [how it looks up code](docs/step-11/step-11-architecture.md) · [how it checks its findings](docs/step-12/step-12-architecture.md) · [how it labels them](docs/step-13/step-13-architecture.md) · [known issues](docs/known-issues-limits-and-solutions.md) · [roadmap](docs/implementation-roadmap.md) · [framework decision](docs/framework-decision.md)

## Use it on your repository

1. **Add the settings** below in the repo you want reviewed (Settings → Secrets and variables → Actions).
2. **Require approval for outside PRs**: Settings → Actions → General → *Require approval for all external contributors*.
3. **Copy** [`templates/pr-review.yml`](templates/pr-review.yml) to `.github/workflows/pr-review.yml` on a new branch.
4. **Open a PR** from that branch. It reviews itself, so you can check the setup before merging.

Not the owner of this repo? Use a fork and point the template's `uses:` line at it. See [fork setup](docs/multi-repo-integration.md#b-fork-setup), which also covers troubleshooting.

## Settings

| Name | Type | Required | Values | When unset |
|---|---|---|---|---|
| `PR_REVIEW_ENABLED` | Variable | yes | `on` (any case) | Off: job skipped, no LLM call |
| `LLM_API_KEY` | Secret | yes | API key of your provider | Run fails (exit 1), nothing is posted |
| `LLM_MODEL` | Variable | yes | Model name, e.g. `gpt-6-luna` | Same |
| `LLM_PROVIDER_OR_URL` | Variable | yes | `openai` \| `anthropic` \| `google_genai`, or the `https://` address of an OpenAI-compatible API | Same |
| `LOG_LEVEL` | Variable | no | `DEBUG` \| `INFO` \| `WARNING` \| `ERROR` | `INFO` |

There is no default model: see [LLM providers](docs/llm-providers.md) for help choosing one. If your repo still uses `MODEL_PROVIDER` and the per-provider keys, see [moving from the old settings](docs/multi-repo-integration.md#moving-from-the-old-settings).

Reviews are **off by default**. Any value other than `on` disables them, including unset, `off`, `true` and `1`. A *secret* named `PR_REVIEW_ENABLED` also leaves them off, because GitHub doesn't allow secrets in `if:` conditions. To pause reviews, set the variable to `off`.

Other numbers, such as how often the critic may run and how much code an agent may look up, are in [`review_limits.py`](review_limits.py). They apply to every repo that uses this reviewer.

## Dismissing a finding

Reply in the finding's inline thread, or comment `F003: <reason>` on the PR. On the next run with new code, the bot dismisses the finding if the explanation holds up. Only the PR author and collaborators can dismiss findings. See the [design doc, §8.3](docs/agentic-pr-review-system-design.v1.md#83-developer-explanations-orchestratorexplanationspy).

## How it works

`orchestrator/main.py` starts one LangGraph graph per run ([`graph/review_graph.py`](graph/review_graph.py), nodes in [`graph/nodes.py`](graph/nodes.py)):

```text
load_review_state → build_pr_context ──(nothing new)──→ end
  → read_review_threads → recheck_previous_findings → check_developer_explanations
  → run_logic_reviewer → dedupe_and_file_new_findings → run_critic ⇄ answer_critic_doubts
  → judge_findings → post_summary_comment → sync_inline_threads → end
```

The logic reviewer looks for logic and security bugs, starting from the diff. To check who uses the changed code, it can read and search the repo at the PR's head commit ([how it works](docs/step-11/step-11-architecture.md)).

A second agent, the critic, then checks each new finding against the code. If it is uncertain, the reviewer looks up its doubt and the critic checks once more ([how it works](docs/step-12/step-12-architecture.md)). Fixed rules turn its answers into labels: proven findings are marked as issues, unproven ones as suggestions, and weak or rejected ones are folded away. They also set the overall rating ([how it works](docs/step-13/step-13-architecture.md)).

Findings are stored in a hidden block in the bot's own PR comment, not by LangGraph. This repo reviews its own PRs with [`self-review.yml`](.github/workflows/self-review.yml). Other repos call [`pr-review-reusable.yml`](.github/workflows/pr-review-reusable.yml).

## Running locally

Requires [uv](https://docs.astral.sh/uv/). Fill in `.env` with `GITHUB_TOKEN` (e.g. `gh auth token`), `GITHUB_REPOSITORY` (`owner/repo`), and the [settings](#settings) above except `PR_REVIEW_ENABLED`.

```bash
cp .env.example .env
uv sync
uv run pytest
uv run python -m orchestrator.main --pr 123 --event opened       # full review
uv run python -m orchestrator.main --pr 123 --event synchronize  # incremental review
uv run python -m orchestrator.main                               # connectivity check only (--pr 0 --event push)
```

`--event` takes `opened`, `synchronize`, `reopened` or `push`. Invalid arguments exit with code 2.

The [graph picture](docs/review-graph.png) shows every node, which ones may call an AI agent, and where the reviewed repo is downloaded and deleted. To redraw it after changing nodes or edges, update the notes in `graph/draw_graph.py` and run `uv run python -m graph.draw_graph`. It writes `docs/review-graph.mmd` and `.png`. The PNG step sends the diagram text to [mermaid.ink](https://mermaid.ink).
