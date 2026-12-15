# Architecture after Step 11: the reviewer can look up code

Before Step 11 the AI reviewer saw only the PR's diff, so it missed bugs that a change causes in files the PR does not touch. Now it starts from the same diff and can look up other code in the repo before it answers.

![Review graph after Step 11, with the inside of run_logic_reviewer](step-11-architecture.png)

The graph has the same 9 nodes as in Step 10. Only `run_logic_reviewer` changed (green). Amber is the AI's decision. Blue happens before the graph starts.

## Two downloads

- **`github_agentic_pr_reviewer`** (this repo) is the program that does the reviewing.
- **`my-app`** stands for the repo being reviewed, where the PR was opened.

| | What | Who downloads it | When |
|---|---|---|---|
| 1 | `github_agentic_pr_reviewer`, to run it | The GitHub workflow (checkout step) | Before the graph starts |
| 2 | `my-app` at the PR's latest commit, to look things up in | `clients/download_reviewed_repo.py`, called by `run_logic_reviewer` | At the start of that node; never when there is nothing new to review |

When this repo reviews its own PRs, both downloads are of this repo. The second is still needed: the workflow checks out the PR merged into `main`, which can have different line numbers from the diff.

## Example

A PR changes `member_discount()` to return `15` instead of `0.15`. `checkout/total.py` is not in the PR, but it calculates `1 - member_discount(member)`.

```text
AI reads the diff            member_discount() now returns a percentage
AI asks                      search_code("member_discount")
our code answers             checkout/total.py:5: return cart.subtotal * (1 - member_discount(member))
AI gives its review          "Checkout still treats the discount as a fraction", on the changed line
```

From the diff alone, the reviewer approved this change.

## Who does what

| Part | File | Job |
|---|---|---|
| Node | `graph/nodes.py` · `run_logic_reviewer_node` | Downloads the repo, builds the tools, runs the reviewer |
| Download | `clients/download_reviewed_repo.py` | Fetches the reviewed repo at the PR's head commit, without history, and deletes it afterwards |
| Tools | `tools/repo_tools.py` | Look things up in that commit |
| Loop | `agents/tool_loop.py` | Passes requests and results between the AI and the tools, and applies the limits |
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

## Rounds, lookups and limits

- A **lookup** is one use of a tool.
- A **round** is one AI reply that asks for lookups. It can ask for several at once.

Every round sends the whole conversation again, so rounds cost more than lookups.

| Limit per review | Value |
|---|---|
| Rounds | 20 |
| Lookups, in total | 100 |
| Time | 60 minutes |

These are a safety stop, set high for the prototype. Each review logs a line such as `[tool] 3 round(s), 4 lookup(s), 12 s, 7986 input tokens`; use those to choose lower values in `agents/tool_loop.py`.

## When something fails

| Failure | Result |
|---|---|
| The download fails | Review from the diff alone |
| An AI call fails, or its answer is unusable, while tools are in use | Review again from the diff alone |
| The AI call on the diff alone fails | The run fails and posts nothing, as before Step 11 |
| A lookup is invalid (no such file, unknown tool) | The AI gets an error message and continues |

## Security

- The tools read what git stored for the commit and never open a path on disk. A symlink in a PR returns its own text, and `../` or `.git/config` do not exist, so a PR cannot use a file to reach the API keys on the runner.
- The GitHub token used for the download is not saved in the downloaded folder.
- The tools are read-only and never run the reviewed repo's code.
- A secret committed to the reviewed repo is not protected: the AI can read it like any other file.

More detail: [system design, section 11.4](../agentic-pr-review-system-design.v1.md#114-tools-step-11). Status and open checks: [roadmap, Step 11](../implementation-roadmap.md).
