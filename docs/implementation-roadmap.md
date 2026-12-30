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

The reviewer can search and read the repo at the PR's head commit, so it finds bugs a change causes in other files. How it works: [finding pipeline](finding-pipeline.md#looking-up-code). Why it is built this way: design section 10.

**Verified (2026-12-18), with `gpt-6-luna`:**

- **A made-up cross-file bug:** missed in 4 of 4 runs without tools, found in 4 of 4 with them.
- **PR #17** (11 files): three real bugs across its reviews, all fixed. First run: 3 rounds, 12 lookups, 52 s, 86,879 input tokens, 4 LLM calls.
- **PR #19:** a real problem found by reading two files the PR did not touch. 6 rounds, 21 lookups, 30 s, 141,552 input tokens, 7 LLM calls.
- **`chrome_sidebar_extension` PR #10:** works through the reusable workflow. 3 rounds, 9 lookups, 21 s, 17,933 input tokens, 4 LLM calls, no findings.

**Follow-ups:**

- [ ] Lower the limits once more PRs show what is needed. Highest so far: 10 rounds and 33 lookups (PR #25).
- [ ] Try Google and Claude with tools.

### [x] Step 12 — Critic (verification loop)

A second AI agent checks every new finding against the code before it is posted. Findings it is uncertain about go back to the reviewer, and then to the critic once more. How it works: [finding pipeline](finding-pipeline.md#the-critic).

**Changed from the plan:** the reviewer answers the critic's doubts in a small node of its own, because dedupe would drop a repeated finding. The critic runs at most 2 times instead of 3. Rejected findings are listed in a folded part of the comment, so readers can notice a wrong rejection.

**Verified:**

- **PR #21** (2026-12-18, 16 files, `gpt-6-luna`, 62 s): a real bug confirmed, naming the line. Reviewer: 5 LLM calls, 4 rounds, 26 lookups, 171,710 input tokens. Critic: 4 LLM calls, 2 rounds, 7 lookups, 60,278 input tokens.
- **Test PR #26** (2026-12-19): the loop settled an uncertain finding, with 9 more LLM calls. The first "uncertain" was forced with a temporary line in the critic's prompt. The run also showed the reviewer keeping back facts that did not settle a doubt, so it now reports every fact.
- **Test PR #27** (2026-12-20): two false findings rejected, naming the lines that rule them out, and not reported again on the next push. The reviewer had been told to report false findings; the critic was not changed. Three findings that depend on code outside the repo rightly stayed uncertain.

**Follow-up:**

- [ ] After about 10 real reviews with findings, how often was the critic uncertain, and how often did the second check settle it? Keep the limit at 2, or set it to 1. So far the second check settled 1 of 4; for the other three, the answer was not in the repo.

### [x] Step 13 — Judge + confidence policy

One place decides how each finding is shown and what the PR's overall rating is. The rules: [finding pipeline](finding-pipeline.md#the-judge).

**Changed from the plan:** the judge is plain code instead of an AI agent, and does not adjust the confidence. The suggestion threshold is 0.70 instead of 0.75. Weak findings are folded instead of hidden. The judge also sets the overall rating, which the reviewer AI did before.

**Verified:**

- **Test PR #23:** three planted bugs labelled normal, with inline comments on the right lines, and `request_changes`. One had confidence 0.84, so the critic's answer came first. After the fixes, all three showed as fixed, and a new low-severity finding gave `comment`.
- **PR #22** (30 files): no findings, `approve`.
- **Test PR #27** (2026-12-20): ❗ Issue and 💡 Suggestion display properly in the summary and the inline comments, and weak findings are only in the folded list.

### [x] Step 14 — Security review

The existing reviewer also checks security: injection, access control and exposed data. Its prompt now defines each severity and confidence level too.

**Changed from the plan:** one reviewer instead of separate logic, security and testing reviewers in parallel, because logic and security need the same diff and lookups, and every extra reviewer adds its own token cost. The testing reviewer is dropped.

**Verified (2026-12-20):** the old and new prompts compared on the planted and real bugs of test PR #26, five runs each, locally with `gpt-6-luna`.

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
