# Architecture after Step 12: a critic checks the findings

> **Status (2026-12-19):** built. The critic ran on a real PR (#21), where it confirmed a real bug. The loop ran on test PR #26, where the critic was told to be uncertain. It has not yet rejected a finding on a real PR. The examples below are made up.

> **Since Step 13** the critic only gives its answers. [The judge](../step-13/step-13-architecture.md) decides how a finding is shown and sets the overall rating.

Before Step 12 every new finding went straight to the PR, so a false alarm reached the developer too. Now a second AI agent, the critic, checks each new finding against the code first.

```mermaid
flowchart TD
    DL["Use the download of my-app<br/>made by run_logic_reviewer"] --> AI["AI reads the diff, the new findings<br/>and any lookup results"]
    AI --> Q{"AI decides:<br/>look something up?"}
    Q -->|yes| T["Our code runs the tools<br/>search_code · read_file · list_files"]
    T -->|results| AI
    Q -->|"no, or a limit is reached"| F["AI fills in the form<br/>an answer and a reason per finding"]
    F -->|"uncertain, and critic runs left"| D["answer_critic_doubts<br/>the reviewer looks up the doubt"]
    D -->|"evidence"| AI
    D -->|"nothing found"| J
    F -->|"otherwise"| J["judge_findings<br/>decides how each finding is shown"]

    classDef ai fill:#fff4d6,stroke:#c99a1d,color:#5a4300
    class AI,Q,F,D ai
```

Everything except the last two boxes happens inside one graph node, `run_critic`. Amber boxes use AI. `my-app` stands for the repo being reviewed.

## Where the critic sits

```text
Before     run_logic_reviewer → dedupe_and_file_new_findings → post_summary_comment
Now        run_logic_reviewer → dedupe_and_file_new_findings → run_critic ⇄ answer_critic_doubts
                                                                  └→ judge_findings → post_summary_comment
```

- **After** `dedupe_and_file_new_findings`: repeats are already gone, so the critic checks each bug once, and every finding has its official ID.
- **Before** `post_summary_comment`: nothing is saved or shown until the comment is posted, so a finding can still be changed or dismissed.

Findings the critic is uncertain about take one extra trip, described in [the loop](#the-loop). After that, it only changes what is saved and shown.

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

F003 then goes through [the loop](#the-loop). If it is still uncertain after that, the PR comment shows:

```text
❗ Issue: F001  Crashes if user is None
💡 Suggestion: F003  May send twice
      ⚠️ Needs verification: can't tell if the retry runs after a successful send

▶ 1 possible issue was checked and dismissed
     F002  cart.py:14 — Divides by zero
     Why: cart.py line 10 already returns when the count is zero
```

## The loop

Only findings the critic is uncertain about go back, together with its doubt.

```text
Critic, run 1    F003 → uncertain: "can't tell if the retry runs after a successful send"
Reviewer         looks it up: "retry.py:21 retries on every error, including a timeout"
Critic, run 2    checks that line → confirmed: "retry.py:21 also retries after a timeout"
Judge            F003 is shown as ❗ Issue instead of 💡 Suggestion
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

It is one number in the code, so it applies to every repo that uses the reviewer.

The reviewer answers in a node of its own. Sending findings back to `run_logic_reviewer` would not work: it would report the same finding again, and the next node would drop it as a repeat.

## The three answers

| Answer | Meaning | Saved as | On the PR |
|---|---|---|---|
| confirmed | The code shows the bug can happen | open | Marked ❗ Issue |
| uncertain, also after the loop | The critic could prove neither | open | Marked 💡 Suggestion with the reason, in the comment and the inline thread. Only in a folded list if the reviewer's confidence is below 0.70 |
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
| Loop (new) | `graph/review_graph.py` · `route_after_critic`, `route_after_doubts` | Decides whether findings go back. The limit is in `review_limits.py` |
| Doubts node (new) | `graph/nodes.py` · `answer_critic_doubts_node` | Sends the uncertain findings to the reviewer |
| Reviewer's answers (new) | `orchestrator/critic.py` · `DoubtAnswerer`, `answer-critic-doubts.md`, `models/doubt_answer.py` | Looks up the doubts and returns `finding_id` and `evidence` |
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
| Some are uncertain | At least 4 more: 2 for the reviewer's answer and 2 for the second check, plus their lookups |

The end of the log shows what each agent used and what the critic answered:

```text
[summary] logic-reviewer: 4 LLM calls (3 lookup rounds, 12 lookups)
[summary] critic: 6 LLM calls (2 lookup rounds, 3 lookups)
[summary] doubt answerer: 3 LLM calls (1 lookup round, 2 lookups)
[summary] critic iterations: 2 of 2, 1 uncertain finding checked again
[summary] critic result: 3 findings checked: 2 confirmed, 1 rejected, 0 uncertain
[done] exit 0 — review posted, 13 LLM calls in total
```

- An **LLM call** is one message sent to the AI. A **lookup** is one use of a tool. A **lookup round** is one AI reply that asks for lookups, possibly several at once.
- An **iteration** is one run of the critic. Its line shows how many it made, the limit, and why it stopped there. The reviewer's answers in the loop get their own `doubt answerer` line. A skipped critic shows `[summary] critic iterations: 0 of 2, skipped, no new findings`.
- The re-check and explanation agents get their own line when they run.

Each run of the critic and of the doubt answerer has the same limits as the reviewer, counted separately: 20 rounds, 100 lookups and 60 minutes.

The critic reads the copy of the repo that `run_logic_reviewer` downloaded, so nothing is downloaded twice.

## When something fails

| Failure | Result |
|---|---|
| The download fails | The critic is skipped, and the judge labels the findings by the reviewer's confidence |
| An AI call fails, or the form is unusable | Same |
| The critic gives no answer for one finding, or no reason with it | The judge labels that finding by the reviewer's confidence |
| The reviewer finds nothing about a doubt, or a later try fails | The critic's earlier answer stands |

The critic and its loop can never make a review fail. `run_review` in `orchestrator/main.py` deletes the downloaded folder when the run ends, also after an error.

Known limits, such as a wrong rejection that cannot be undone: [system design, section 12](../agentic-pr-review-system-design.v1.md#12-limitations-risks-and-open-questions). Why it is built this way: [section 10](../agentic-pr-review-system-design.v1.md#10-design-decisions).
