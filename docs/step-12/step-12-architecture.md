# Architecture after Step 12: a critic checks the findings

> **Status (2026-12-18):** built, and run on a real PR (#21), where it confirmed a real bug. It has not yet rejected a finding on a real PR. The example below is made up.

> **Since Step 13** the critic only gives its answers. [The judge](../step-13/step-13-architecture.md) decides how a finding is shown and sets the overall rating.

Before Step 12 every new finding went straight to the PR, so a false alarm reached the developer too. Now a second AI agent, the critic, checks each new finding against the code first.

```mermaid
flowchart TD
    DL["Use the download of my-app<br/>made by run_logic_reviewer"] --> AI["AI reads the diff, the new findings<br/>and any lookup results"]
    AI --> Q{"AI decides:<br/>look something up?"}
    Q -->|yes| T["Our code runs the tools<br/>search_code · read_file · list_files"]
    T -->|results| AI
    Q -->|"no, or a limit is reached"| F["AI fills in the form<br/>an answer and a reason per finding"]
    F --> J["judge_findings<br/>decides how each finding is shown"]

    classDef ai fill:#fff4d6,stroke:#c99a1d,color:#5a4300
    class AI,Q,F ai
```

Everything above `judge_findings` happens inside one graph node, `run_critic`. Amber boxes use AI. `my-app` stands for the repo being reviewed.

## Where the critic sits

```text
Before     run_logic_reviewer → dedupe_and_file_new_findings → post_summary_comment
Now        run_logic_reviewer → dedupe_and_file_new_findings → run_critic → judge_findings → post_summary_comment
```

- **After** `dedupe_and_file_new_findings`: repeats are already gone, so the critic checks each bug once, and every finding has its official ID.
- **Before** `post_summary_comment`: nothing is saved or shown until the comment is posted, so a finding can still be changed or dismissed.

The critic never changes the path through the graph, only what is saved and shown.

## Example

The reviewer reports three findings:

```text
F001  login.py:22   Crashes if user is None
F002  cart.py:14    Divides by zero
F003  email.py:8    May send twice
```

The critic looks at the code around them and fills in one form per finding:

```text
F001  confirmed   login.py line 22 is reached with None when the session has expired
F002  rejected    cart.py line 10 already returns when the count is zero
F003  uncertain   can't tell if the retry runs after a successful send
```

The PR comment then shows:

```text
❗ Issue: F001  Crashes if user is None
💡 Suggestion: F003  May send twice
      ⚠️ Needs verification: can't tell if the retry runs after a successful send

▶ 1 possible issue was checked and dismissed
     F002  cart.py:14 — Divides by zero
     Why: cart.py line 10 already returns when the count is zero
```

## The three answers

| Answer | Meaning | Saved as | On the PR |
|---|---|---|---|
| confirmed | The code shows the bug can happen | open | Marked ❗ Issue |
| uncertain | The critic could prove neither | open | Marked 💡 Suggestion with the reason, in the comment and the inline thread. Only in a folded list if the reviewer's confidence is below 0.70 |
| rejected | The code proves the finding wrong | rejected, with the reason | Only in the folded list, with no inline thread |

The critic may reject a finding only when it can name the code that proves it wrong. When in doubt, the answer is uncertain.

A rejected finding does not count towards the overall rating. On later pushes, a rejected finding is one line under "Previous findings" (`🚫 … dismissed (critic)`) and is not reported again.

## Who does what

| Part | File | Job |
|---|---|---|
| Node (new) | `graph/nodes.py` · `run_critic_node` | Builds the tools, runs the critic, passes its answers to the judge |
| Critic (new) | `orchestrator/critic.py` | Asks the AI |
| Instructions (new) | `agents/reviewer_agents/prompts/critic.md` | Tells the AI how to check, and when it may reject |
| Form (new) | `models/critic_verdict.py` | `finding_id`, `answer`, `reason` |
| Folded list (new) | `orchestrator/comment.py` · `render_dismissed` | Lists what the critic rejected |
| Download, tools, lookup loop (reused) | `clients/download_reviewed_repo.py`, `tools/repo_tools.py`, `agents/tool_loop.py` | As in [Step 11](../step-11/step-11-architecture.md) |

The AI only gives answers. Our code decides what each answer does.

## AI calls and limits

The critic checks all new findings in one go.

| Situation | Extra AI calls |
|---|---|
| No new findings | 0 |
| New findings, no lookups needed | 2: one to check, one to fill in the form |
| New findings, with lookups | 2, plus one for each round of lookups |

The end of the log shows what each agent used and what the critic answered:

```text
[summary] logic-reviewer: 4 LLM calls (3 lookup rounds, 12 lookups)
[summary] critic: 3 LLM calls (1 lookup round, 2 lookups), 1 iteration
[summary] critic result: 3 findings checked: 1 confirmed, 1 rejected, 1 uncertain
[done] exit 0 — review posted, 7 LLM calls in total
```

- An **LLM call** is one message sent to the AI. A **lookup** is one use of a tool. A **lookup round** is one AI reply that asks for lookups, possibly several at once.
- An **iteration** is one full check by the critic, always 1 until the loop is built. A skipped critic shows `[summary] critic: skipped, no new findings`.
- The re-check and explanation agents get their own line when they run.

The critic has the same limits as the reviewer, counted separately: 20 rounds, 100 lookups and 60 minutes.

The critic reads the copy of the repo that `run_logic_reviewer` downloaded, so nothing is downloaded twice.

## When something fails

| Failure | Result |
|---|---|
| The download fails | The critic is skipped, and the judge labels the findings by the reviewer's confidence |
| An AI call fails, or the form is unusable | Same |
| The critic gives no answer for one finding, or no reason with it | The judge labels that finding by the reviewer's confidence |

The critic can never make a review fail. `run_review` in `orchestrator/main.py` deletes the downloaded folder when the run ends, also after an error.

## Not built: the loop

The [roadmap](../implementation-roadmap.md) also plans to send uncertain findings back to the reviewer, for at most 3 tries in total. Whether that is worth its cost depends on how often the critic is uncertain on real PRs.

Known limits, such as a wrong rejection that cannot be undone: [system design, section 12](../agentic-pr-review-system-design.v1.md#12-limitations-risks-and-open-questions). Why it is built this way: [section 10](../agentic-pr-review-system-design.v1.md#10-design-decisions).
