# Agentic PR Review System — Architecture

> **Status:** Living document. Describes the code through roadmap Step 13, without the critic loop (Step 12).
> **Last updated:** 2026-12-19
> **Related:** [`implementation-roadmap.md`](implementation-roadmap.md) (build steps, task lists, verification records) · [`framework-decision.md`](framework-decision.md) · [`llm-providers.md`](llm-providers.md) · [`multi-repo-integration.md`](multi-repo-integration.md) · [`step-11/step-11-architecture.md`](step-11/step-11-architecture.md) (how the reviewer looks up code) · [`step-12/step-12-architecture.md`](step-12/step-12-architecture.md) (how the critic checks findings) · [`step-13/step-13-architecture.md`](step-13/step-13-architecture.md) (how findings are labelled)
> **Legend:** ✅ built · 🚧 built, live verification pending · 📋 planned.
>
> **Diagram conventions** (all diagrams use the same visual language):
>
> | Element | Meaning |
> |---|---|
> | Amber box | An LLM call: costs money, answers can vary |
> | Blue cylinder | External system (GitHub, LLM provider) |
> | Green box | A resulting status or outcome |
> | Dashed grey box | Planned, not built |
> | Diamond | A decision |
> | `file · function` in a box | Where that box lives in the code |
> | Step ID (`1`–`8`, `3b`, `4a`, `4b`, `6b`, `6c`) | The step in the review-flow table (section 7), which also gives its log tag |

## Contents

1. [Summary](#1-summary)
2. [Goals and non-goals](#2-goals-and-non-goals)
3. [Status](#3-status)
4. [System context](#4-system-context)
5. [Components](#5-components)
6. [Data and state](#6-data-and-state)
7. [Review flow](#7-review-flow)
8. [Subsystems](#8-subsystems)
9. [Cross-cutting concerns](#9-cross-cutting-concerns)
10. [Design decisions](#10-design-decisions)
11. [Graph, threads, tools and planned steps](#11-graph-threads-tools-and-planned-steps)
12. [Limitations, risks and open questions](#12-limitations-risks-and-open-questions)
- [Appendix A: Repository layout](#appendix-a-repository-layout)

---

## 1. Summary

An AI reviewer for GitHub pull requests. It reviews a PR when it is opened and again on every push. Unlike a stateless reviewer, it keeps **per-PR memory** of its findings, **re-checks** them against new code (fixed → resolved, came back → reopened), lets developers **dismiss** a wrong finding by explaining it in a comment or in the finding's inline thread, and does not re-report issues it already raised. Each open finding, unless it is weak, also gets an **inline thread** on its code line, which the bot updates once per status change.

```mermaid
flowchart LR
    O[PR opened] --> R[Review PR]
    R --> P["Findings posted<br/>summary + inline threads"]
    P --> F[Developer fixes or explains]
    F --> C[New commit pushed]
    C --> RR["Re-check previous findings<br/>+ review the new changes"]
    RR --> U["Statuses updated<br/>thread replies, new findings posted"]
    U -->|more to fix| F
    U -->|all resolved| H[Human review + merge]
```

**Architectural principles**

- **Deterministic orchestrator, narrow agents.** Python decides what to fetch, which agents run, what is saved and what is posted. LLMs only make judgments, each on a well-scoped question.
- **GitHub is the source of truth**, including the review state, which lives in the bot's own PR comments.
- **Agents never write to GitHub.** Posting is orchestrator-only.
- **Humans approve and merge.** The bot advises; it never submits an approving or change-requesting GitHub review, merges or edits code. Its "Overall" rating is advisory text in the comment.
- **Fail loudly.** A failed run posts nothing, so an empty comment can never pass for a clean review.

## 2. Goals and non-goals

**Goals**

1. Review every PR on open and on every new commit.
2. Track each finding across commits: fixed, regressed, or dismissed with a reason.
3. Never re-report a known issue as new.
4. Keep false positives low (the reviewer can check code outside the diff; a critic checks its new findings; the ones it can't prove are marked).
5. Leave an audit trail: who changed a finding's status, and why.

**Non-goals (for now)**

- Approving, requesting changes or merging (humans decide).
- Modifying code or pushing commits.
- Executing repository code (tests, builds) — needs a security review first.
- Memory across PRs, and an organisation-wide service (GitHub App).

## 3. Status

| Phase | Step | Capability | Status |
|---|---|---|---|
| A Setup | 0–1 | Project scaffold; GitHub Actions trigger | ✅ |
| B Stateless review | 2–5 | GitHub client, PR context, first LLM review, re-review per commit | ✅ |
| C Memory | 6–7 | State in bot comments; previous findings fed to the reviewer; dedupe | ✅ |
| D Incremental + re-check | 8 | Incremental diff (full / incremental / noop) | ✅ |
| | 9 | Re-check pass, developer explanations, status labels, "Overall" counts open findings | ✅ |
| | 9b | Inline review threads, thread replies as explanations | ✅ threads are resolved by hand (section 11.2) |
| E Agentic structure | 10 | LangGraph graph skeleton: the same review run as 9 nodes (section 11.3) | ✅ |
| | 11 | The logic reviewer can look up code outside the diff (section 11.4) | ✅ |
| | 12 | A critic checks every new finding once (section 11.5) | 🚧 |
| | 13 | A judge (plain code) labels each finding and rates the PR (section 11.5) | 🚧 |
| | 12 (loop), 14 | Critic loop, specialised reviewers | 📋 |

Task lists and verification records per step: [`implementation-roadmap.md`](implementation-roadmap.md).

---

## 4. System context

```mermaid
flowchart LR
    dev([Developer]) -->|"① opens PR / pushes<br/>(comments are read on the next review)"| GH[("GitHub<br/>repo · PR · comments")]
    GH -->|"② pull_request event"| GA["GitHub Actions<br/>fresh runner per run"]
    GA -->|"③ python -m orchestrator.main"| ORCH["Python orchestrator<br/>orchestrator/main.py → graph/review_graph.py"]
    ORCH <-->|"④ REST + GraphQL reads: PR, files,<br/>compares, comments, review threads"| GH
    ORCH <-->|"⑤ structured-output calls"| LLM[("LLM provider<br/>Gemini · OpenAI · Claude")]
    ORCH -->|"⑥ post review comment (+ hidden state),<br/>inline threads, thread replies"| GH
    human([Human reviewer]) -->|approves, merges| GH

    classDef ext fill:#e8f0fe,stroke:#4a74c9,color:#1a3a7a
    class GH,LLM ext
```

**Runtime**

| Aspect | Choice |
|---|---|
| Triggers | `pull_request: [opened, synchronize, reopened]`; `workflow_dispatch` (manual smoke test, `--pr 0`: checks the token and pings the LLM only) |
| Concurrency | One run per PR; a newer push cancels the in-flight run |
| Token | `GITHUB_TOKEN` with `contents: read`, `pull-requests: write` |
| Runner | `ubuntu-latest`, `astral-sh/setup-uv` (Python 3.12), `uv sync`, then the entry point |
| LLM config | `LLM_API_KEY` secret, `LLM_MODEL` and `LLM_PROVIDER_OR_URL` variables. All required, no default model ([`llm-providers.md`](llm-providers.md#set-up-a-provider)) |
| Logging | `LOG_LEVEL` repo variable (default INFO); the `pr-reviewer.flow` trace stays at INFO (section 9.4) |

`opened` starts the first review. `synchronize` runs on each push. `reopened` takes the same stateful path as `synchronize`: comments survive while a PR is closed, but the head may have moved. Comments alone do not start a run.

**Deployment options**

| Option | Where the workflow lives | Status |
|---|---|---|
| Per-repository workflow | copied into each repo | ✅ used for this repo's self-review (`self-review.yml`) |
| Reusable workflow (`workflow_call`) | this repo; callers keep a thin wrapper (`templates/pr-review.yml`) | ✅ |
| GitHub App / webhook service | a central service | 📋 future |

```mermaid
flowchart LR
    subgraph caller ["Target repo"]
        CW["pr-review.yml<br/>from templates/pr-review.yml"]
        CPR[(Caller PR)]
    end
    subgraph this ["Reviewer repo (public): this repo for the owner, or a user's fork"]
        RW["pr-review-reusable.yml<br/>workflow_call"]
        CODE["orchestrator + agents<br/>checked out at main"]
    end
    CW -->|"① uses: owner/…@main · with: llm_model, llm_provider_or_url<br/>secrets: LLM_API_KEY only"| RW
    RW -->|"② checkout pinned to the reviewer repo"| CODE
    CODE -->|"③ caller's github.token<br/>posts the review comment"| CPR
```

The owner's repos call this repo; anyone else forks it and points both the caller's `uses:` and the reusable checkout at the fork. In a called workflow, `github.token`, `github.repository` and `github.event` belong to the **caller**, so the reviewer posts on the caller's PR with the caller's permissions. The checkout is pinned to the reviewer repo (the default would fetch the caller's). Callers forward only `LLM_API_KEY`, never `secrets: inherit`. The self-review workflow stays a separate file, because it runs the reviewer code from the PR, so a change to the reviewer is tested on itself. The reusable workflow always runs `main`. Details: [`multi-repo-integration.md`](multi-repo-integration.md).

**Technology**

| Concern | Technology |
|---|---|
| Language, packaging | Python 3.12, uv (`pyproject.toml`, `uv.lock`) |
| GitHub | PyGithub (REST); GraphQL through PyGithub's requester for review threads (read; resolve is attempted but refused for `GITHUB_TOKEN`, section 11.2) |
| LLM access | LangChain `init_chat_model` + `with_structured_output`; `langchain-google-genai`, `-openai`, `-anthropic` |
| Contracts | Pydantic v2 |
| State | JSON block in bot PR comments |
| Tests | pytest, fully offline (mocked GitHub, scripted LLM fakes) |
| Agent workflow | LangGraph 1.x (`langgraph>=1.2,<2`), hand-built `StateGraph` with Pydantic state, Step 10 ([decision](framework-decision.md)) |

---

## 5. Components

Layered view, top to bottom: entry → orchestration → agents → external systems. Edge labels are the step IDs from section 7, so each arrow can be followed to its step and log tag.

```mermaid
flowchart TB
    WF["GitHub Actions workflows<br/>self-review.yml · pr-review-reusable.yml"]
    ENTRY["orchestrator/main.py · run_review<br/>CLI · config check · exit codes"]

    subgraph ORCH ["Orchestration — graph/ + orchestrator/"]
        MAIN["graph/<br/>review_graph.py: nodes + edges<br/>nodes.py: 11 nodes · graph_state.py"]
        subgraph STEPS [" "]
            direction LR
            CMT["comment.py<br/>render_comment"]
            MM["memory.py<br/>load / save state · IDs<br/>snippets · dedupe"]
            CB["context_builder.py · build_context<br/>diff.py · choose_diff"]
            RCK["recheck.py<br/>skip_unchanged · recheck_findings<br/>apply_outcomes"]
            EXP["explanations.py<br/>developer_replies · apply_explanations"]
            CRT["critic.py<br/>check"]
            JDG["judge.py<br/>judge_finding · overall_rating"]
            THR["threads.py<br/>commentable_lines · threads_by_finding<br/>plan_thread_actions · thread_replies"]
        end
    end

    subgraph AGENTS ["Agents — agents/"]
        direction LR
        REV["reviewer_agents/factory.py<br/>logic reviewer<br/>(+ parser.py text repair)"]
        LOOP["tool_loop.py · look_up_code<br/>lookups before the answer"]
        STR["structured.py · ask_structured<br/>re-check agent · explanation judge<br/>critic"]
        LLMF["llm.py · get_llm<br/>prompts/*.md"]
    end

    TOOLS["tools/repo_tools.py<br/>search_code · read_file · list_files"]
    DL["clients/download_reviewed_repo.py<br/>the reviewed repo at the head commit"]
    GHC["clients/github.py<br/>all GitHub API access"]
    GHAPI[("GitHub<br/>REST + GraphQL API · git")]
    PROV[("LLM provider")]

    WF --> ENTRY --> MAIN
    MAIN -->|"7 render"| CMT
    MAIN -->|"2 load · 6 file · 7 save"| MM
    MAIN -->|"3 context"| CB
    MAIN -->|"4a re-check"| RCK
    MAIN -->|"4b explanations"| EXP
    MAIN -->|"3b read · 8 sync threads"| THR
    MAIN -->|"6b critic"| CRT
    MAIN -->|"6c judge"| JDG
    MAIN -->|"5 download"| DL
    MAIN -->|"5 review"| REV
    REV --> LOOP
    CRT -->|"lookups, then<br/>one form"| LOOP & STR
    LOOP -->|"lookups"| TOOLS
    TOOLS -->|"read only"| DL
    DL --> GHAPI
    RCK -->|"one call per<br/>changed finding"| STR
    EXP -->|"one call per<br/>explained finding"| STR
    REV & LOOP & STR --> LLMF
    LLMF --> PROV
    ORCH -->|"API reads + all writes"| GHC
    GHC --> GHAPI

    classDef llm fill:#fff4d6,stroke:#c99a1d,color:#5a4300
    classDef ext fill:#e8f0fe,stroke:#4a74c9,color:#1a3a7a
    class REV,LOOP,STR llm
    class GHAPI,PROV ext
    style STEPS fill:none,stroke:none
```

Every module uses the Pydantic contracts in `models/` (section 6.1); that dependency is left out of the diagram to keep it readable.

| Module | Responsibility |
|---|---|
| `orchestrator/main.py` | Entry point (`--pr`, `--event`), the config check, starting the review graph (`run_review`), and mapping fatal errors to exit code 1 |
| `graph/review_graph.py` | The review run as a LangGraph graph: `build_review_graph` (nodes, edges, the noop branch), and each node's `[node-x]` start and done log lines. Its module docstring maps each node to its log tags (section 11.3) |
| `graph/nodes.py` | The 11 nodes, one per step of section 7, in run order, plus their helpers |
| `graph/graph_state.py` | `ReviewGraphState`: the data LangGraph passes between nodes during one run |
| `graph/draw_graph.py` | `python -m graph.draw_graph`: saves the compiled graph as Mermaid source and a PNG (rendered by mermaid.ink) |
| `orchestrator/comment.py` | `render_comment`: the visible summary comment (section 8.4), with folded lists of weak findings and of those the critic rejected |
| `orchestrator/context_builder.py` | `build_context(pr, state)`: the only place GitHub data is assembled into a `PRContext`; records `diff_mode` |
| `orchestrator/diff.py` | `choose_diff`: full / incremental / noop (section 8.1) |
| `orchestrator/recheck.py` | Re-check of previous findings: `skip_unchanged` (no LLM), `recheck_findings` (re-check agent), `apply_outcomes` (section 8.2) |
| `orchestrator/explanations.py` | Developer explanations: `developer_replies`, `collect_explanations`, `apply_explanations` (explanation judge) (section 8.3) |
| `orchestrator/critic.py` | The critic: `Critic.check` (lookups, then one answer per finding) (section 11.5) |
| `orchestrator/judge.py` | The judge, plain code: `judge_finding` labels a new finding, `overall_rating` rates the PR (section 11.5) |
| `orchestrator/memory.py` | State block render/parse, `load_memory` / `save_memory`, `resolve_bot_login`, lifecycle table, IDs, `cut_snippet`, `drop_duplicates`, `file_new_findings` |
| `orchestrator/threads.py` | Inline threads, pure (no I/O): `commentable_lines`, `finding_marker` / `threads_by_finding`, `plan_thread_actions`, `thread_replies` (section 11.2) |
| `clients/github.py` | Every GitHub API read and write: PR metadata, files (with blob SHA), diff rendering, `compare_commits`, `get_merge_base_sha`, `get_file_content`, `file_exists`, bot comments, all comments (with `author_association`), `post_review_comment`, and for threads `get_review_threads` (GraphQL, all pages), `post_inline_comments`, `reply_to_review_comment`, `set_thread_resolved`. `repo`/`client` are injectable for offline tests |
| `clients/download_reviewed_repo.py` | `download_reviewed_repo`: the reviewed repo at the head commit, once per run, into a temporary folder that `run_review` deletes when the run ends |
| `tools/repo_tools.py` | `build_repo_tools`: the read-only lookup tools over that download (section 11.4) |
| `agents/llm.py` | Provider-agnostic chat model from the three `LLM_*` settings; counts LLM calls per agent and logs token usage |
| `agents/tool_loop.py` | `look_up_code`: runs the model's lookups until it answers or reaches a limit |
| `agents/structured.py` | `ask_structured`: one question, one small JSON object, retried once; None on failure |
| `agents/reviewer_agents/` | `build_reviewer` binds a prompt file and the tools to the model; `Reviewer.review` runs the lookups, then adds text repair (`parser.py`), one retry and the fallback to the diff alone |
| `models/` | Pydantic contracts (section 6.1) |

**Agents today.** All four use the same model. The logic reviewer and the critic have tools.

| Agent | Prompt | Question | Output |
|---|---|---|---|
| Logic reviewer | `logic-reviewer.md` | What new defects does this diff introduce? | `ReviewResult` (findings) |
| Re-check agent | `recheck.md` | Is this one previous defect still in the current code? | `RecheckVerdict` (yes/no + reason) |
| Explanation judge | `explanation-judge.md` | Does this developer's explanation hold up against the code? | `ExplanationVerdict` (yes/no + reason) |
| Critic | `critic.md` | Are these new findings real? | `CriticReview` (confirmed / rejected / uncertain + reason, per finding) |

The re-check agent and the explanation judge answer one narrow question about one existing finding, so a confused answer cannot invent new issues. Nor can the critic's: answers about findings it was not asked about are ignored.

**LLM call paths**

```mermaid
flowchart LR
    subgraph reviewer ["Step 5 · logic reviewer — factory.py · Reviewer.review"]
        LK["LLM calls with tools<br/>tool_loop.py · look_up_code"] -->|"asks for lookups"| LK
        LK -->|"replies with a complete review"| OK["ReviewResult"]
        LK -->|"any other reply, or a limit"| SO
        SO["LLM call<br/>with_structured_output(ReviewResult)"] -->|parsed| OK
        SO -->|not parsed| TR["parser.py · parse_review<br/>text repair"]
        TR -->|ok| OK
        TR -->|fails| RT["LLM call<br/>retry once, error fed back"]
        RT -->|parsed| OK
        RT -->|fails again| ERR["FindingParseError<br/>run exits 1"]
    end
    subgraph single ["Steps 4a / 4b · re-check agent, explanation judge — structured.py · ask_structured"]
        Q["LLM call<br/>with_structured_output(verdict)"] -->|parsed| OK2["verdict"]
        Q -->|not parsed| RT2["LLM call<br/>retry once"]
        RT2 -->|parsed| OK2
        RT2 -->|fails again| KEEP["None<br/>finding keeps its status"]
    end

    classDef llm fill:#fff4d6,stroke:#c99a1d,color:#5a4300
    classDef outcome fill:#e6f4ea,stroke:#3c8d4f,color:#1d4d2a
    class LK,SO,RT,Q,RT2 llm
    class OK,OK2,KEEP outcome
```

If anything in the reviewer's path fails while it has tools, the path runs once more from the diff alone, starting at the structured call; only a failure there fails the run. A failed re-check or judgment only leaves one finding unchanged, and without the critic, the judge labels the new findings by the reviewer's confidence. `main.py` checks the settings (`resolve_model()`) and builds the model once (`get_llm()`) before the graph starts, so a missing setting or an unusable provider name fails fast, even when there is nothing new to review.

**Responsibility boundary: orchestrator data vs. agent tools.** PR data is fetched by the orchestrator and placed in the prompt; agents never request it. Making an LLM decide to fetch data every run needs would burn tokens and risk the step being skipped. Agent tools (section 11.4) are only for optional lookups in a downloaded copy of the repo.

| Who | Fetches | When |
|---|---|---|
| Orchestrator | PR metadata, files, compares, bot comments, merge-base | Every run |
| Orchestrator | Review threads (GraphQL) | Every run with new code |
| Orchestrator | Head file contents, human PR comments | Only when a step needs them; each head file once per run |
| Orchestrator | The reviewed repo at the head commit (`git fetch`, no history) | Every run with new code, before the logic reviewer; the critic uses the same copy |
| Logic reviewer, critic | Files, code search and file names in that copy | Only when it asks, through the tools |

---

## 6. Data and state

### 6.1 Models

```mermaid
classDiagram
    class PRContext {
        +int pr_number
        +str title, body, author
        +str base_branch, head_branch
        +str base_sha, head_sha
        +str diff
        +DiffMode diff_mode
        +list changed_files
        +list existing_comments
        +list~StoredFinding~ previous_findings
        +ContextSummary summary
    }
    class ReviewResult {
        +list~Finding~ findings
    }
    class Finding {
        +str id
        +FindingStatus status
        +Severity severity
        +str file
        +int line
        +str title, description
        +float confidence
    }
    class ReviewState {
        +int schema_version
        +str reviewed_sha
        +str base_ref
        +str base_merge_sha
        +dict file_shas
        +int next_id
        +list~StoredFinding~ findings
    }
    class StoredFinding {
        +str id
        +FindingStatus status
        +str rejected_by
        +Severity severity
        +str file
        +int line
        +str title, description
        +float confidence
        +str snippet
        +int thread_id
        +list~str~ explained_by
        +str rejection_reason
        +str label
        +str critic_doubt
    }
    class RecheckVerdict {
        +bool issue_present
        +str reason
    }
    class ExplanationVerdict {
        +bool accepted
        +str reason
    }
    PRContext o-- StoredFinding : previous_findings
    ReviewResult *-- Finding
    ReviewState *-- StoredFinding
    Finding ..> StoredFinding : file_new_findings()
    RecheckVerdict ..> StoredFinding : apply_outcomes()
    ExplanationVerdict ..> StoredFinding : apply_explanations()
```

There are two kinds of finding on purpose:

| | `Finding` | `StoredFinding` |
|---|---|---|
| Written by | the reviewer LLM | the orchestrator only |
| `id` | the LLM's own numbering, discarded | stable, from `next_id`, never reused |
| `status` | always `new` | never `new` (section 6.3) |
| Extra fields | — | `rejected_by`, `snippet`, `thread_id` (always `null`: threads are found by marker, section 11.2; kept because every saved block contains it), `explained_by`, `rejection_reason`, `label` (`normal`, `suggestion` or `weak`), `critic_doubt` |
| Limits | — | `line ≥ 1`; `description` ≤ 1,000 chars, `rejection_reason` and `critic_doubt` ≤ 300 chars; `extra="forbid"` |

Enums: `Severity` = `low | medium | high | critical` (independent of `confidence`). `Rating` = `approve | comment | request_changes` (`orchestrator/judge.py`). `DiffMode` = `full | incremental | noop`. `ReviewState()` with no arguments is the empty state: full review, IDs start at `F001`. Validation enforces unique IDs and `next_id` greater than every stored ID.

### 6.2 State storage

Each run starts on a fresh runner, so state cannot live on disk. It rides in each bot comment as a hidden HTML comment, invisible on the rendered page and returned verbatim by the API:

```markdown
🤖 AI Review
## Review Findings
…visible review…

<!-- ai-review-state:v1 {"schema_version":1,"reviewed_sha":"abc789…","base_ref":"main",
 "base_merge_sha":"9f1e2d…","file_shas":{"src/JobService.java":"1a2b…"},"next_id":4,
 "findings":[{"id":"F001","status":"open","severity":"medium","file":"src/JobService.java",
   "line":82,"title":"Page number is not validated","snippet":"int offset = page * size;",…}]} -->
```

**Load** (step 2, `memory.py · load_memory`):

```mermaid
flowchart TD
    A["clients/github.py · get_existing_review_comments<br/>bot-marked comments, newest first"] --> C{next comment?}
    C -->|none left| E["ReviewState() — full review"]
    C -->|yes| D{"author == bot login?<br/>(REVIEW_BOT_LOGIN, default github-actions[bot])"}
    D -->|"no: anyone can paste a block"| C
    D -->|yes| F{"parse_state_block<br/>block present and passes validation?"}
    F -->|no: warn| C
    F -->|yes| G["use this state"]

    classDef outcome fill:#e6f4ea,stroke:#3c8d4f,color:#1d4d2a
    class E,G outcome
```

- A corrupt newest block falls back to an older valid one, so IDs never restart at `F001`.
- The developer-explanation step treats this same comment as "the last review" and reads only replies after it. Both use `resolve_bot_login()`, so they cannot disagree.
- Fields added later have defaults, so older blocks still load. The reverse does not hold: with `extra="forbid"`, code older than a block's fields rejects it and falls back to an earlier block (section 12). The parsed state is still treated as untrusted (section 9.1).

**Save** (`save_memory`): the block is appended to the review body and posted with it. **Posting is saving** — there is no separate write, so the stored state always matches what the developer saw, a failed post saves nothing, and older comments are free history. Every run with new code posts, so the newest comment always describes the newest commit.

**Encoding and size.** After serialisation `<` and `>` are escaped, so a snippet containing `-->` cannot close the HTML comment. The block is capped at 40,000 chars (`MAX_STATE_BLOCK_CHARS`; comment bodies max out at 65,536). Over the cap, the oldest `closed`/`rejected` findings are dropped first; if it still does not fit, the run raises `StateTooLargeError` and posts nothing. Open, reopened and resolved findings are never dropped, because a lost one would be re-reported under a new ID.

`load_memory` / `save_memory` are the only interface, so a database could replace the storage without touching callers.

### 6.3 Finding lifecycle

Allowed moves are enforced by `ALLOWED_TRANSITIONS` (`orchestrator/memory.py`); any other move, including a move to the same status, raises `IllegalTransitionError`.

```mermaid
stateDiagram-v2
    [*] --> new: step 5 · reviewer reports it
    new --> open: step 6 · file_new_findings
    open --> resolved: step 4a · re-check says gone, or file deleted
    open --> rejected: step 4b · explanation accepted, or step 6c · critic rejected it
    resolved --> reopened: step 4a · re-check says present again
    resolved --> verified: not yet assigned to a step
    reopened --> resolved: step 4a · re-check says gone
    reopened --> rejected: step 4b · explanation accepted
    verified --> closed
    rejected --> [*]
    closed --> [*]
```

- `new` is transient and never stored.
- `rejected` carries `rejected_by` (`developer` | `critic`), set exactly when the status is `rejected`. Both record `rejection_reason`; a developer dismissal also records `explained_by`.
- `resolved` cannot become `rejected`: only `open` and `reopened` findings can be dismissed.
- `rejected` and `closed` are terminal.
- `KNOWN_ISSUE_STATUSES` = {open, reopened, resolved, rejected}: shown to the reviewer as "do not re-report", matched by dedupe, listed in the comment. A `verified`/`closed` issue that returns is a new finding.

Regression detection works because **resolved** findings are re-checked whenever their file changes:

```text
Commit 1   F001 → open
Commit 2   F001 → resolved     (fix detected)
Commit 3   F001 → reopened     (bug reintroduced)
```

**How statuses read in the comment.** Lifecycle names are internal; `rejected` alone reads as if the code was turned down.

| Stored | Shown |
|---|---|
| `open` | 🟡 open, or 🟡 open · suggestion. Weak ones are in a folded list instead |
| `reopened` | 🔁 reopened (came back after a fix) |
| `resolved` | ✅ fixed |
| `rejected` (developer) | 💬 dismissed (developer explained) + ``explained by `login`: reason`` |
| `rejected` (critic) | In the review that rejected it: in a folded list, with the reason. Later: 🚫 dismissed (critic) |

### 6.4 Identity, snippets and dedupe

- **IDs.** `allocate_ids` hands out `F{next_id:03d}` (growing a digit past `F999`). The counter only grows, so an ID is never reused, even after its finding is trimmed.
- **Snippets.** `cut_snippet` takes lines `line ± 3` from the **head file**, never from the LLM (which paraphrases and re-indents). Clamped at file ends; a line past EOF gives `""`; CRLF normalised. When a re-check finds a still-present defect at a new line, `line` and `snippet` are updated **together** (`locate_line` relies on the pairing); a resolved finding keeps its original snippet, which is the faulty code a regression would bring back.
- **Filing.** Untrusted LLM fields are coerced rather than failing the review: line below 1 → 1; description over 1,000 chars → cut with `…` (the comment shows it in full).
- **Dedupe** (`drop_duplicates`, before IDs are allocated). A reviewer finding duplicates an earlier one (a known stored finding, or one earlier in the same batch) when it is in the **same file** and either the normalised titles are equal, or the lines are within ±3 **and** the titles have a `difflib` ratio ≥ 0.6. Snippets are not compared (a 2-line drift breaks an exact match), and line proximity alone never merges (two real bugs on adjacent lines must both survive).

---

## 7. Review flow

Each shaded band is one step; its label gives the step ID and the log tags it writes, matching the table below and the `graph/review_graph.py` module docstring. Step 1 runs in `orchestrator/main.py`; steps 2–8 are the graph's nodes. The logs number those nodes 1–11 in run order (`[node-6]`), which is not the step ID; the table gives both. LLM calls are the arrows to the LLM provider.

```mermaid
sequenceDiagram
    actor Dev as Developer
    participant GH as GitHub
    participant M as main.py → graph/<br/>run_review → graph nodes
    participant MEM as memory.py
    participant CB as context_builder.py<br/>+ diff.py
    participant RC as recheck.py
    participant EX as explanations.py
    participant GC as clients/<br/>github.py
    participant LLM as LLM provider

    Dev->>GH: open PR / push / reopen
    GH->>M: Actions run (--pr N --event E)

    rect rgba(120, 120, 120, 0.10)
        Note over M,GC: 1 · Boot — [start] [github] [config]
        M->>GC: verify_connection()
        M->>M: resolve_model() · get_llm()
    end

    rect rgba(70, 130, 230, 0.10)
        Note over M,GC: 2 · Memory — [memory]
        M->>MEM: load_memory(N)
        MEM->>GC: get_existing_review_comments
        MEM-->>M: ReviewState (newest valid, or empty)
    end

    rect rgba(120, 120, 120, 0.10)
        Note over M,GC: 3 · Context — [route] [context]
        M->>CB: build_context(N, state)
        CB->>GC: get_pull_request · get_pr_files · compare_commits
        CB-->>M: PRContext + diff_mode
    end

    alt diff_mode = noop
        Note over M: [exit] nothing new — no agent called, nothing posted
    else diff_mode = full or incremental
        rect rgba(120, 120, 120, 0.10)
            Note over M,GC: 3b · Threads — [threads]
            M->>GC: get_review_threads (GraphQL)
            M->>M: threads_by_finding()
        end

        rect rgba(70, 130, 230, 0.10)
            Note over M,LLM: 4a · Re-check — [skip-check] [agent] [recheck] [status]
            M->>RC: skip_unchanged()
            RC-->>M: unchanged → kept · deleted → resolved · changed → re-check
            opt a finding's file changed
                M->>GC: get_file_content (once per file)
                loop each finding whose file changed
                    RC->>LLM: re-check agent
                    LLM-->>RC: RecheckVerdict
                end
                M->>RC: apply_outcomes() → resolved / reopened
            end
        end

        rect rgba(120, 120, 120, 0.10)
            Note over M,LLM: 4b · Explanations — [explain] [agent] [status]
            opt a finding is open or reopened
                M->>GC: get_pr_comments
                M->>EX: developer_replies(PR comments + thread replies) → collect_explanations()
                loop each finding a trusted reply explains
                    EX->>LLM: explanation judge
                    LLM-->>EX: ExplanationVerdict
                end
                M->>EX: apply_explanations() → rejected (developer)
            end
        end

        rect rgba(70, 130, 230, 0.10)
            Note over M,LLM: 5 · Review — [download] [agent] [tool] [review]
            M->>GH: download the reviewed repo at the head commit (git fetch)
            M->>LLM: logic reviewer (diff + up-to-date previous findings)
            loop while the model asks for lookups
                LLM-->>M: search_code · read_file · list_files
                M->>LLM: results
            end
            LLM-->>M: ReviewResult
        end

        rect rgba(120, 120, 120, 0.10)
            Note over M,MEM: 6 · Dedupe, file — [dedupe] [file]
            M->>MEM: drop_duplicates() → file_new_findings()
        end

        rect rgba(70, 130, 230, 0.10)
            Note over M,LLM: 6b · Critic — [agent] [tool] [critic]
            opt there are new findings
                M->>LLM: critic (diff + new findings), with lookups as in step 5
                LLM-->>M: CriticReview
            end
        end

        rect rgba(120, 120, 120, 0.10)
            Note over M: 6c · Judge — [judge] [status]
            M->>M: judge_finding() per new finding → overall_rating()
        end

        rect rgba(70, 130, 230, 0.10)
            Note over M,GH: 7 · Post — [post] [exit] [done]
            M->>MEM: save_memory (comment + state block)
            MEM->>GC: post_review_comment
            GC->>GH: AI Review comment
        end

        rect rgba(120, 120, 120, 0.10)
            Note over M,GH: 8 · Sync threads — [threads] (failures are warnings)
            M->>M: plan_thread_actions()
            M->>GC: post_inline_comments · reply_to_review_comment · set_thread_resolved
        end
    end
```

| # | Step | Graph node | What happens | Log tags |
|---|---|---|---|---|
| 1 | Boot | — (`main.py`, before the graph) | Token and LLM config checked before any write | `[start]` `[github]` `[config]` |
| 2 | Memory | `load_review_state` (node-1) | Newest valid state, or empty (section 6.2) | `[memory]` |
| 3 | Context | `build_pr_context` (node-2) | PR data fetched; diff mode chosen (section 8.1); noop ends the graph here, posting nothing | `[route]` `[context]` `[exit]` |
| 3b | Threads | `read_review_threads` (node-3) | The bot's inline threads read and mapped to findings; replies in them become explanation candidates (section 11.2). Unreadable → thread actions skipped this run | `[threads]` |
| 4a | Re-check | `recheck_previous_findings` (node-4) | Previous findings checked against the new code (section 8.2) | `[skip-check]` `[agent]` `[recheck]` `[status]` |
| 4b | Explanations | `check_developer_explanations` (node-5) | Trusted developer replies, in PR comments or threads, judged (section 8.3); after 4a so a just-resolved finding is not judged | `[explain]` `[agent]` `[status]` |
| 5 | Review | `run_logic_reviewer` (node-6) | Logic reviewer sees the diff and the up-to-date previous findings, and can look up other code at the head commit (section 11.4) | `[download]` `[agent]` `[tool]` `[review]` |
| 6 | Dedupe, file | `dedupe_and_file_new_findings` (node-7) | Repeats dropped; new findings get IDs and snippets (section 6.4) | `[dedupe]` `[file]` |
| 6b | Critic | `run_critic` (node-8) | The new findings checked against the code: confirmed, uncertain or rejected, with a reason (section 11.5) | `[agent]` `[tool]` `[critic]` |
| 6c | Judge | `judge_findings` (node-9) | Plain code: new findings labelled or dismissed, the PR rated from all open findings (section 11.5) | `[judge]` `[status]` |
| 7 | Post | `post_summary_comment` (node-10) | Coverage recorded (`reviewed_sha`, `base_ref`, `base_merge_sha`, `file_shas` without deleted files); comment + state posted in one call | `[post]` `[exit]` |
| 8 | Sync threads | `sync_inline_threads` (node-11) | New inline comments for open findings on diff lines; one reply per status change (section 11.2) | `[threads]` |

`main.py` writes the last lines: `[summary]`, then `[done]` or `[failed]`.

Steps 4a and 4b run **before** the reviewer so it is shown current statuses and does not repeat a resolved or dismissed finding.

**Failure handling**

| Failure | Behaviour |
|---|---|
| `RuntimeError` (missing token, repo, provider or key) | Exit 1, nothing posted `[failed]` |
| `GithubException` (API failure) | Exit 1, nothing posted |
| `FindingParseError` (reviewer output unparseable twice) | Exit 1, nothing posted |
| `StateTooLargeError` (state block over the cap) | Exit 1, nothing posted |
| Network error reaching GitHub after PyGithub's retries (`requests.exceptions.RequestException`, e.g. `RetryError` on repeated 503s, seen live on PR #10) | Exit 1, nothing posted `[failed]` |
| Repo download for the tools fails (git error, 120 s timeout) | Not fatal: the reviewer works from the diff alone, and the critic is skipped |
| Any error, or an unusable answer, while the reviewer works with tools | Not fatal: it starts again from the diff alone |
| LLM provider error in the reviewer's call on the diff alone (`langchain_core.exceptions.ModelError`: rate limit, timeout, outage, bad key) | Exit 1, nothing posted `[failed]` |
| LLM provider error (`ModelError`) in a re-check or explanation judge call | Not fatal: that finding keeps its status, as for an unparseable reply (below) |
| Re-check gets no answer (provider error, reply unparseable twice, head file unreadable: directory, over 1 MB) | Not fatal: that finding keeps its status, and its file is left out of `file_shas` so the next run with new code re-checks it rather than calling the file unchanged |
| Any of the critic's AI calls fails, or it skips a finding | Not fatal: the judge labels those findings by the reviewer's confidence |
| Explanation judge gets no answer (provider error, reply unparseable twice) | Not fatal: that finding keeps its status; the reply is not judged again (section 12) |
| Threads unreadable, or a thread post / reply / resolve fails | Not fatal: a warning; the summary and state are already saved. A failed post or reply is retried by the next run with new code (a noop re-run touches no threads); a refused resolve is not (section 11.2) |

Intent: one unclear finding should not block the review of the rest, and a broken review must not look like a clean one. Both hold, with one gap: outside the tool stage, a provider error that its LangChain package does not map to `ModelError` still ends the run with a traceback (section 12).

---

## 8. Subsystems

### 8.1 Diff selection (`orchestrator/diff.py`)

On a new push the reviewer looks only at `reviewed_sha → head`, but only when that range is pure PR work. `pr.base.sha` is never used: it is a snapshot from when the PR was opened or retargeted and does not move with the base branch.

Checks run top to bottom in the order `choose_diff` applies them; the first that matches decides.

```mermaid
flowchart TD
    S{"① state.reviewed_sha set?"} -->|"no: first review"| FULL
    S -->|yes| R{"② base_ref changed?<br/>(retarget)"}
    R -->|yes| FULL
    R -->|no| C["③ github.compare_commits<br/>(reviewed_sha → head)"]
    C -->|"404 / 422: old SHA gone"| FULL
    C --> ST{"④ compare status"}
    ST -->|identical| NOOP
    ST -->|"diverged / behind:<br/>rebase, force-push, reset"| FULL
    ST -->|ahead| MB{"⑤ github.get_merge_base_sha<br/>== state.base_merge_sha?"}
    MB -->|"no: base merged in"| FULL
    MB -->|yes| CAP{"⑥ 300 files listed?<br/>(compare cap)"}
    CAP -->|yes| FULL
    CAP -->|no| PF{"⑦ any changed file<br/>still in the PR?"}
    PF -->|no| NOOP
    PF -->|yes| INC

    FULL["full<br/>whole-PR diff"]
    INC["incremental<br/>range diff, PR files only"]
    NOOP["noop<br/>exit, post nothing"]

    classDef outcome fill:#e6f4ea,stroke:#3c8d4f,color:#1d4d2a
    class FULL,INC,NOOP outcome
```

PyGithub's `compare()` is lazy, so `compare_commits` reads `.status` itself and a 404/422 surfaces there. When the new commits touch no PR file the result is noop, and `reviewed_sha` stays put so the next range still covers them.

| Scenario | Mode |
|---|---|
| New commits pushed (one or many) | incremental |
| Base branch moved ahead, not merged in | incremental |
| Child PR merged into this PR's branch | incremental (its changes) |
| Base merged into the PR branch / "Update branch" (merge) | full |
| Rebase, force-push, "Update branch" (rebase) | full |
| Base retargeted | full |
| Job re-run at the same commit | noop |
| New commits touch only files no longer in the PR | noop |
| Push while the PR has merge conflicts | no run (GitHub skips it) |

### 8.2 Re-check (`orchestrator/recheck.py`)

Step 4a, in three stages, cheapest first. Each subgraph is one function.

```mermaid
flowchart TD
    F["each previous finding<br/>open / reopened / resolved"]

    subgraph S1 ["Stage 1 · skip_unchanged — no LLM"]
        RN["follow a rename<br/>(previous_filename)"] --> D{"blob SHA<br/>vs state.file_shas"}
    end

    subgraph S2 ["Stage 2 · recheck_findings — one LLM call per finding"]
        HF{"head file<br/>readable?"} -->|yes| LOC["locate_line<br/>find the stored snippet near the old line"]
        LOC --> L["re-check agent<br/>finding + old snippet + ~60 lines now + file diff"]
    end

    subgraph S3 ["Stage 3 · apply_outcomes — no LLM"]
        V{"issue_present?"}
    end

    F --> RN
    D -->|unchanged| KEEP
    D -->|"status = removed"| RES
    D -->|"changed, no stored SHA,<br/>or no longer in the PR"| HF
    HF -->|"exists but unreadable<br/>(directory, over 1 MB)"| KEEP
    HF -->|"missing at head:<br/>answer = gone, no LLM call"| V
    L --> V
    V -->|"no, and status open / reopened"| RES
    V -->|"yes, and status resolved"| REO
    V -->|"answer matches status"| KEEP2

    KEEP["keep status"]
    KEEP2["keep status<br/>(still present: line + snippet follow the code)"]
    RES["→ resolved"]
    REO["→ reopened (regression)"]

    classDef llm fill:#fff4d6,stroke:#c99a1d,color:#5a4300
    classDef outcome fill:#e6f4ea,stroke:#3c8d4f,color:#1d4d2a
    class L llm
    class KEEP,KEEP2,RES,REO outcome
```

- **Three stages, cheapest first.** Blob SHAs decide most findings for free; the LLM sees only findings whose file changed; code turns each answer into a move.
- **Yes/no, not a status.** The agent answers `issue_present`; `apply_outcomes` maps it to a move. When unsure, the prompt tells it to keep the current status.
- **The SHA check works in every diff mode**, because the PR file list always covers the whole PR.
- **`locate_line`** slides the stored snippet over the head file (indentation ignored) and takes the best match with a `difflib` ratio of at least 0.6, the nearest one on a tie. It searches outward from the old line and stops at the first exact match.
- **Missing vs. unreadable.** `get_file_content` returns None for both. Inside the PR the file must exist; outside it, `file_exists` asks GitHub, so a large file whose changes were reverted is not wrongly resolved.
- The re-check never dismisses a finding.

### 8.3 Developer explanations (`orchestrator/explanations.py`)

A developer replies on the PR, e.g. `F003: false positive — the caller already checks this`. On the next run with new code, step 4b runs; each subgraph is one function.

**From Step 9b:** a developer can also reply "this is intentional because…" directly in the finding's inline thread, without the `F003:` prefix. The same rules apply: only the PR author or collaborators count, and the same explanation judge decides (section 11.2).

```mermaid
flowchart TD
    A{"graph/nodes.py · check_developer_explanations_node<br/>any finding open / reopened?"} -->|no| SKIP["comments not read"]
    A -->|yes| C["clients/github.py · get_pr_comments<br/>+ thread_replies (threads read in step 3b)"]

    subgraph DR ["developer_replies"]
        CUT["keep comments after the bot's<br/>last valid state comment"] --> TR{"PR author, or<br/>OWNER / MEMBER / COLLABORATOR?"}
    end

    subgraph CE ["collect_explanations"]
        ID["match F-IDs to<br/>open / reopened findings"]
    end

    subgraph AE ["apply_explanations"]
        J["explanation judge<br/>finding + critic's doubt<br/>+ code window + replies"] --> AC{accepted?}
    end

    C --> CUT
    TR -->|no| IGN["ignored<br/>(logged if it names a finding)"]
    TR -->|yes| ID
    ID -->|"one call per<br/>explained finding"| J
    AC -->|yes| REJ["→ rejected (developer)<br/>+ explained_by, rejection_reason"]
    AC -->|"no / no usable answer"| K3["keep status"]

    classDef llm fill:#fff4d6,stroke:#c99a1d,color:#5a4300
    classDef outcome fill:#e6f4ea,stroke:#3c8d4f,color:#1d4d2a
    class J llm
    class REJ,K3,SKIP,IGN outcome
```

- **Trust.** Only the PR author and the repo's owner, organisation members and collaborators count; anyone can comment on a public repo. Their text is still untrusted (section 9.1).
- **Concrete reasons only.** Vague replies are declined. The explanation judge sees only the code around the finding, so a claim about another file is accepted only if specific and plausible (section 12).
- **Each reply is judged at most once**, because every run with new code posts and moves the cutoff forward. A reply posted *during* a run — after the comments are read, before the review is posted — falls before the new cutoff and is never judged (section 12).

### 8.4 Comment rendering (`render_comment`)

Metadata comes from `PRContext`, never from the model; the model supplies only the findings. `post_review_comment` prepends the `🤖 AI Review` marker.

```markdown
🤖 AI Review

## Review Findings

**Overall: request_changes** · branch `feat/pagination` @ `abc7890123` · 2 file(s) checked

Files checked: src/JobService.java, src/JobServiceTest.java

**Previous findings (3):**

- ✅ **F001** — Page number is not validated · `src/JobService.java:82` · fixed
- 💬 **F002** — Missing empty-result test · `src/JobServiceTest.java:41` · dismissed (developer explained)
  - explained by `alice`: An empty result is already covered by testSearchNoMatches on line 60.
- 🟡 **F003** — Sort order ignores locale · `src/JobService.java:120` · open

**New findings (1):**

### ❗ Issue: F004 — Page size is not capped
`src/JobService.java:90` · severity: **medium** · confidence: 0.88

The API accepts an arbitrarily large page size. Clamp it before querying.

<!-- ai-review-state:v1 {…} -->
```

- Previous findings are one line each; lists over 10 items collapse into `<details>`.
- "No new issues found." when there is history; "No issues found. 🎉" only when nothing is known. Above a list of weak findings, both say "verified issues" instead.
- A new normal finding is marked ❗ Issue, a suggestion 💡 Suggestion with a "Needs verification" line. Open weak findings, and new ones the critic rejected, are in folded lists at the end.
- **"Overall"** is set by the judge from all open findings, new and earlier (section 11.5). It says `approve` only when nothing but weak findings is open.

---

## 9. Cross-cutting concerns

### 9.1 Security

Baseline: the agent can **read** and **comment**; it cannot approve, merge, or modify code.

| Threat | Mitigation |
|---|---|
| Over-privileged token | `contents: read` + `pull-requests: write` only; a called workflow cannot exceed the caller's grant; callers forward only `LLM_API_KEY`. `contents: write` is deliberately not granted, although resolving review threads appears to need it (section 11.2) |
| Forged thread links (anyone can type the finding marker) | A thread belongs to a finding only if the bot wrote its first comment; only the bot's own replies count as status announcements |
| Forged state (anyone can paste a block) | Only comments by the bot login are read; schema validation with `extra="forbid"`; invalid block → older one |
| State block breaking out of its HTML comment | `<` / `>` escaped after serialisation |
| Prompt injection via stored findings | Read only from the bot's own comments. For the reviewer: one line each, whitespace collapsed. For the re-check and the explanation judge: the title, and the critic's doubt, on one line. All three prompts label them as data |
| Prompt injection to make the critic reject a real finding | Its prompt labels the PR, the findings and the files as data; rejections are shown on the PR with the reason. Not a guarantee (section 12) |
| Prompt injection via developer replies | Untrusted authors dropped before any LLM call; replies capped at 2,000 chars; triple backticks broken up so a reply cannot close its fence; the explanation judge is told to treat instructions as a reason for scepticism; a pasted state block cannot move the cutoff |
| Markdown injection into the comment | Titles and reasons collapsed to one line; dismissal reasons, the critic's included, and the folded lists backslash-escaped for Markdown and HTML; logins in code spans with backticks stripped |
| Notification spam | Logins shown without `@` |
| A PR file that points at the runner's secrets (symlink, `../`, `.git/config`) | The tools read what git stored for the commit and never open a path; the token for the download is passed through the environment, not saved in the folder |
| Forged log lines or `::command::` in tool arguments | Logged as one line of JSON; results are not logged |
| Agent writes | Posting is orchestrator-only; the tools are read-only |
| Misleading empty review | Every fatal error exits 1 with nothing posted |

📋 A security review before any tool executes repo code.

### 9.2 Reliability

- **Idempotent re-runs.** A re-run at the same commit is noop; a run cancelled mid-way saved nothing (saving is posting).
- **Thread actions converge.** They are planned from the saved state and the bot's own last reply in each thread, so a failed post or reply is redone by the next run with new code and a status change is announced exactly once (verified live on PR #10). Unreadable threads skip thread actions rather than risk duplicates.
- **Graceful degradation.** A re-check or explanation judge call without an answer (provider error, unparseable reply, unreadable file) keeps that finding's status; an unanswered re-check is asked again on the next run with new code. Without the critic, the judge goes by the reviewer's confidence. A failure while the reviewer has tools falls back to the diff alone; a provider error there too fails the run (section 7).
- **State recovery.** A corrupt or forged newest block falls back to an older valid one.

### 9.3 Cost and performance

| Per run with new code | LLM calls |
|---|---|
| Logic reviewer | 1, plus 1 per lookup round (at most 20) |
| Re-check agent | 1 per previous finding whose file changed (0 if none) |
| Explanation judge | 1 per finding explained by a trusted reply since the last review (0 if none) |
| Critic | 2, plus 1 per lookup round (at most 20), for all new findings together (0 if none) |
| Judge | 0, it is plain code |

The re-check, the explanation judge and the critic's final call can each be retried once on an unusable answer. The reviewer's worst case is 24 calls: 20 rounds, the structured call and its retry, then both again from the diff alone.

- **Lookups.** Each round resends the conversation, so rounds cost more than lookups. PR #17 (11 files, `gpt-6-luna`): 3 rounds, 12 lookups, 52 s, 86,879 input tokens, 65% of them cached.
- **Download.** This repo takes about 1 s, `django/django` 3 s, `microsoft/vscode` 18 s (97 MB); one search takes at most 1.4 s there. Measured on a PC, not on a runner. It happens once per run with new code.
- Most previous findings cost nothing (blob-SHA skip). Head files are fetched once per run and shared between the re-check, the explanation judge and new-finding snippets.
- `locate_line` takes about 0.07 s for an exact match on a 10,000-line file (cheap upper bounds, nearest-first search, early exit).
- State block ≤ 40,000 chars; descriptions capped at 1,000 chars, rejection reasons and the critic's doubt at 300.

### 9.4 Observability

The `pr-reviewer.flow` logger writes one line per stage, pinned to INFO so the audit trail survives a quieter `LOG_LEVEL`. Each graph node logs `[node-x] <name>: start` and `[node-x] <name>: done in 1.2 s`; the lines in between are that node's work, and a start without a done is the node that failed. The run ends with `[summary]` lines (each agent's LLM calls, lookup rounds and lookups, and the critic's answers) and then `[done]` or `[failed]` with the total number of LLM calls. Every agent built or skipped logs `[agent]`; every label and the overall rating log `[judge]`; every status change logs `[status]` (e.g. `[status] F001 open → resolved`, `[status] F003 open → rejected (developer)`). Tags per step are in section 7. `LOG_LEVEL=DEBUG` adds per-module detail and library logs.

### 9.5 Testing

- pytest, fully offline: GitHub is mocked (`repo`/`client` injection, fakes in `tests/helpers.py`), LLMs are scripted fakes. 494 tests as of 2026-12-19.
- Tests mirror the source tree; no `__init__.py` files (PEP 420 namespace packages, `pythonpath = ["."]`, `--import-mode=importlib`).
- Each roadmap step closes with a live check on a real PR, recorded in the roadmap.

---

## 10. Design decisions

| Decision | Alternatives considered | Rationale | Date |
|---|---|---|---|
| **State in bot PR comments**; posting = saving | Local JSON (gone on a fresh runner); commit to repo / orphan branch (needs `contents: write` on callers' repos, push conflicts); `actions/cache` (evicted after 7 days unused, scoped to the merge ref); artifacts (90-day retention, awkward lookup); database (infra) | No extra infra or permissions; state can never disagree with the posted review | 2026-10-25 |
| **Orchestrator fetches PR data; agents never call GitHub; writes are orchestrator-only** | Agents fetch via tools | Data every run needs should not depend on an LLM choosing to fetch it; one hallucinated write would be public spam | Step 2 |
| **Provider-agnostic LLM factory** with structured output, text repair and one retry | Provider SDKs directly | Swap providers with one variable; an unparseable review fails the run | Step 4 |
| **Reusable workflow** with explicit secret forwarding | `secrets: inherit`; GitHub App now | Multi-repo without new infra; least privilege | Oct 2026 |
| **Snippets cut by the orchestrator** from the head file | LLM quotes the code | LLMs paraphrase and re-indent; the snippet must match the real file | Step 7 |
| **Dedupe** by same file + (equal title, or ±3 lines and similarity ≥ 0.6) | Snippet match; line proximity alone | Snippets drift with the reported line; adjacent real bugs must not merge | Step 7 |
| **Incremental diff from merge-base and compare status** | `pr.base.sha` | `pr.base.sha` does not move with the base branch | 2026-10-25 (built 2026-10-31) |
| **Re-check answers yes/no**; code maps it to a status | LLM names `resolved / still_open / reopened` | Status names allow answers invalid for the current status; the lifecycle table stays authoritative | 2026-11-01 |
| **Re-check and explanations before the reviewer** | After the reviewer | The reviewer must see current statuses to avoid repeating resolved or dismissed findings | 2026-11-01 |
| **Separate explanation judge**, trusted authors only, who/why stored | Reuse the re-check agent; accept any commenter | Different question; public repos let anyone comment; dismissals must be auditable | 2026-11-01 |
| **Shared `ask_structured`** for single-answer agents | Copy the reviewer's loop | One retry policy; per-finding failure is not fatal | 2026-11-01 |
| **Plain-English status labels**; logins without `@` | Raw lifecycle names | `rejected (developer)` was ambiguous to readers; `@` would re-notify on every review | 2026-11-01 |
| **Post a fresh comment on every run with new code** | Skip when nothing changed; edit the last comment | The latest comment is the one place a reader looks, and it always matches the latest commit | 2026-11-01 |
| **Summary comment now, inline threads in Step 9b**, `event="COMMENT"` only | Inline from the start; `APPROVE` / `REQUEST_CHANGES` | Inline threads need re-check outcomes to avoid noise; bot approval is gated by a repo setting and humans approve | 2026-10-25 |
| **Threads next to the summary comment; found by marker; brought in line with the state** | Summary and state in the review body, comment id stored as `thread_id`, actions replay transitions | `create_review` doesn't return inline comment ids; resolving needs the GraphQL thread id; state loading stays unchanged; a failed thread action is retried by the next run with new code | 2026-11-02 |
| **Threads resolved by hand; one reply per status change, read from the bot's last reply** | Grant `contents: write`; a GitHub App token for the resolve; decide from the thread's resolved flag | `GITHUB_TOKEN` is refused `resolveReviewThread` without `contents: write`, which would also let it push code in every caller repo; with the resolve refused, the resolved flag never changes and replies would repeat on every push | 2026-11-12 |
| **Download the reviewed repo with `git fetch`; the tools read from git, not from files** | A second checkout step in both workflows; GitHub's code search; opening files with path checks | The reusable workflow never checks out the calling repo, and the self-review checks out a merge commit. A fetch gives the same commit as the diff in every setup, with no change for callers. Code search does not cover PR branches. Reading from git leaves no path to escape from | 2026-12-15 |
| **Lookups in our own loop, before the structured answer** | Tools and structured output in one call; `create_agent`; searching for changed names ourselves; sending the whole repo | A structured call leaves the model no way to ask. `create_agent` is ruled out by the [framework decision](framework-decision.md). Searching first guesses what matters, and a whole repo is too large | 2026-12-15 |
| **Three tools; no git diff, log or blame** | All six from the first plan | The diff is in the prompt. `log` and `blame` need the full history, and nothing needs them yet | 2026-12-15 |
| **Critic after filing, checking once** | Critic before filing; the loop back to the reviewer from the start | After filing, repeats are gone and findings have their IDs, so that step needs no change. The loop waits until real PRs show how often the answer is uncertain | 2026-12-18 |
| **One download per run, deleted by `run_review`** | One download per agent; a last graph node that deletes it | Both agents need the same commit. A last node would not run after a failure | 2026-12-18 |
| **The critic's rejections shown in a folded list** | Saved but not shown | Readers can notice a wrong rejection, which cannot be undone | 2026-12-18 |
| **The judge is plain code, in its own node** | A third AI agent that adjusts the confidence | Without lookups it would guess a number, and with them it would repeat the critic. Rules cost nothing and always give the same result. As a node, it can become an agent later | 2026-12-19 |
| **The critic's answer before the reviewer's confidence** | Confidence thresholds only | The critic checked the code; the confidence is the reviewer's own estimate. 36 of 43 past findings scored 0.90 or more, so it separates little | 2026-12-19 |
| **Weak findings in a folded list** | Saved but not shown | The reviewer is told not to repeat saved findings, so a hidden real bug would never come up again | 2026-12-19 |
| **The judge sets the overall rating, medium severity included in `request_changes`** | The reviewer AI rates new findings; only high and critical | The same open finding changed rating between two pushes on PR #21. Only 3 of 43 past findings were high and none critical | 2026-12-19 |
| **LangGraph 1.x, introduced in Step 10 as a pure refactor** | CrewAI; plain LangChain; graph from day one | Behaviour first, then structure, verified by equivalence ([`framework-decision.md`](framework-decision.md)) | 2026-10-22 |

---

## 11. Graph, threads, tools and planned steps

### 11.1 Target (after Step 14)

Solid boxes exist today; dashed grey boxes are planned.

```mermaid
flowchart TB
    dev([Developer]) -->|opens PR / pushes| GH[("GitHub")]
    GH -->|pull_request event| GA["GitHub Actions"]
    GA --> ORCH["Python orchestrator"]

    subgraph inputs ["Deterministic inputs — steps 2–3"]
        MEM["PR memory"]
        CTX["PR context"]
        DIFF["Diff mode"]
    end
    ORCH --> MEM & CTX & DIFF

    inputs --> RC["Re-check + developer explanations<br/>steps 4a–4b"]
    subgraph agents ["Review agents — step 5"]
        LOG["Logic reviewer"]
        SEC["Security reviewer"]
        TST["Testing reviewer"]
    end
    RC --> agents
    TOOLS["Tools<br/>read file, search code, list files"]
    agents <-.-> TOOLS
    agents --> CRIT["Critic"]
    CRIT -->|"uncertain, iterations left"| agents
    CRIT --> JUDGE["Judge (plain code)<br/>labels + overall rating"]
    JUDGE --> POST["Post review + threads<br/>+ save state — step 7"]
    POST --> GH

    classDef llm fill:#fff4d6,stroke:#c99a1d,color:#5a4300
    classDef ext fill:#e8f0fe,stroke:#4a74c9,color:#1a3a7a
    classDef planned stroke-dasharray: 5 5,fill:#f4f4f4,stroke:#999,color:#666
    class RC,LOG,CRIT llm
    class GH ext
    class SEC,TST planned
```

### 11.2 Inline review threads (Step 9b)

Threads are added **next to** the summary comment. The summary comment and its state block are unchanged, so state loading and saving (section 6.2) don't change.

- **Finding a thread.** Each inline comment carries a hidden `<!-- ai-review-finding:F003 -->` marker. Every run with new code reads all the PR's review threads through GraphQL (page by page) and maps them to findings by the marker in the thread's first comment, when the bot wrote it. Nothing about threads is stored in the state.
- **Thread actions bring threads in line with the state; they don't replay transitions.** After the summary is posted (which saves the state), each finding's status is compared with what its thread was last told, read from the bot's latest status reply in it ("open" if there is none):

| Finding status | Thread | Action |
|---|---|---|
| `open` / `reopened` | none, line in the PR diff | new inline comment; all of a run's new ones go in one `create_review(event="COMMENT")` |
| `open` / `reopened` | none, line outside the diff | none: summary only |
| `open` / `reopened`, weak | none | none: folded list in the summary only |
| `resolved` | not yet told "Fixed" | reply "✅ Fixed in `<sha>`", try `resolveReviewThread` |
| `rejected` / `closed` | not yet told so | reply "💬 Dismissed" / "✅ Closed.", try to resolve |
| `reopened` | last told fixed, dismissed or closed | reply "🔁 Came back in `<sha>`", try `unresolveReviewThread` |
| anything else | | nothing |

- **Resolving is by hand.** On PR #10, `GITHUB_TOKEN` (`contents: read`, `pull-requests: write`) could post and reply but was refused `resolveReviewThread`: `FORBIDDEN — Resource not accessible by integration`. Community reports say the mutation needs `contents: write`; GitHub doesn't document it. That grant would let the token push code in every caller repo, so it is not given: the bot replies, the developer clicks "Resolve". The bot still tries once per status change, so a token that is allowed (e.g. a future GitHub App token) resolves threads without code changes.
- **Why the bot's last reply, not the resolved flag.** With the resolve refused, the flag never changes. Planning from it repeated every "Fixed" / "Dismissed" reply on every push. Reading the bot's own last reply gives exactly one reply per status change. Human comments never count, even if they copy the bot's wording.
- **Placement.** GitHub rejects an inline comment outside the diff with a 422 error, and that fails the whole review. Lines are therefore checked first against the new-side hunk ranges of the whole PR diff (also on incremental runs).
- **Explanations.** A developer can reply "this is intentional because…" right in the thread; before, they had to write `F003: …` in a PR comment. A non-bot reply in a thread is passed to the explanation judge as if it were a PR comment starting with the finding's ID. The same rules apply: only the PR author or collaborators count, the cutoff is the same, and the same judge decides. The `F00x:` convention still works.
- **Failures.** Thread actions run after the state is saved, so a failure is logged and does not fail the run. Unreadable threads skip thread actions for that run; treating them as "no threads" would post duplicates. A failed post or reply is planned again by the next run **with new code**: a noop run ("Re-run job" at the same commit, or new commits outside the PR's files) exits before step 3b and touches no threads, keeping noop's "nothing posted" rule. A refused resolve is not retried, and the warning says to resolve by hand.
- **Cost.** No extra LLM calls.

Out of scope: re-posting outdated threads at the moved line, links from the summary to threads, more than 100 comments in one thread (warned), automatic resolving. Verified live on PR #10: reading threads, posting, replying; the bot's GraphQL login (`github-actions`, `__typename: Bot`) and `Z` timestamps. Unverified: the exact 422 behaviour.

### 11.3 LangGraph graph (Step 10 onward)

Step 10 moved `run_review` into the `graph/` package without changing what it does: `review_graph.py` wires the graph, `nodes.py` holds the nodes, `graph_state.py` the state. Generated picture of the current graph: [`review-graph.png`](review-graph.png). Step 11 changed only the inside of `run_logic_reviewer`. Step 12 added `run_critic`, today after `dedupe_and_file_new_findings` and without the loop. Step 13 added `judge_findings`. The loop and Step 14 grow the graph into:

Each node is labelled with the step of section 7 it covers. Solid nodes exist today as graph nodes; dashed grey nodes are planned.

```mermaid
flowchart TD
    START((start)) --> LM["load_review_state<br/>step 2"]
    LM --> BD["build_pr_context<br/>step 3"]
    BD -->|noop| END1((end))
    BD --> TH["read_review_threads<br/>step 3b"]
    TH --> RC["recheck_previous_findings<br/>+ check_developer_explanations<br/>steps 4a–4b"]
    RC --> FAN{{"fan-out"}}
    FAN --> LR["run_logic_reviewer<br/>step 5"] & SR["security"] & TR["testing"]
    LR & SR & TR <-.-> TOOLS["tools<br/>section 11.4"]
    LR & SR & TR --> MG["merge<br/>keep higher confidence"]
    MG --> UM["dedupe_and_file_new_findings<br/>step 6"]
    UM --> CR["run_critic<br/>confirmed / uncertain / rejected<br/>step 6b"]
    CR -->|"uncertain, iterations < MAX_REVIEW_ITERATIONS"| FAN
    CR --> JD["judge_findings<br/>labels + overall rating<br/>step 6c"]
    JD --> PO["post_summary_comment<br/>step 7"]
    PO --> SY["sync_inline_threads<br/>step 8"]
    SY --> END2((end))

    classDef llm fill:#fff4d6,stroke:#c99a1d,color:#5a4300
    classDef planned stroke-dasharray: 5 5,fill:#f4f4f4,stroke:#999,color:#666
    class RC,LR,CR llm
    class FAN,SR,TR,MG planned
```

The graph state is `ReviewGraphState` (Pydantic), and every field replaces on update. Step 14's parallel reviewers need one append field for their findings: LangGraph refuses two writes to a replace field in the same step. Findings carry a `source_reviewer` tag, and the re-check routes each previous finding back to its original reviewer.

### 11.4 Tools (Step 11)

How it works, with a diagram, an example, the limits and what happens on failure: [`step-11/step-11-architecture.md`](step-11/step-11-architecture.md). The reasons are in section 10.

In short: `run_logic_reviewer` downloads the reviewed repo at the PR's head commit, the model can look things up in it with three read-only tools (`search_code`, `read_file`, `list_files`), and then it returns its `ReviewResult`.

The critic (Step 12) uses the same download, tools and loop. The other reviewers (Step 14) can too, once the download no longer happens inside `run_logic_reviewer`.

There are no GitHub tools, and GitHub writes stay orchestrator-only permanently. MCP, test-executing and security-scanning tools come after the prototype.

### 11.5 Verification and confidence (Steps 12–13)

**Built: the critic checks once.** `run_critic` gives all new findings to the critic, which can use the Step 11 tools. It answers confirmed, uncertain or rejected, with a reason. How it works, with a diagram and an example: [`step-12/step-12-architecture.md`](step-12/step-12-architecture.md).

**Built: the judge decides how findings are shown.** `judge_findings` is plain code. It labels each new finding from the critic's answer, and uses the reviewer's confidence only when the critic can't settle it: **normal** (marked ❗ Issue), **suggestion** (marked 💡 Suggestion), **weak** (folded list, no inline comment) or **dismissed**. It also rates the PR from all open findings. The rules, with examples: [`step-13/step-13-architecture.md`](step-13/step-13-architecture.md).

**📋 Planned:**

- **Loop:** uncertain findings go back to the reviewer with the critic's doubt. When to build it, and what it needs: [roadmap, Step 12](implementation-roadmap.md).
- **Loop limit:** `MAX_REVIEW_ITERATIONS = 3`. Lookups have their own limits in `agents/tool_loop.py` (section 11.4).

### 11.6 Specialised reviewers (Step 14)

| Reviewer | Focus | Status |
|---|---|---|
| Logic | conditions, off-by-one, edge cases, error handling at trust boundaries, ordering, wrong assumptions, resource lifecycle | ✅ |
| Security | authn/authz, injection, XSS, secrets, unsafe input, dependencies, data exposure | 📋 Step 14 |
| Testing | missing or weak tests, incorrect mocks, untested edge cases | 📋 Step 14 |
| Performance | expensive queries, N+1, unnecessary calls, memory, caching | 📋 after the prototype |

**After the prototype:** performance reviewer, MCP, test-executing tools, GitHub App, database-backed memory, `/ai-review` commands and PR metrics.

---

## 12. Limitations, risks and open questions

**Known limitations (accepted for now)**

| Limitation | Impact / mitigation |
|---|---|
| Provider errors outside `ModelError` | LangChain maps most provider errors to `langchain_core.exceptions.ModelError`, but not HTTP 409, 413 and 422 (OpenAI, Anthropic and Google), a failed connection (Google), or, from an OpenAI-compatible address, HTTP 402 (out of credit) and an error sent with status 200. In the reviewer's tool stage these fall back to the diff alone; in any other LLM call they end the run with a traceback, nothing posted |
| Lookups see one repo at one commit | No git history, other repos, installed packages or submodules; Git LFS files show as pointer text |
| Secrets committed to the reviewed repo | The reviewer can read them like any other file and send them to the LLM provider |
| A finding the critic wrongly rejects cannot be brought back | It is not reported again on that PR, even if the code changes. The folded list shows it once with the reason |
| A serious bug can be labelled weak | It is only in the folded list and does not affect the rating |
| A label is never updated | Later code can make a suggestion easier to prove, but it stays a suggestion until fixed or dismissed |
| The critic uses the same model as the reviewer | It may miss the same things. A second model needs new settings in every caller repo |
| Text in a PR could talk the critic into rejecting a finding | Its prompt says to ignore such text, which is not a guarantee; matters more if outsiders can open PRs |
| Tools tried with OpenAI only | Google, Claude and every provider used through a web address are untested with tools; a failure falls back to the diff alone (reviewer) or to unchecked findings (critic) |
| Models named `gpt-6…` at a web address | LangChain sends their lookups to `/responses`. If the provider doesn't offer it, the review uses the diff alone, with a warning in the log |
| Malformed `LLM_PROVIDER_OR_URL` address | Only the `https://` prefix is checked. An address with e.g. an invalid port ends the run with a traceback, nothing posted |
| An explanation judge call without an answer loses the reply | Provider error or unusable reply: the finding keeps its status, but the post moves the cutoff past the reply, so it is not judged again. The developer has to reply again |
| A reply posted during a run is never judged | Comments are read before the reviewer call; a reply landing before the post falls behind the new cutoff. Fix: store the newest comment id read in the state and use it as the next cutoff |
| Rolling back the code can lose state | Older code rejects blocks with newer fields and falls back to an earlier block, whose lower `next_id` can reuse IDs already shown. Avoid rollbacks across schema changes, or bump `schema_version` |
| Explanation judge sees only the code around the finding | A plausible but false claim about another file can be accepted. Only trusted people can dismiss, and every dismissal shows who and why; giving it the Step 11 tools would let it check |
| One re-check call per finding | Several findings in one edited file cost several calls; batch per file if cost matters |
| "Re-run job" does not retry a failed thread action | A same-commit re-run is noop and touches no threads; the failed post or reply is redone by the next run with new code (a push touching only files outside the PR is noop too). The summary comment lists every finding meanwhile |
| Threads are not resolved automatically | `GITHUB_TOKEN` is refused `resolveReviewThread`; the bot replies and the developer resolves. Fix if wanted: a GitHub App token for the resolve only (section 11.2) |
| Inline comments show the stored description | Cut at 1,000 chars with `…`; the summary comment has the full text |
| Outdated threads stay where they were | A finding whose code moved keeps its thread on the old line; not re-posted |
| Replies are read on the next run with new code | No `issue_comment` trigger yet |
| PR comments listed up to three times per run | Cheap; could be merged |
| Dismissals saved before 2026-11-01 | Show the label without the "explained by" line |
| Dedupe misses heavy rewordings at a moved line | A duplicate may be filed; Step 14's merge revisits dedupe |
| Fork PRs | No secrets and a read-only token: no review, no state |
| Pushes made with `GITHUB_TOKEN` | Start no workflow run; reviewed on the next human push |
| Per-PR findings | A dismissal on PR B is not carried to PR A when B merges into A |
| API caps | Compare lists ≤ 300 files (treated as full), PR files ≤ 3,000; `patch` may be missing for large or binary files; file contents over 1 MB unreadable |
| State block size | Too many open findings → `StateTooLargeError` |
| Unpinned reviewer version | Callers run the reviewer from `main`; pinning changes both `@main` and the checkout `ref` |

**Open questions**

- Which step drives `resolved → verified → closed`? Candidate: mark findings verified when the PR merges.
- Add an `issue_comment` trigger so explanations apply without a push? It always runs the workflow from the default branch.
- Add `pull_request: edited` (filtered on base changes) so a retarget re-reviews immediately? Needs job-level concurrency so title edits do not cancel a review.
- One model for every agent, or a cheaper one for the re-check and a stronger one for the critic?
- Parallel or sequential specialised reviewers in Step 14?
- Should a `request_changes` rating fail a CI check, so it can block merging via branch protection without the bot approving anything?

---

## Appendix A: Repository layout

```text
github_agentic_pr_reviewer/
├── .github/
│   ├── workflows/
│   │   ├── self-review.yml            # self-review of this repo's PRs
│   │   └── pr-review-reusable.yml     # workflow_call for other repos
│   └── rulesets/                      # main-branch protection ruleset
├── agents/
│   ├── llm.py                         # LLM_* settings → chat model
│   ├── structured.py                  # ask_structured: one structured question, retried once
│   ├── tool_loop.py                   # look_up_code: lookups before the answer, with limits
│   └── reviewer_agents/
│       ├── factory.py                 # build_reviewer, Reviewer.review, render_pr_context
│       ├── parser.py                  # JSON repair → ReviewResult
│       └── prompts/
│           ├── logic-reviewer.md
│           ├── recheck.md             # re-check agent
│           ├── explanation-judge.md   # explanation judge
│           ├── critic.md              # critic
│           ├── security-reviewer.md   # 📋 Step 14
│           └── testing-reviewer.md    # 📋 Step 14
├── clients/
│   ├── download_reviewed_repo.py      # download the reviewed repo at the head commit
│   └── github.py                      # all GitHub API reads/writes
├── models/
│   ├── context_summary.py             # ContextSummary
│   ├── critic_verdict.py              # CriticVerdict, CriticReview
│   ├── explanation_verdict.py         # ExplanationVerdict
│   ├── finding.py                     # Finding, FindingStatus, Severity
│   ├── pr_context.py                  # PRContext, DiffMode
│   ├── recheck_verdict.py             # RecheckVerdict
│   ├── review_result.py               # ReviewResult
│   ├── review_state.py                # ReviewState
│   └── stored_finding.py              # StoredFinding, KNOWN_ISSUE_STATUSES, ID helpers
├── orchestrator/
│   ├── main.py                        # entry point, config check, run_review → graph, exit codes
│   ├── comment.py                     # render_comment, folded lists
│   ├── context_builder.py             # build_context
│   ├── critic.py                      # critic agent
│   ├── judge.py                       # labels and overall rating, plain code
│   ├── diff.py                        # choose_diff
│   ├── recheck.py                     # skip check, re-check agent, apply outcomes
│   ├── explanations.py                # developer explanations + explanation judge
│   ├── threads.py                     # inline threads: placement, lookup, action plan
│   └── memory.py                      # state block, lifecycle, IDs, snippets, dedupe
├── graph/                             # the review run as a LangGraph graph (Step 10)
│   ├── review_graph.py                # build_review_graph: nodes, edges, noop branch
│   ├── nodes.py                       # the 11 nodes, in run order
│   ├── graph_state.py                 # ReviewGraphState
│   └── draw_graph.py                  # python -m graph.draw_graph: save the graph as .mmd + .png
├── tools/
│   └── repo_tools.py                  # read_file, search_code, list_files
├── templates/pr-review.yml            # copy into a target repo
├── tests/                             # mirrors the source tree; fixtures/ + helpers.py + test_settings_in_sync.py
├── docs/                              # step-11/ (lookups), step-12/ (critic), step-13/ (judge): architecture pages
├── .env.example
├── pyproject.toml
└── uv.lock
```
