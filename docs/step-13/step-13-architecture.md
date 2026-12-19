# Architecture after Step 13: a judge labels each finding

> **Status (2026-12-19):** built, covered by automatic tests and run on real PRs. What has been seen on GitHub: [roadmap, Step 13](../implementation-roadmap.md).

Since Step 12, the critic checks each new finding against the code. But a finding it couldn't prove was shown almost like a proven one, and could still make the bot ask for changes. Step 13 adds a judge that decides how each finding is shown.

- **The reviewer (AI)** finds bugs, and gives each a severity and a confidence.
- **The critic (AI)** answers: is this finding real?
- **The judge (plain code)** answers: how do we show it on the PR, and what is the PR's overall rating?

This judge is not the *explanation judge* (Step 9), the AI agent that reads a developer's reply.

## Where the judge sits

```mermaid
flowchart LR
    REV["run_logic_reviewer<br/>severity + confidence"] --> DD["dedupe_and_file_new_findings"]
    DD --> CR["run_critic<br/>checks the code"]
    CR -->|"the critic's answers"| JD["judge_findings<br/>labels + overall rating"]
    JD --> PO["post_summary_comment"]
    PO --> SY["sync_inline_threads"]

    classDef ai fill:#fff4d6,stroke:#c99a1d,color:#5a4300
    classDef new fill:#e3f5e3,stroke:#3d8b3d,color:#1d4d1d
    class REV,CR ai
    class JD new
```

Amber nodes use AI. Green is new in Step 13.

`judge_findings` runs on every review that posts a comment, also when there are no new findings, because earlier open findings count towards the overall rating.

## Label: one per finding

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

"No answer" means the critic failed, was skipped because the repo could not be downloaded, or left this finding out.

| Label | Summary comment | Inline comment |
|---|---|---|
| normal | marked ❗ Issue | yes, with the same mark |
| suggestion | marked 💡 Suggestion, with a ⚠️ line | yes, with the same marks |
| weak | folded list | no |
| dismissed | folded list, as before | no |

## Overall rating: one per PR

What should the developer do? The judge looks at all open findings, new and earlier, and stops at the first yes:

1. Is any **normal** finding of medium, high or critical severity? → `request_changes`
2. Is any other normal finding or suggestion open? → `comment`
3. Otherwise → `approve`

Weak, fixed and dismissed findings don't count. The rating is only text in the comment and never blocks a merge.

Before Step 13, the reviewer AI rated new findings and our code rated earlier ones. So F001 on PR #21 was `request_changes` on one push and `comment` on the next, while it was still listed as open. Now one rule covers both, and the AI is no longer asked for a rating.

## What the judge reads and sets

It reads six fields for each finding:

| Field | Comes from | Used for |
|---|---|---|
| `id` | our code | matching the critic's answer to the right finding |
| `answer` | critic | label |
| `reason` | critic | the "Needs verification" or "Why" text |
| `confidence` | reviewer | label, if the critic can't settle it |
| `severity` | reviewer | overall rating |
| `status` | our code | overall rating: only open findings count |

It doesn't need the title, description, file or code.

It sets:

| Field | Example | New in Step 13? |
|---|---|---|
| `label` | `suggestion` | yes, saved with the finding |
| `critic_doubt` | "can't tell if the retry runs…" | yes, saved with the finding |
| `status` | `rejected`, if the critic says it's wrong | no; saved with who rejected it and why |
| `overall_rating` | `request_changes` | no, but the judge sets it now |

For earlier findings, the judge reads the saved `label`, `severity` and `status`. It doesn't label them again.

## Example: one finding

In:

```text
id:          F002
severity:    high
confidence:  0.92
status:      open
answer:      uncertain
reason:      "can't tell if the retry runs after a successful send"
```

The rules:

```text
answer is "uncertain" and confidence is 0.70 or more   → label is suggestion
label is suggestion                                    → overall rating is comment
```

Out:

```text
label:           suggestion
critic_doubt:    "can't tell if the retry runs after a successful send"
status:          open        (no change)

overall_rating:  comment     (if this is the only open finding)
```

Had the critic said `confirmed`, the label would be `normal` and, with severity `high`, the rating `request_changes`.

## Example: a whole comment

```text
Finding                        Severity  Confidence  Critic      Label
F001 Crashes if user is None   medium    0.80        confirmed   normal
F002 Email may send twice      high      0.95        uncertain   suggestion
F003 Total rounded twice       medium    0.60        uncertain   weak
F004 Divides by zero           high      0.97        rejected    dismissed
```

```text
Overall: request_changes                        (because of F001)

❗ Issue: F001 — Crashes if user is None

💡 Suggestion: F002 — Email may send twice
⚠️ Needs verification: can't tell if the retry runs after a successful send

▶ 1 weak finding, not verified                  (F003 inside)
▶ 1 possible issue was checked and dismissed    (F004 inside)
```

When the critic gave no answer, the ⚠️ line reads "Needs verification: not checked by the critic". When there are only weak findings, the comment says "No verified issues found." instead of "No issues found. 🎉".

The log shows how each decision was made:

```text
[critic] F002 uncertain — can't tell if the retry runs after a successful send
[judge] F002 → suggestion (critic: uncertain, confidence: 0.95)
[judge] F004 → dismissed (critic: rejected, confidence: 0.97)
[status] F004 open → rejected (critic)
[judge] overall: request_changes — open: F001 normal medium, F002 suggestion high, F003 weak medium
```

## On later pushes

- **A finding keeps its label** until it is fixed or dismissed. The critic checks only new findings.
- **Fixed:** it shows as ✅ fixed, whatever its label was. If the bug comes back, it is reopened with the same label.
- **Open suggestions** are one line under "Previous findings", ending in `open · suggestion`.
- **Open weak findings** stay in the folded list.
- **Findings saved before Step 13** count as normal.

## Who does what

| Part | File | Job |
|---|---|---|
| Rules (new) | `orchestrator/judge.py` | `judge_finding` picks the label, `overall_rating` rates the PR. Holds `REPORT_THRESHOLD = 0.90` and `SUGGESTION_THRESHOLD = 0.70` |
| Node (new) | `graph/nodes.py` · `judge_findings_node` | Applies the rules and logs each decision |
| Critic | `graph/nodes.py` · `run_critic_node` | Only returns its answers, in `critic_answers` |
| Saved finding | `models/stored_finding.py` | New fields `label` and `critic_doubt` |
| Reviewer's form | `models/review_result.py`, `logic-reviewer.md` | No longer asks for an overall rating |
| Summary comment | `orchestrator/comment.py` | The ❗ and 💡 marks, the ⚠️ line and the folded list of weak findings |
| Inline comments | `orchestrator/threads.py` | The same marks; none for a weak finding |

Worth knowing before changing this code:

- **Dismissed is not saved as a label.** The saved status `rejected` already says it.
- **The label is not on `Finding`.** That model is the form the reviewer AI fills in, so the AI would start choosing labels itself.
- **`findings` is required in `ReviewResult`.** With a default, an empty AI reply (`{}`) would pass as a clean review.

## If it becomes an AI agent later

Only the inside of `judge_findings` changes. It already receives the findings, the critic's answers and the confidence, and returns labels. The rules stay as the fallback for when the AI gives no answer. The likely reason to switch is Step 14, where three reviewers may report findings that need comparing.

## Not included

- An AI judge, and the `judge.md` prompt from the first plan
- A changed confidence: the label replaces it
- The critic loop (Step 12, tasks 2 and 3). If built, it goes before the judge
- Labelling earlier findings again on later pushes

## Known limits

- A serious bug can be labelled weak. It is then only in the folded list and does not affect the rating.
- A label can become outdated when later code makes the bug easier to prove.
- The AI still sets the severity, so a similar bug can be medium on one PR and low on another.
- Repos that use the reviewer from `main` get Step 13 as soon as it is merged.
- Going back to an older version afterwards loses saved findings on open PRs, because old code refuses data with new fields.
