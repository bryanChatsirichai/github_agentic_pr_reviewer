# Architecture after Step 11: the reviewer can look up code

Before Step 11 the AI reviewer saw only the PR's diff, so it missed bugs that a change causes in files the PR does not touch. Now it starts from the same diff and can look up other code in the repo before it answers.

```mermaid
flowchart TD
    DL["Download my-app at the PR's latest commit<br/>download_reviewed_repo.py"] --> AI["AI reads the diff<br/>and any lookup results"]
    AI --> Q{"AI decides:<br/>look something up?"}
    Q -->|yes| T["Our code runs the tools<br/>search_code · read_file · list_files"]
    T -->|results| AI
    Q -->|"no, or a limit is reached"| R["AI gives its review<br/>factory.py checks the answer"]

    classDef ai fill:#fff4d6,stroke:#c99a1d,color:#5a4300
    class AI,Q,R ai
```

All of this happens inside one graph node, `run_logic_reviewer`. Amber boxes use AI. `my-app` stands for the repo being reviewed.

## Two downloads

- **`github_agentic_pr_reviewer`** (this repo) is the program that does the reviewing.
- **`my-app`** is the repo being reviewed, where the PR was opened.

| | What | Who downloads it | When |
|---|---|---|---|
| 1 | `github_agentic_pr_reviewer`, to run it | The GitHub workflow (checkout step) | Before the graph starts |
| 2 | `my-app` at the PR's latest commit, to look things up in | `clients/download_reviewed_repo.py`, called by `run_logic_reviewer` | At the start of that node; never when there is nothing new to review |

When this repo reviews its own PRs, both downloads are of this repo. The second is still needed: the workflow checks out the PR merged into `main`, which can have different line numbers from the diff.

Since Step 12, the second download is kept until the run ends, because [the critic](../step-12/step-12-architecture.md) uses it too.

## Example

A PR changes `member_discount()` to return `15` instead of `0.15`. `checkout/total.py` is not in the PR, but it calculates `1 - member_discount(member)`.

```text
AI reads the diff            member_discount() now returns a percentage
AI asks                      search_code("member_discount")
our code answers             checkout/total.py:5: return cart.subtotal * (1 - member_discount(member))
AI gives its review          "Checkout still treats the discount as a fraction", on the changed line
```

From the diff alone, the reviewer approved this change.

The finding sits on the changed line, not in `checkout/total.py`, because GitHub accepts inline comments only inside the diff. The description names the file that breaks.

## Who does what

| Part | File | Job |
|---|---|---|
| Node | `graph/nodes.py` · `run_logic_reviewer_node` | Downloads the repo, builds the tools, runs the reviewer |
| Download | `clients/download_reviewed_repo.py` | Fetches the reviewed repo at the PR's head commit, without history |
| Tools | `tools/repo_tools.py` | Look things up in that commit |
| Loop | `agents/tool_loop.py` | Passes requests and results between the AI and the tools, and applies the limits. Lookups come first and the review last, because a call that demands the finished review leaves the AI no way to ask |
| Reviewer | `agents/reviewer_agents/factory.py` · `Reviewer` | Turns the AI's answer into a `ReviewResult`; falls back to the diff alone |

The AI decides whether to look something up and what. Our code decides where: always the downloaded commit.

## Tools

| Tool | Returns | At most |
|---|---|---|
| `search_code(text, path_pattern)` | Lines containing the exact text, as `path:line:code` | 50 matches |
| `read_file(path, start_line, line_count)` | Numbered lines of one file | 200 lines |
| `list_files(pattern)` | Matching file paths | 50 paths |

Each result is also cut at 10,000 characters. A cut result always says that something is missing.

In patterns, `*` also matches across folders, so `src/*.py` covers every `.py` file under `src`.

The tools see one repo at one commit. They cannot see git history, other repos, installed packages or submodules, and Git LFS files show as pointer text.

## Rounds, lookups and limits

- A **lookup** is one use of a tool.
- A **round** is one AI reply that asks for lookups. It can ask for several at once.

Every round sends the whole conversation again, so rounds cost more than lookups.

| Limit per review | Value |
|---|---|
| Rounds | 20 |
| Lookups, in total | 100 |
| Time | 60 minutes |

These are a safety stop, set high for the prototype. Choose lower values in `agents/tool_loop.py` from what the logs show.

## In the logs

The numbers of the first PR #17 run (11 changed files), in today's log format and shortened:

```text
[node-6] run_logic_reviewer: start
[download] 0c9aee7424 ready for lookups
[agent] calling reviewer_agent (logic-reviewer) on the full diff, 30932 chars, 3 tool(s)
[tool] {"read_file": {"path": "graph/nodes.py", "start_line": 160, "line_count": 80}}
...
[tool] 3 round(s), 12 lookup(s), 52 s, 86879 input tokens
[review] 1 finding(s)
[node-6] run_logic_reviewer: done in 53.4 s
...
[summary] logic-reviewer: 4 LLM calls (3 lookup rounds, 12 lookups)
```

Each `[tool]` line with a tool name is one lookup; the results are not logged. The `[summary]` line at the end of the run totals them.

## When something fails

| Failure | Result |
|---|---|
| The download fails | Review from the diff alone |
| Anything goes wrong while the AI has tools, including an unusable answer | Review again from the diff alone |
| The AI call on the diff alone fails | The run fails and posts nothing, as before Step 11 |
| A lookup is invalid (no such file, unknown tool) | The AI gets an error message and continues |

## Security

- The tools read what git stored for the commit and never open a path on disk. A symlink in a PR returns its own text, and `../` or `.git/config` do not exist, so a PR cannot use a file to reach the API keys on the runner.
- The GitHub token used for the download is not saved in the downloaded folder.
- The tools are read-only and never run the reviewed repo's code.
- A secret committed to the reviewed repo is not protected: the AI can read it like any other file.

Why it is built this way: [system design, section 10](../agentic-pr-review-system-design.v1.md#10-design-decisions). Status and open checks: [roadmap, Step 11](../implementation-roadmap.md).
