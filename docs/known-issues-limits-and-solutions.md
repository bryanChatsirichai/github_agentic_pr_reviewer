# Known issues, limits and potential solutions

Problems found while testing the reviewer, and what could fix them. Below them is a list of [smaller limits](#smaller-limits).

| # | Issue | Severity | Status |
|---|---|---|---|
| 1 | [Inline comments land on the wrong line](#1-inline-comments-land-on-the-wrong-line) | Major | Fixed |
| 2 | [Hidden memory has a size limit](#2-hidden-memory-has-a-size-limit) | Minor (rare) | Accepted |
| 3 | [Long descriptions are cut off in inline comments](#3-long-descriptions-are-cut-off-in-inline-comments) | Minor | Mitigated |
| 4 | [A finding stays open when the fix is in another file](#4-a-finding-stays-open-when-the-fix-is-in-another-file) | Major | Accepted |
| 5 | [A secret in the code is copied into the bot's comment](#5-a-secret-in-the-code-is-copied-into-the-bots-comment) | Minor | Accepted |

The numbers are fixed, because code comments refer to them.

---

## 1. Inline comments land on the wrong line

**Fixed.** On PR #12 the reviewer found all three planted bugs, but its comments landed 1 to 3 lines too high. It had to count line numbers from the diff's `@@` headers, and language models count badly.

`number_diff_lines` in `agents/reviewer_agents/factory.py` now writes the line number in front of each diff line, so the model copies it. This makes the diff about 12% longer. Checked on PR #16 (2026-12-09), which reused PR #12's file: all three comments landed on the right lines.

If wrong lines show up again, check the line before posting: move a comment on a blank line or a docstring to the nearest changed code line.

---

## 2. Hidden memory has a size limit

The bot keeps a PR's findings in a hidden block inside its own comment, next to the visible review. Each new comment holds the full memory, so it grows with the number of findings the PR has ever had, not with the number of commits.

| Limit | Value | Set by |
|---|---|---|
| Whole comment | 65,536 chars | GitHub |
| Hidden memory | 40,000 chars | `MAX_STATE_BLOCK_CHARS` (`orchestrator/memory.py`) |
| One finding's description | 1,000 chars, cut with `…` | `MAX_DESCRIPTION_CHARS` (`models/stored_finding.py`) |

That is room for about 38 findings with 600-character descriptions, or 28 with full-length ones. Normal PRs stay well below this.

**Over 40,000:** the oldest dismissed findings are dropped first. Open, reopened and fixed findings are never dropped, because the next run would report them again under a new ID. If it still doesn't fit, the run fails with `StateTooLargeError` and posts nothing.

**Over 65,536 in total:** the code doesn't check the visible review and the memory together. GitHub rejects the comment, and the run fails the same way.

**If it happens in real use:**

1. **Compress the memory** (zlib and base64 in the same block). Small change, about 2–3 times the room (estimate).
2. If that isn't enough, **move the memory to its own comment**. The two posts could then get out of sync.

Two smaller improvements can be made at any time: check the combined size before posting, and close fixed findings when the PR merges so that they can be dropped.

---

## 3. Long descriptions are cut off in inline comments

**Mitigated.** Inline comments are built from the saved copy of a finding, which is cut at a limit, so one ended mid-sentence and lost its suggested fix. The summary comment always shows the full text.

The limit went from 300 to 1,000 characters, and the prompt now asks for about 500, with the fix last. On PR #12 descriptions came out at 150–250 characters.

To remove the cut entirely, build new inline comments from the full description.

---

## 4. A finding stays open when the fix is in another file

**Accepted (2026-12-20).** The fix normally belongs in the file the finding is on, and a reply in the thread covers the other cases.

**What happens.** The reviewer reports a cross-file bug on the changed line that causes it, for example in `discount.py`, and names the file that breaks, `total.py`. If the developer fixes `total.py`, the finding stays open and keeps counting towards the overall rating.

**Why.** `skip_unchanged` in `orchestrator/recheck.py` re-checks a finding only when its own file changed. `discount.py` did not. Reproduced offline on 2026-12-19; not seen on a real PR yet.

**Workaround.** Reply in the finding's thread and say where it was fixed. If the explanation is accepted, the finding shows as dismissed, not as fixed.

**Possible fixes, if it becomes a problem.** Either way, the re-check also has to see the other file. Today it sees only the finding's own file.

| Fix | Downside |
|---|---|
| **Save the affected files with the finding**, and re-check when any of them changes (recommended) | A new saved field. Works only if the reviewer names the files |
| **Re-check every open finding on each push, with the lookup tools** | More LLM calls on every push |

---

## 5. A secret in the code is copied into the bot's comment

**Accepted (2026-12-20).** The secret is already in the PR's commits, so it has to be replaced either way.

**What happens.** The bot saves the reported line and up to 3 lines on each side in its hidden memory. When a finding points at a hard-coded key, the key is saved too. GitHub hides the block on the page, but anyone who can read the PR can read it. The prompt tells the reviewer not to repeat a secret's value, but our code copies these lines, not the AI. Reproduced offline on 2026-12-19.

**Impact.** Small: the secret was already in the PR, and has to be replaced either way. But the copy stays after the code is cleaned up.

**Possible fix, if it becomes a problem.** Mask values that look like keys before saving. The re-check searches for the saved lines in the new code, so it must still find them after masking.

---

## Smaller limits

Accepted for now.

| Limit | Impact and mitigation |
|---|---|
| Provider errors outside `ModelError` | LangChain maps most provider errors to `langchain_core.exceptions.ModelError`, but not HTTP 409, 413 and 422 (OpenAI, Anthropic and Google), a failed connection (Google), or, from an OpenAI-compatible address, HTTP 402 (out of credit) and an error sent with status 200. In the reviewer's tool stage these fall back to the diff alone; in any other LLM call they end the run with a traceback, nothing posted |
| Lookups see one repo at one commit | No git history, other repos, installed packages or submodules; Git LFS files show as pointer text |
| Secrets committed to the reviewed repo | The reviewer can read them like any other file and send them to the LLM provider. A finding next to one also copies it into the bot's comment ([issue 5](#5-a-secret-in-the-code-is-copied-into-the-bots-comment)) |
| A finding the critic wrongly rejects cannot be brought back | It is not reported again on that PR, even if the code changes. The folded list shows it once with the reason |
| A serious bug can be labelled weak | It is only in the folded list and does not affect the rating |
| A label is never updated | Later code can make a suggestion easier to prove, but it stays a suggestion until fixed or dismissed |
| The AI sets the severity | A similar bug can be medium on one PR and low on another, which changes the rating. The prompt defines each level; whether that is enough is not known yet |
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
| Threads are not resolved automatically | `GITHUB_TOKEN` is refused `resolveReviewThread`; the bot replies and the developer resolves. Fix if wanted: a GitHub App token for the resolve only ([design, section 11.2](agentic-pr-review-system-design.v1.md#112-inline-review-threads-step-9b)) |
| Outdated threads stay where they were | A finding whose code moved keeps its thread on the old line; not re-posted |
| Replies are read on the next run with new code | No `issue_comment` trigger yet |
| PR comments listed up to three times per run | Cheap; could be merged |
| Dismissals saved before 2026-11-01 | Show the label without the "explained by" line |
| Dedupe misses heavy rewordings at a moved line | A duplicate may be filed |
| Fork PRs | No secrets and a read-only token: no review, no state |
| Pushes made with `GITHUB_TOKEN` | Start no workflow run; reviewed on the next human push |
| Per-PR findings | A dismissal on PR B is not carried to PR A when B merges into A |
| API caps | Compare lists ≤ 300 files (treated as full), PR files ≤ 3,000; `patch` may be missing for large or binary files; file contents over 1 MB unreadable |
| Unpinned reviewer version | Callers run the reviewer from `main`; pinning changes both `@main` and the checkout `ref` |
