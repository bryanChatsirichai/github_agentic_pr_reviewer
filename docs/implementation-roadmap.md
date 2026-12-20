# Implementation Roadmap — Setup to Prototype

> **Status (2026-12-20):** all steps are done. Two follow-ups are open in Step 11 and one in Step 12.
> **Companion to:** [`agentic-pr-review-system-design.v1.md`](agentic-pr-review-system-design.v1.md), which describes how the system works today and why.
> **Purpose:** What was built in which order, how each step was checked, and what is left.

Finished steps are summaries. Their full task lists and check logs are in Git: `git log -p -- docs/implementation-roadmap.md`.

**Rules for a step**

- One step is one PR-sized change. Split it if it feels too big.
- Don't start a step before the one it depends on is checked.
- Every step keeps the project runnable.
- A step is done when its "Done when" has been shown, usually on a real PR.

## Progress

- [x] Step 0 — General project setup
- [x] Step 1 — GitHub Actions trigger
- [x] Step 2 — GitHub client module
- [x] Step 3 — PR context builder
- [x] Step 4 — First LLM review (no memory, no graph)
- [x] Step 5 — Re-review on every commit (still stateless)
- [x] Step 6 — Finding store (state in bot PR comments)
- [x] Step 7 — Wire memory into the review flow
- [x] Step 8 — Incremental diff
- [x] Step 9 — Finding re-check pass
- [x] Step 9b — Inline review threads
- [x] Step 10 — LangGraph graph skeleton
- [x] Step 11 — Tools layer
- [x] Step 12 — Critic (verification loop)
- [x] Step 13 — Judge + confidence policy
- [x] Step 14 — Security review

Steps 1 and 2 depend only on Step 0. From Step 2 on, each step builds on the one before it, except that Step 6 needs only Step 4.

---

## Phase A — Setup

### [x] Step 0 — General project setup

A uv project with `.env.example`, a README, an empty pytest package, and an `orchestrator/main.py` that parses `--pr` and `--event`, logs a line and exits.

### [x] Step 1 — GitHub Actions trigger

A workflow (today `self-review.yml`) that starts the reviewer when a PR is opened, reopened or gets a new commit. A newer push cancels the run in progress. A manual run (`--pr 0`) tests the setup without a PR.

---

## Phase B — Minimal end-to-end review (stateless)

### [x] Step 2 — GitHub client module

`clients/github.py`: all GitHub reads and writes in one module that tests can mock. The pipeline calls it; agents never do.

### [x] Step 3 — PR context builder

`orchestrator/context_builder.py` turns the raw GitHub data into one `PRContext` that every agent gets.

### [x] Step 4 — First LLM review (no memory, no graph)

The first full loop, from PR to LLM to comment: the `Finding` model, the reviewer prompt, `factory.py`, and `parser.py`, which repairs and validates the JSON with one retry.

**Verified (2026-10-25):** on PR #4 the bot reported three real issues. Each was confirmed by hand and fixed with a regression test.

### [x] Step 5 — Re-review on every commit (still stateless)

A check only, no new code.

**Verified (2026-10-25):** on PR #4 every push got its own new comment for that commit, and earlier comments stayed untouched.

---

## Phase C — Memory

### [x] Step 6 — Finding store (state in bot PR comments)

Each run starts on a fresh runner, so the state is saved in a hidden block in the bot's own PR comments (design sections 6.2–6.4; alternatives in section 10).

1. `ReviewState` and `StoredFinding`, and `cut_snippet`, which copies the code around a finding from the head file.
2. `render_state_block`: writes the block, escapes `<` and `>`, and caps its size.
3. `load_memory`: reads the newest valid block written by the bot.
4. `save_memory`: posting the comment is the only save.
5. The table of allowed status moves. Any other move raises an error.
6. Finding IDs (`F001`, `F002`, …) that are never reused.

**Verified (2026-10-26):** offline tests.

### [x] Step 7 — Wire memory into the review flow

1. Earlier findings go into the reviewer's prompt. New ones are saved with an ID and a snippet.
2. The prompt tells the reviewer not to repeat them, or to comment on their status.
3. `drop_duplicates` removes repeats before IDs are given out (design section 6.4).
4. The comment lists previous and new findings separately.
5. The reviewed commit, merge base and file SHAs are saved after each post.
6. A re-run at the same commit posts nothing (Step 8 replaced this with `noop`).

**Verified (2026-10-27):** on the Step 7 PR, the next push listed F001–F007 again with no new IDs, and the hidden block matched the visible list.

---

## Phase D — Incremental review & finding re-check

### [x] Step 8 — Incremental diff

Reviews only the commits since the last review when that is safe (design section 8.1).

1. `full_diff`: the diff of the whole PR.
2. `choose_diff`: picks full, incremental or noop.
3. `build_context` uses that choice and logs it as `[route]`. New commits that touch no file in the PR are noop.
4. GitHub API errors end the run with exit 1.

**Verified (2026-10-31):** against the real GitHub API on PR #8, read-only. A new commit and a merged child PR gave incremental. A merged base branch, a force-push and a missing old commit gave full.

### [x] Step 9 — Finding re-check pass (the core differentiator)

Earlier findings are checked against the new code and their statuses updated, including bugs that come back (design sections 8.2–8.4).

1. `skip_unchanged`: no LLM call when a finding's file did not change. A deleted file means resolved.
2. `recheck_findings`: one LLM call per finding whose file changed, answered with yes or no.
3. `apply_outcomes`: our code turns each answer into a status.
4. `explanations.py`: a trusted developer can dismiss a finding by explaining it.
5. Status marks in the comment, and an overall rating that counts findings that are still open (set by the judge since Step 13).

**Verified (2026-11-12):** on PR #10 and the Step 9 PR, a fixed finding became `resolved`, putting the bug back made it `reopened`, and explained findings were dismissed. That an outsider's reply is ignored was only tested offline.

### [x] Step 9b — Inline review threads

Each open finding also gets a thread on its line, next to the summary comment. A reply in the thread counts as an explanation (design section 11.2).

1. Client functions to read threads, post inline comments, reply, and resolve.
2. `commentable_lines`: only lines inside the PR's diff, because GitHub refuses others.
3. `threads_by_finding`: finds threads by a hidden marker.
4. `plan_thread_actions`: one reply per status change.
5. `thread_replies`: passes thread replies to the explanation judge.
6. Threads are updated after the summary is saved. A failure there is only a warning.
7. Offline tests.

**Verified (2026-11-12):** on PR #10, findings got threads, "✅ Fixed", "🔁 Came back" and "💬 Dismissed" replies, and no repeats when nothing changed. The bot may not resolve threads with `GITHUB_TOKEN`, so developers do that by hand.

**Not seen live:** a finding outside the diff, and GitHub's exact error for one.

---

## Phase E — Agentic structure (the prototype)

### [x] Step 10 — LangGraph graph skeleton

The same review as a LangGraph graph, one node per stage, without changing behaviour (design section 11.3). Why LangGraph: [`framework-decision.md`](framework-decision.md).

**Verified (2026-12-12):** the Step 9 and 9b tests passed unchanged. PRs #15 and #16 gave the same comment layout, threads and saved state as before.

**Not seen live:** a noop run through the graph.

### [x] Step 11 — Tools layer (agents can investigate)

The reviewer can search and read the repo at the PR's head commit, so it finds bugs a change causes in other files. How it works: [`step-11/step-11-architecture.md`](step-11/step-11-architecture.md). Why it is built this way: design section 10.

**Verified (2026-12-18), with `gpt-6-luna`:**

- **A made-up cross-file bug:** missed in 4 of 4 runs without tools, found in 4 of 4 with them.
- **PR #17** (11 files): three real bugs across its reviews, all fixed. First run: 3 rounds, 12 lookups, 52 s, 86,879 input tokens, 4 LLM calls.
- **PR #19:** a real problem found by reading two files the PR did not touch. 6 rounds, 21 lookups, 30 s, 141,552 input tokens, 7 LLM calls.
- **`chrome_sidebar_extension` PR #10:** works through the reusable workflow. 3 rounds, 9 lookups, 21 s, 17,933 input tokens, 4 LLM calls, no findings.

**Follow-ups:**

- [ ] Lower the limits once more PRs show what is needed. Highest so far: 10 rounds and 33 lookups (PR #25).
- [ ] Try Google and Claude with tools.

### [x] Step 12 — Critic (verification loop)

**Status (2026-12-20):** done. The critic has confirmed, rejected and been uncertain about findings with a real model (PRs #21, #26 and #27), and the loop has run. How it works, with diagrams: [`step-12/step-12-architecture.md`](step-12/step-12-architecture.md).

**Goal:** Suspicious findings get challenged with evidence before reaching GitHub.

**Depends on:** Step 11.

**Creates:**

```text
agents/reviewer_agents/prompts/critic.md
agents/reviewer_agents/prompts/answer-critic-doubts.md
models/critic_verdict.py
models/doubt_answer.py
orchestrator/critic.py
tests/orchestrator/test_critic.py
```
(Plus the nodes `run_critic` and `answer_critic_doubts` after `dedupe_and_file_new_findings`, and the folded list in `orchestrator/comment.py`.)

**Tasks:**
1. [x] Critic node: for each finding, decide `confirmed | uncertain | rejected` + reason, using tools.
2. [x] Loop: uncertain findings go back to the reviewer with the critic's doubt, and the critic checks them again with the evidence. Changed from the plan: the reviewer answers in a small node of its own, not in `run_logic_reviewer`, where dedupe would drop the second answer as a repeat.
3. [x] Limit: the critic runs at most `MAX_REVIEW_ITERATIONS` times, set to 2 in `review_limits.py`. Set it to 1 to turn the loop off. Changed from the plan: 2 instead of 3, and built without waiting for 10 real reviews.
4. [x] Rejected findings are kept in memory with status `rejected` (audit trail, design section 6.3), and listed only in a folded part of the comment (decided 2026-12-18, so readers can notice a wrong rejection).

**Done when:** A PR with a plausible-but-false issue (e.g., "missing null check" where the caller already guarantees non-null — visible via tools) is listed only in the folded part of the comment, with the evidence, and stored as `rejected`.

**Live checks:**

- [x] **False findings are rejected:** test PR #27 at `b971f4e` (2026-12-20). The reviewer was told, on the base branch only, to report things the code rules out; the critic was not changed. It rejected F001, a division by zero that the only caller prevents, and F003, naming the lines. Both are only in the folded list, which displays properly on GitHub.
- [x] **A second push does not report them again:** PR #27 at `db56707`, which changed the line of F001.
- [x] **The loop:** test PR #26 at `de37ba2` (2026-12-19). The critic was uncertain about F010, the reviewer found the setting that answered its doubt, and the second check confirmed the bug. It took 2 iterations and 9 more LLM calls. The first "uncertain" was forced with a temporary line in the critic's prompt, on that branch only.
- [x] **A weakness found there:** at `8019c7e` the reviewer read the setting that answered the doubt about F008, but reported nothing, because it was told to answer only doubts the code settles. It now reports every fact and the critic decides.
- [x] **Uncertain without being told to:** F002, F006 and F007 on PR #27 depend on code outside the repo. The loop ran for each, and all three rightly stayed uncertain.
- [ ] **Follow-up:** after about 10 real reviews with findings, how often was the critic uncertain, and how often did the second check settle it? Keep the limit at 2, or set it to 1. So far the second check settled 1 of 4: F010 on PR #26, but none of the three on PR #27, where the answer was not in the repo.
- [x] **A real bug is still reported:** PR #21 at `08829cc` (2026-12-18). F001: the tests imported a function the PR had removed. The critic confirmed it after its own lookups, naming the import. Fixed in `ab80c3a`.
- [x] **Numbers of that run** (16 files, `gpt-6-luna`, 62 s): reviewer 5 LLM calls, 4 rounds, 26 lookups, 171,710 input tokens; critic 4 LLM calls, 2 rounds, 7 lookups, 60,278 input tokens, 8 s. Answers: 1 confirmed.

---

### [x] Step 13 — Judge + confidence policy

**Status (2026-12-20):** done. Every label has been seen on GitHub. The rules, with examples: [`step-13/step-13-architecture.md`](step-13/step-13-architecture.md).

**Goal:** One place decides how each finding is shown and what the PR's overall rating is.

**Depends on:** Step 12.

**Creates:**

```text
orchestrator/judge.py
tests/orchestrator/test_judge.py
docs/step-13/
```
(Plus the `judge_findings` node between `run_critic` and `post_summary_comment`, and the fields `label` and `critic_doubt` on `StoredFinding`.)

**Tasks:**
1. [x] Judge node: labels each new finding normal, suggestion, weak or dismissed. Changed from the plan: plain code instead of an AI agent, and no adjusted confidence.
2. [x] Rules: the critic's answer first, then the confidence (`REPORT_THRESHOLD = 0.90`, `SUGGESTION_THRESHOLD = 0.70`). Changed from the plan: 0.70 instead of 0.75.
3. [x] Summary comment and inline comments follow the label: ❗ Issue for normal, 💡 Suggestion, and a folded list for weak. Changed from the plan: weak findings are folded instead of hidden.
4. [x] The judge sets the overall rating from all open findings, and the reviewer AI is no longer asked for one. Added to the plan.

**Done when:** On a real PR, a normal finding and a suggestion have the right marks in the summary and inline comments, and a weak finding is only in the folded list. The AI can't be made to give each answer on demand, so a label that doesn't come up is accepted on the automatic tests.

**Verified (2026-12-19):** `uv run pytest` — 494 passed, offline.

**Live checks:**

- [x] **Normal findings and the rating:** test PR #23 at `a3bedff`. Three planted bugs were labelled normal, each with an inline comment on the right line. Overall `request_changes`, from two medium findings. F003 had confidence 0.84 and was still normal, so the critic's answer came first.
- [x] **A second push:** PR #23 at `924a45a`. All three showed as fixed, with one "✅ Fixed" reply each. The new F004 was normal and low, so overall went to `comment`.
- [x] **No findings:** PR #22 at `9d184de`, 30 files. Overall `approve`.
- [x] **The marks:** on test PR #27 (2026-12-20), ❗ Issue and 💡 Suggestion display properly in the summary and the inline comments. The weak findings F006 and F007 are only in the folded list. Code names in the folded lists show plain backticks, because that text is escaped.

---

### [x] Step 14 — Security review

**Status (2026-12-20):** done. The new prompt finds the planted security bugs in every run and misses none of the logic bugs the old one finds.

**Goal:** The existing reviewer also finds security issues.

**Depends on:** Step 13.

**Creates:** nothing. It only edits `agents/reviewer_agents/prompts/logic-reviewer.md`: no new nodes and no new saved fields.

**Changed from the plan (2026-12-19):** the plan had separate logic, security and testing reviewers running in parallel. Now one reviewer checks logic and security, because both need the same diff and lookups, and every extra reviewer adds its own token cost. The testing reviewer is dropped.

**Tasks:**
1. [x] Add security to the reviewer's prompt: injection, access control and exposed data. Also define each severity and confidence level, and mark the PR's title, description and diff as data, not instructions.
2. [x] Compare the old and new prompts on planted security and logic bugs, five runs each.
3. Not needed: move security to its own reviewer if the new prompt keeps missing security bugs, or finds fewer logic bugs.

**Done when:** On the test PR, the new prompt reports the planted security bugs and still reports the logic bugs the old prompt finds.

**Live checks:**

- [x] **Planted bugs:** test PR #26 at `f22cda6`. All three security bugs (SQL injection, a missing ownership check, a card number in the log) and the wrong discount were reported, and the critic confirmed them. A stock race planted in the same PR was not reported.
- [x] **Old and new prompt compared** (2026-12-20): five runs each on the code of PR #26, locally with `gpt-6-luna`.

  | Planted or real bug | Old | New |
  |---|---|---|
  | SQL injection | 1/5 | 5/5 |
  | Missing ownership check | 3/5 | 5/5 |
  | Card number in the log | 0/5 | 5/5 |
  | Wrong discount, double charge, negative quantity | 5/5 each | 5/5 each |
  | Database rows used as dicts | 0/5 | 3/5 |
  | Stock race | 1/5 | 3/5 |

---

## After the prototype

Deliberately out of scope until Step 14 is green:

- Performance checks
- MCP tool interface (tools are plain functions until this matters)
- Testing tools that execute repo code (`npm test` etc.) — security review needed first
- GitHub App for multi-repo (design section 4, deployment options; the reusable workflow is built)
- SQLite/PostgreSQL memory
- `/ai-review` commands, auto-fix, PR metrics
