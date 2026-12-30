# How a finding is found, checked and labelled

Three parts decide what a developer sees on the PR:

- **The reviewer (AI)** finds bugs, and gives each a severity and a confidence. It starts from the PR's diff and can look up other code in the repo.
- **The critic (AI)** checks each new finding against the code: is it real?
- **The judge (plain code)** decides how each finding is shown, and the PR's overall rating.

```mermaid
flowchart TD
    REV["run_logic_reviewer<br/>finds bugs: severity + confidence"] --> DD["dedupe_and_file_new_findings<br/>drops repeats, gives IDs"]
    DD --> CR["run_critic<br/>checks each new finding"]
    CR -->|"uncertain, and critic runs left"| DA["answer_critic_doubts<br/>the reviewer looks up the doubt"]
    DA -->|"evidence found"| CR
    DA -->|"nothing found"| JD
    CR -->|"otherwise"| JD["judge_findings<br/>labels + overall rating"]
    JD --> PO["post_summary_comment"]
    PO --> SY["sync_inline_threads"]

    classDef ai fill:#fff4d6,stroke:#c99a1d,color:#5a4300
    class REV,CR,DA ai
```

Amber boxes use AI. Nothing is saved or shown until `post_summary_comment`, so a finding can still be changed or dismissed before that. The steps before these are in the [system design, section 7](agentic-pr-review-system-design.v1.md#7-review-flow).

In this document, `my-app` stands for the repo being reviewed. The examples are made up.

## Contents

- [Example, start to finish](#example-start-to-finish)
- [Looking up code](#looking-up-code)
- [The critic](#the-critic)
- [The judge](#the-judge)
- [AI calls and logs](#ai-calls-and-logs)
- [When something fails](#when-something-fails)
- [Security](#security)
- [Where the code is](#where-the-code-is)

---

## Example, start to finish

The reviewer reports four findings, the critic checks them, and the judge labels them:

```text
Finding                        Severity  Confidence  Critic      Label
F001 Crashes if user is None   medium    0.80        confirmed   normal
F002 Email may send twice      high      0.95        uncertain   suggestion
F003 Total rounded twice       medium    0.60        uncertain   weak
F004 Divides by zero           high      0.97        rejected    dismissed
```

The critic gives a reason with each answer. F002 and F003 are its answers after [the loop](#the-loop):

```text
F001  confirmed   login.py line 22 is reached with None when the session has expired
F002  uncertain   can't tell if the retry runs after a successful send
F003  uncertain   can't tell if the caller rounds the total as well
F004  rejected    cart.py line 10 already returns when the count is zero
```

The summary comment then shows:

```text
Overall: request_changes                        (because of F001)

❗ Issue: F001 — Crashes if user is None

💡 Suggestion: F002 — Email may send twice
⚠️ Needs verification: can't tell if the retry runs after a successful send

▶ 1 weak finding, not verified                  (F003 inside)
▶ 1 possible issue was checked and dismissed    (F004 inside, with the reason)
```

---

## Looking up code

From the diff alone, the reviewer misses bugs that a change causes in files the PR does not touch. So it can look up other code before it answers. The critic and the doubt answerer use the same tools.

```mermaid
flowchart TD
    DL["Download my-app at the PR's latest commit<br/>download_reviewed_repo.py"] --> AI["AI reads the diff<br/>and any lookup results"]
    AI --> Q{"AI decides:<br/>look something up?"}
    Q -->|yes| T["Our code runs the tools<br/>search_code · read_file · list_files"]
    T -->|results| AI
    Q -->|"no, or a limit is reached"| R["AI gives its answer"]

    classDef ai fill:#fff4d6,stroke:#c99a1d,color:#5a4300
    class AI,Q,R ai
```

The AI decides whether to look something up and what. Our code decides where: always the downloaded commit. Lookups come first and the answer last, because a call that demands the finished answer leaves the AI no way to ask.

**Example.** A PR changes `member_discount()` to return `15` instead of `0.15`. `checkout/total.py` is not in the PR, but it calculates `1 - member_discount(member)`.

```text
AI reads the diff            member_discount() now returns a percentage
AI asks                      search_code("member_discount")
our code answers             checkout/total.py:5: return cart.subtotal * (1 - member_discount(member))
AI gives its review          "Checkout still treats the discount as a fraction", on the changed line
```

The finding sits on the changed line, not in `checkout/total.py`, because GitHub accepts inline comments only inside the diff. The description names the file that breaks.

### Two downloads

| | What | Who downloads it | When |
|---|---|---|---|
| 1 | `github_agentic_pr_reviewer`, the program that reviews | The GitHub workflow (checkout step) | Before the graph starts |
| 2 | `my-app` at the PR's latest commit, to look things up in | `run_logic_reviewer`, with `clients/download_reviewed_repo.py` | At the start of that node; never when there is nothing new to review |

When this repo reviews its own PRs, both downloads are of this repo. The second is still needed: the workflow checks out the PR merged into `main`, which can have different line numbers from the diff.

The second download is shared by every agent that looks up code. `run_review` in `orchestrator/main.py` deletes it when the run ends, also after an error.

### Tools

| Tool | Returns | At most |
|---|---|---|
| `search_code(text, path_pattern)` | Lines containing the exact text, as `path:line:code` | 50 matches |
| `read_file(path, start_line, line_count)` | Numbered lines of one file | 200 lines |
| `list_files(pattern)` | Matching file paths | 50 paths |

Each result is also cut at 10,000 characters. A cut result always says that something is missing.

In patterns, `*` also matches across folders, so `src/*.py` covers every `.py` file under `src`.

The tools see one repo at one commit. They cannot see git history, other repos, installed packages or submodules, and Git LFS files show as pointer text.

### Limits

- A **lookup** is one use of a tool.
- A **round** is one AI reply that asks for lookups. It can ask for several at once.

Every round sends the whole conversation again, so rounds cost more than lookups.

| Limit | Value |
|---|---|
| Rounds | 20 |
| Lookups, in total | 100 |
| Time | 60 minutes |

They count separately for the reviewer and for each run of the critic and the doubt answerer. They are a safety stop, set high for the prototype. Choose lower values in `review_limits.py` from what the logs show.

---

## The critic

The critic checks all new findings in one go. It runs after `dedupe_and_file_new_findings`, so repeats are already gone and every finding has its official ID.

| Answer | Meaning |
|---|---|
| confirmed | The code shows the bug can happen |
| uncertain | The critic could prove neither |
| rejected | The code proves the finding wrong |

It may reject a finding only when it can name the code that proves it wrong. When in doubt, the answer is uncertain. It is not shown the reviewer's confidence, which would sway it.

The critic only gives answers. [The judge](#the-judge) decides what each answer does.

### The loop

Only findings the critic is uncertain about go back, together with its doubt. If the reviewer had found the answer for F002 above, it would have gone like this:

```text
Critic, run 1    F002 → uncertain: "can't tell if the retry runs after a successful send"
Reviewer         looks it up: "retry.py:21 retries on every error, including a timeout"
Critic, run 2    checks that line → confirmed: "retry.py:21 also retries after a timeout"
Judge            F002 is shown as ❗ Issue instead of 💡 Suggestion
```

- **The reviewer answers for or against the finding.** Its prompt says it is not defending it.
- **It reports every fact it finds**, even one that doesn't settle the doubt, such as the value of a setting. The critic decides what it proves.
- **The critic checks the evidence** in the code, because the reviewer can be wrong.
- **The other answers stand.** Run 2 looks only at findings that came back with evidence.

`MAX_REVIEW_ITERATIONS` in `review_limits.py` is how often the critic may run in one review:

| Value | Meaning |
|---|---|
| 1 | Off: uncertain findings go straight to the judge |
| 2 (today) | One more try |
| 3 | Up to two more tries |

The reviewer answers in a node of its own, `answer_critic_doubts`. Sending findings back to `run_logic_reviewer` would not work: it would report the same finding again, and the next node would drop it as a repeat.

---

## The judge

`judge_findings` runs on every review that posts a comment, also when there are no new findings, because earlier open findings count towards the overall rating.

It is not the *explanation judge*, the AI agent that reads a developer's reply ([design, section 8.3](agentic-pr-review-system-design.v1.md#83-developer-explanations-orchestratorexplanationspy)).

### Label: one per finding

How sure are we that it is real? The critic's answer comes first. The confidence is used only when the critic can't settle it.

| Critic says | Confidence | Label |
|---|---|---|
| confirmed | any | normal |
| uncertain | 0.70 or more | suggestion |
| uncertain | below 0.70 | weak |
| rejected | any | dismissed |
| no answer | 0.90 or more | normal |
| no answer | 0.70 up to 0.90 | suggestion |
| no answer | below 0.70 | weak |

"No answer" means the critic failed, was skipped because the repo could not be downloaded, or left this finding out. The two limits are `REPORT_THRESHOLD` and `SUGGESTION_THRESHOLD` in `review_limits.py`.

| Label | Summary comment | Inline comment |
|---|---|---|
| normal | marked ❗ Issue | yes, with the same mark |
| suggestion | marked 💡 Suggestion, with a ⚠️ line | yes, with the same marks |
| weak | folded list | no |
| dismissed | folded list, with the reason | no |

When the critic gave no answer, the ⚠️ line reads "Needs verification: not checked by the critic". When there are only weak findings, the comment says "No verified issues found." instead of "No issues found. 🎉".

### Overall rating: one per PR

What should the developer do? The judge looks at all open findings, new and earlier, and stops at the first yes:

1. Is any **normal** finding of medium, high or critical severity? → `request_changes`
2. Is any other normal finding or suggestion open? → `comment`
3. Otherwise → `approve`

Weak, fixed and dismissed findings don't count. The rating is only text in the comment and never blocks a merge.

### On later pushes

- **A finding keeps its label** until it is fixed or dismissed. The critic checks only new findings.
- **Fixed:** it shows as ✅ fixed, whatever its label was. If the bug comes back, it is reopened with the same label.
- **Open suggestions** are one line under "Previous findings", ending in `open · suggestion`.
- **Open weak findings** stay in the folded list.
- **Rejected by the critic:** one line under "Previous findings" (`🚫 … dismissed (critic)`), and not reported again.
- **Findings saved before labels existed** count as normal.

### Before changing the judge

- **Dismissed is not saved as a label.** The saved status `rejected` already says it, together with who rejected it and why.
- **The label is not on `Finding`.** That model is the form the reviewer AI fills in, so the AI would start choosing labels itself.
- **`findings` is required in `ReviewResult`.** With a default, an empty AI reply (`{}`) would pass as a clean review.
- **It can become an AI agent later** by changing only the inside of `judge_findings`, which already receives the findings, the critic's answers and the confidence. Keep the rules for when the AI gives no answer.

---

## AI calls and logs

| Situation | Extra AI calls for the critic |
|---|---|
| No new findings | 0 |
| New findings, no lookups needed | 2: one to check, one to fill in the form |
| New findings, with lookups | 2, plus one for each round of lookups |
| Some are uncertain | 2 more for the reviewer's answer and, if it finds something, 2 for the second check, plus their lookups |

Calls for every agent: [design, section 9.3](agentic-pr-review-system-design.v1.md#93-cost-and-performance). Measured cost: [LLM providers](llm-providers.md#cost-reference).

While it runs, the log shows each lookup, answer and decision (shortened):

```text
[node-6] run_logic_reviewer: start
[download] 0c9aee7424 ready for lookups
[agent] calling reviewer_agent (logic-reviewer) on the full diff, 30932 chars, 3 tool(s)
[tool] {"read_file": {"path": "graph/nodes.py", "start_line": 160, "line_count": 80}}
[tool] 3 round(s), 12 lookup(s), 52 s, 86879 input tokens
...
[critic] F002 uncertain — can't tell if the retry runs after a successful send
[judge] F002 → suggestion (critic: uncertain, confidence: 0.95)
[judge] F004 → dismissed (critic: rejected, confidence: 0.97)
[status] F004 open → rejected (critic)
[judge] overall: request_changes — open: F001 normal medium, F002 suggestion high, F003 weak medium
```

Each `[tool]` line with a tool name is one lookup; the results are not logged. The run ends with totals:

```text
[summary] logic-reviewer: 4 LLM calls (3 lookup rounds, 12 lookups)
[summary] critic: 6 LLM calls (2 lookup rounds, 3 lookups)
[summary] doubt answerer: 3 LLM calls (1 lookup round, 2 lookups)
[summary] critic iterations: 2 of 2, 2 uncertain findings checked again
[summary] critic result: 4 findings checked: 1 confirmed, 1 rejected, 2 uncertain
[done] exit 0 — review posted, 13 LLM calls in total
```

- An **iteration** is one run of the critic. Its line shows how many it made, the limit, and why it stopped there. A skipped critic shows `[summary] critic iterations: 0 of 2, skipped, no new findings`.
- The re-check agent and the explanation judge get their own line when they run.

---

## When something fails

| Failure | Result |
|---|---|
| The download fails | The reviewer works from the diff alone. The critic is skipped, and the judge labels the findings by the reviewer's confidence |
| Anything goes wrong while the reviewer has tools, including an unusable answer | It reviews again from the diff alone |
| The reviewer's AI call on the diff alone fails | The run fails and posts nothing |
| A lookup is invalid (no such file, unknown tool) | The AI gets an error message and continues |
| One of the critic's AI calls fails, or its form is unusable | The judge labels the findings by the reviewer's confidence |
| The critic gives no answer for one finding, or no reason with it | The judge labels that finding by the reviewer's confidence |
| The reviewer finds nothing about a doubt, or a later try fails | The critic's earlier answer stands |

The critic and its loop can never make a review fail. Failures in the other steps: [design, section 7](agentic-pr-review-system-design.v1.md#7-review-flow).

---

## Security

- The tools read what git stored for the commit and never open a path on disk. A symlink in a PR returns its own text, and `../` or `.git/config` do not exist, so a PR cannot use a file to reach the API keys on the runner.
- The GitHub token used for the download is not saved in the downloaded folder.
- The tools are read-only and never run the reviewed repo's code.
- A secret committed to the reviewed repo is not protected: the AI can read it like any other file.

---

## Where the code is

| Part | File | Job |
|---|---|---|
| Nodes | `graph/nodes.py` | One function per box in the first diagram |
| Loop | `graph/review_graph.py` · `route_after_critic`, `route_after_doubts` | Decides whether findings go back to the reviewer |
| Download | `clients/download_reviewed_repo.py` | Fetches the reviewed repo at the PR's head commit, without history |
| Tools | `tools/repo_tools.py` | Look things up in that commit |
| Lookup loop | `agents/tool_loop.py` | Passes requests and results between the AI and the tools, and applies the limits |
| Reviewer | `agents/reviewer_agents/factory.py` · `Reviewer`, `logic-reviewer.md` | Turns the AI's answer into a `ReviewResult`; falls back to the diff alone |
| Critic | `orchestrator/critic.py` · `Critic`, `critic.md`, `models/critic_verdict.py` | Returns `finding_id`, `answer` and `reason` per finding |
| Doubt answerer | `orchestrator/critic.py` · `DoubtAnswerer`, `answer-critic-doubts.md`, `models/doubt_answer.py` | Returns `finding_id` and `evidence` per doubt |
| Judge | `orchestrator/judge.py` | `judge_finding` picks the label, `overall_rating` rates the PR |
| Saved finding | `models/stored_finding.py` | Keeps `label` and `critic_doubt` with the finding |
| Summary comment | `orchestrator/comment.py` | The ❗ and 💡 marks, the ⚠️ line and the folded lists |
| Inline comments | `orchestrator/threads.py` | The same marks; none for a weak finding |
| Numbers to tune | `review_limits.py` | The loop, the lookup limits and the label thresholds |

The prompts (`.md`) are in `agents/reviewer_agents/prompts/`.

Why it is built this way: [design, section 10](agentic-pr-review-system-design.v1.md#10-design-decisions). What it can't do: [known issues and limits](known-issues-limits-and-solutions.md). How it was tested on real PRs: [roadmap](implementation-roadmap.md), Steps 11 to 14.
