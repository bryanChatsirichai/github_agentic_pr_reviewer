# Using the reviewer on other repositories

The reviewer can review pull requests (PRs) in **any GitHub repository**. This
guide shows how to set that up.

**Terms used in this guide**

| Term | Meaning |
|---|---|
| **Target repo** | The repo whose PRs you want reviewed, e.g. your app's repo. |
| **Reviewer repo** | The repo that holds the reviewer code: this repo, or your fork of it. |
| **Caller workflow** | `.github/workflows/pr-review.yml` in the target repo, a copy of [`templates/pr-review.yml`](../templates/pr-review.yml). It runs on each PR and calls the reusable workflow. |
| **Reusable workflow** | [`.github/workflows/pr-review-reusable.yml`](../.github/workflows/pr-review-reusable.yml) in the reviewer repo. It downloads the reviewer code, runs the review, and posts the result on the target repo's PR. |
| **`your-name`** | A placeholder. Replace it with your own GitHub user name. |

## How it works: two flows

The reviewer runs in two ways. Each uses different workflow files and reads
settings from a different repo.

### Flow 1: the reviewer repo reviews its own PRs

**One file:** [`.github/workflows/self-review.yml`](../.github/workflows/self-review.yml)
in the reviewer repo.

```mermaid
flowchart TB
    A["① PR opened or new commit<br/>in the reviewer repo"]
    B["② self-review.yml<br/>• checks out the PR's own code<br/>• reads the reviewer repo's variables + secrets"]
    C["③ Runs the reviewer"]
    D["④ Review comment on the PR"]
    A --> B --> C --> D
```

It checks out the PR's own code, so a PR that changes the reviewer is reviewed
by its own changes.

### Flow 2: another repo calls the reviewer

**Two files, one in each repo:**

| File | Repo | Job |
|---|---|---|
| `.github/workflows/pr-review.yml` (copy of [`templates/pr-review.yml`](../templates/pr-review.yml)) | Target repo | Starts on a PR, reads the target repo's variables and secrets, and passes them on |
| [`.github/workflows/pr-review-reusable.yml`](../.github/workflows/pr-review-reusable.yml) | Reviewer repo | Receives the values, checks out the reviewer code from `main`, and runs the review |

```mermaid
flowchart TB
    subgraph target ["Target repo (e.g. chrome_sidebar_extension)"]
        direction TB
        T1["① PR opened or new commit"]
        T2["② pr-review.yml (caller)<br/>with: llm_provider_or_url, llm_model, log_level<br/>secrets: LLM_API_KEY"]
        T5["⑤ Review comment on the PR"]
    end
    subgraph reviewer ["Reviewer repo, read from GitHub main"]
        direction TB
        R3["③ pr-review-reusable.yml<br/>• accepts only names listed under inputs:<br/>• turns them into env vars<br/>• checks out the reviewer code from main"]
        R4["④ Runs the reviewer<br/>• downloads the target repo at the PR's commit,<br/>  so the AI can look up code outside the diff"]
    end
    T1 --> T2
    T2 -- "uses: …/pr-review-reusable.yml@main" --> R3
    R3 --> R4
    R4 --> T5
```

The reviewer repo's own variables and secrets are **not** used in this flow.
Everything comes from the target repo. The download in ④ uses the `contents: read`
permission the caller already grants, so there is nothing extra to set up.

### Side by side

| | Flow 1: self-review | Flow 2: another repo |
|---|---|---|
| Workflow files | 1: `self-review.yml` | 2: the caller in the target repo and `pr-review-reusable.yml` in the reviewer repo |
| Settings come from | The reviewer repo | The target repo |
| Reviewer code that runs | The PR's own code | The reviewer repo's `main` on GitHub |
| Adding a new setting (e.g. `LOG_LEVEL`) | Add one `env:` line | Add it to **both** files and merge the reviewer repo first (see below) |

### Adding a new setting to Flow 2

The caller can only pass values the reusable workflow lists under `inputs:`.
GitHub rejects anything else with `Invalid input, <name> is not defined in the
referenced workflow`, before the job starts. So a new setting needs three
changes, in this order:

1. **Reviewer repo, `pr-review-reusable.yml`:** add the input under `inputs:`,
   and map it in the `env:` block of the "Run PR reviewer" step, e.g.
   `LOG_LEVEL: ${{ inputs.log_level }}`.
2. **Merge that to the reviewer repo's `main`.** Callers always use the
   version on GitHub's `main`, not a local copy or another branch.
3. **Target repo, caller workflow:** pass the value, e.g.
   `log_level: ${{ vars.LOG_LEVEL }}`. Also update
   [`templates/pr-review.yml`](../templates/pr-review.yml) so
   new repos get it.

Secrets work the same way, through the `secrets:` blocks in both files.

### Moving from the old settings

Until December 2026 each provider had its own names: `MODEL_PROVIDER`,
`GOOGLE_API_KEY`, `OPENAI_MODEL` and so on. They are no longer read. **Merge the
reviewer repo's change to its `main` before any target repo uses the new
template** (fork users: click **Sync fork**). Otherwise GitHub rejects the run.

1. **In every repo, add the three new settings** from
   [this table](#for-each-target-repo). This is safe to do early. If the
   reviewer repo reviews its own PRs, add them there before opening the PR with
   the change, because that PR is reviewed by its own code.
2. **Merge the change to the reviewer repo's `main`.** From now until step 3,
   reviews fail in target repos that still have the old caller workflow.
3. **In each target repo, replace the caller workflow** with the new
   [`templates/pr-review.yml`](../templates/pr-review.yml). Fork
   users: point `uses:` at your fork again.
4. **Delete the old secrets and variables** once a review has worked.

Two provider names changed: `google` is now `google_genai`, and `claude` is now
`anthropic`. There is no default model any more, so `LLM_MODEL` is required.

## Which setup do I need?

| You are… | Use | Reviewer repo |
|---|---|---|
| The owner of this repo, setting it up on your own repos | [A. Owner setup](#a-owner-setup) | This repo |
| Anyone else | [B. Fork setup](#b-fork-setup) | Your own fork of this repo |

Don't point your repos at this repo directly if you are not its owner. Your API
key would run whatever is on this repo's `main`, and every change here would
reach you immediately. A fork lets you choose when to take updates.

## Before you start

- **Admin access to the target repo.** You need it to add secrets and change
  Actions settings.
- **GitHub Actions enabled in the target repo.** Check Settings → Actions →
  General → *Actions permissions*.
- **An API key** for one provider, e.g. OpenAI, Anthropic (Claude) or Google
  (Gemini). See [`llm-providers.md`](llm-providers.md) for help choosing a
  provider and a model.

## Where the API key goes

The rule is the same for both setups: put the API key in **the target repo**
(the repo being reviewed).

| Repo | Needs the API key? | Why |
|---|---|---|
| **Target repo** | **Yes**, plus the `LLM_MODEL`, `LLM_PROVIDER_OR_URL` and `PR_REVIEW_ENABLED` variables | Its caller workflow reads them and passes them to the reviewer. |
| **Reviewer repo** | **No** | A reusable workflow only gets the secrets and values the caller passes in. It never reads its own repo's secrets or variables. |

There is one exception. If you also want the reviewer repo to **review its own
PRs** (with its own `self-review.yml`), that repo needs the same secret and
variables too. Most fork users can skip this.

---

## A. Owner setup

How a review runs:

```mermaid
flowchart TB
    subgraph target ["Your target repo (e.g. chrome_operaGX_sidebar_extension)"]
        direction TB
        T1["① A PR is opened, reopened,<br/>or gets a new commit"]
        T2["② pr-review.yml starts<br/>and reads the API key secret"]
        T6["⑥ The review comment<br/>appears on the PR"]
    end

    subgraph reviewer ["This repo: bryanChatsirichai/github_agentic_pr_reviewer (public)"]
        direction TB
        R3["③ pr-review-reusable.yml<br/>is called"]
        R4["④ Checks out the reviewer<br/>code from main"]
        R5["⑤ Runs the review<br/>(LLM + GitHub API)"]
    end

    T1 --> T2
    T2 -- "uses: …@main" --> R3
    R3 --> R4
    R4 --> R5
    R5 -- "target repo's GITHUB_TOKEN" --> T6
```

### Once, in the reviewer repo

1. **Keep the repo public.** The reusable workflow downloads its own code using
   the target repo's token, and that token can't read other private repos.
2. **Keep the `main` ruleset active** ([`.github/rulesets/`](../.github/rulesets/)).
   Every target repo runs this repo's `main` with its API key, so only you
   should be able to change it.

### For each target repo

1. **Add the three LLM settings.** In the target repo, go to Settings →
   Secrets and variables → Actions, and add:

   | Name | Tab | Value |
   |---|---|---|
   | `LLM_API_KEY` | *Secrets* | Your provider's API key |
   | `LLM_MODEL` | *Variables* | The model name, e.g. `gpt-6-luna` |
   | `LLM_PROVIDER_OR_URL` | *Variables* | `openai`, `anthropic` or `google_genai`, or the `https://` address of another provider ([list](llm-providers.md#set-up-a-provider)) |

   All three are required. To switch provider later, change their values. The
   workflow file doesn't change.

   **Turn the reviewer on:** on the same *Variables* tab, add
   `PR_REVIEW_ENABLED` = `on` (case doesn't matter, `ON` also works). The
   reviewer is **off by default**: while the variable is unset or holds any
   other value (`true`, `yes`, `1`, a stray space…), every run shows the job as
   **Skipped** and no LLM call is made. Change it to `off` (or delete it) to
   pause reviews without touching the workflow file. It must be a variable,
   not a secret: GitHub doesn't allow secrets in `if:` conditions.

2. **Optional: choose a log level.** On the *Variables* tab, add `LOG_LEVEL` =
   `DEBUG` for detailed logs. Leave it out for INFO logs.
3. **Require approval for outside PRs.** Go to Settings → Actions → General →
   *Approval for running fork pull request workflows* and choose **Require
   approval for all external contributors**. Workflows on PRs from strangers
   then wait until you approve them.
4. **Add the caller workflow.** On a new branch, copy
   [`templates/pr-review.yml`](../templates/pr-review.yml) to
   `.github/workflows/pr-review.yml`. No edits are needed. It reads everything
   from the variables and secrets in steps 1–2.
5. **Open a PR from that branch.** The PR that adds the file triggers its own
   review, so you can [check that it works](#check-that-it-works) before
   merging. Then merge it.

---

## B. Fork setup

How a review runs (the two *edited* boxes are the only changes you make):

```mermaid
flowchart TB
    UP["Upstream: bryanChatsirichai/github_agentic_pr_reviewer"]

    subgraph target ["Your target repo"]
        direction TB
        T1["① A PR is opened, reopened,<br/>or gets a new commit"]
        T2["② pr-review.yml starts<br/>and reads your API key secret<br/><i>edited: uses: points at your fork</i>"]
        T6["⑥ The review comment<br/>appears on the PR"]
    end

    subgraph fork ["Your fork: your-name/github_agentic_pr_reviewer (public)"]
        direction TB
        R3["③ pr-review-reusable.yml<br/>is called<br/><i>edited: checkout points at your fork</i>"]
        R4["④ Checks out the reviewer<br/>code from your fork's main"]
        R5["⑤ Runs the review<br/>(LLM + GitHub API)"]
    end

    UP -. "Sync fork, when you choose" .-> fork
    T1 --> T2
    T2 -- "uses: your-name/…@main" --> R3
    R3 --> R4
    R4 --> R5
    R5 -- "target repo's GITHUB_TOKEN" --> T6
```

### Step 1: Fork the reviewer (once)

1. On GitHub, open `bryanChatsirichai/github_agentic_pr_reviewer` and click
   **Fork**. Keep the fork **public**.
2. In your fork's `main` branch, edit
   [`.github/workflows/pr-review-reusable.yml`](../.github/workflows/pr-review-reusable.yml).
   Find the step named "Check out reviewer code" and change `repository:` to
   your fork:
   ```yaml
   - name: Check out reviewer code
     uses: actions/checkout@v4
     with:
       repository: your-name/github_agentic_pr_reviewer   # ← was bryanChatsirichai/…
       ref: main
   ```
   Without this change, your fork would still download and run the upstream
   code.
3. **Recommended: protect your fork's `main`.** Go to Settings → Rules →
   Rulesets → *New ruleset* → *Import a ruleset*, and import
   [`.github/rulesets/main-branch-protection.json`](../.github/rulesets/main-branch-protection.json).
   Before importing, change `actor_id` in the file to your own GitHub user ID,
   which you can find at `https://api.github.com/users/your-name` (the `id`
   field).

### Step 2: Set up each target repo

1. Do steps 1–3 of the [owner setup's per-repo list](#for-each-target-repo):
   add the three LLM settings, turn the reviewer on, optionally choose a log
   level, and require approval for outside PRs.
2. On a new branch, copy
   [`templates/pr-review.yml`](../templates/pr-review.yml) to
   `.github/workflows/pr-review.yml`. Change the `uses:` line to your fork:
   ```yaml
   uses: your-name/github_agentic_pr_reviewer/.github/workflows/pr-review-reusable.yml@main
   ```
3. Open a PR from that branch. It triggers its own review, so you can
   [check that it works](#check-that-it-works). Then merge it.

### Getting updates from upstream

Click **Sync fork** on your fork's GitHub page whenever you want the latest
reviewer code. Your target repos use it from their next run.

After syncing, **check that the `repository:` line from Step 1.2 still points
at your fork**. If GitHub reports a conflict and offers to discard your
commits, that also discards this edit. Redo it after syncing.

---

## Check that it works

1. In the target repo, open the **Actions** tab and click the latest
   **pr-review** run.
2. Open the **Run PR reviewer** step. A successful run ends with lines like:
   ```text
   [summary] logic-reviewer: 4 LLM calls (3 lookup rounds, 12 lookups)
   [summary] critic: 3 LLM calls (1 lookup round, 2 lookups), 1 iteration
   [summary] critic result: 3 findings checked: 1 confirmed, 1 rejected, 1 uncertain
   [done] exit 0 — review posted, 7 LLM calls in total
   ```
   `skipped, nothing new` instead of `review posted` is also a success. It
   means the code hasn't changed since the last review.
3. Go back to the PR. A review comment from `github-actions` should be there.

## Troubleshooting

| What you see | Likely cause | Fix |
|---|---|---|
| No **pr-review** run appears for the PR | The PR has merge conflicts (GitHub doesn't run `pull_request` workflows on conflicted PRs), or the file isn't at `.github/workflows/pr-review.yml` | Resolve the conflicts, or check the file path |
| The run shows **Skipped** | The `PR_REVIEW_ENABLED` variable is missing, isn't `on`, or was added as a secret. Or the PR comes from a fork, which the template's `if:` skips on purpose | Add `PR_REVIEW_ENABLED` = `on` on the target repo's *Variables* tab. Fork PRs: expected, only branches inside the target repo are reviewed |
| The PR shows **Approve workflows to run** | An outside contributor opened it (setup step 3) | Expected. Approving it still won't run a review, because the job is skipped |
| The run fails right away with `Invalid input, <name> is not defined in the referenced workflow` (or `Invalid secret, …`) | The caller passes a name the reviewer repo's `main` doesn't accept: one it doesn't have yet, or an old one such as `model_provider` | New name: merge the reviewer repo change first ([Adding a new setting](#adding-a-new-setting-to-flow-2)). Old name: [move to the new settings](#moving-from-the-old-settings) |
| The run fails right away, mentioning the called workflow | The `uses:` path, owner or `@main` is wrong | Compare the `uses:` line with the template, character by character |
| **Check out reviewer code** fails | Fork users: `repository:` in your fork's reusable workflow is wrong, or the fork isn't public | Redo [Step 1.2](#step-1-fork-the-reviewer-once) |
| Log says `LLM_… not set` | The named setting is missing, misspelled, on the wrong tab (`LLM_API_KEY` is a secret, the other two are variables), or was added to the reviewer repo instead | Add it to the **target repo** with the exact name from [setup step 1](#for-each-target-repo) |
| Log says `LLM_PROVIDER_OR_URL=… can't be used` | The provider name is misspelled, is an old one (`google`, `claude`), or is a provider whose package isn't installed | Use `openai`, `anthropic` or `google_genai`, or the provider's `https://` address |
| Log says the key is invalid or the model was not found | The three LLM settings don't belong together, e.g. one was left behind when switching provider, or your account can't use that model | Check that `LLM_API_KEY`, `LLM_MODEL` and `LLM_PROVIDER_OR_URL` are all for the same provider |
| VS Code warns `Context access might be invalid` | That secret or variable doesn't exist in the repo on GitHub | Add it if it is one of the three `LLM_…` settings, or the run will fail. For `LOG_LEVEL` the warning is harmless: it is optional |
| Log says `[download] failed, reviewing without lookups` | The target repo could not be downloaded, e.g. the caller's `contents: read` was removed. The review still runs, from the diff alone | Read the reason after the `—`. Check the `permissions:` block |
| Log ends with `[failed] exit 1, nothing posted` | An error during the review. The text after `—` names it | Read that message. For a provider error, check the key and your account's quota |
| Posting fails with `403` / `Resource not accessible by integration` | The `permissions:` block was removed or changed in the caller workflow | Restore `contents: read` and `pull-requests: write` |

---

## Who can trigger a review

| Who | Triggers a review? | Why |
|---|---|---|
| The repo owner and collaborators with write access | Yes | They can push branches to the target repo |
| An outsider opening a PR from a fork | No | GitHub waits for your approval ([setup step 3](#for-each-target-repo)). If you approve it, the template's `if:` skips the job. Even if the PR removes that line, the run gets **no secrets** and a **read-only** token |
| Anyone else | No | Pushing branches and running workflows by hand both need write access |

The real protection is GitHub's own rule for fork PRs: no secrets and a
read-only token. The `if:` line only skips those runs early. It can't be the
protection, because `pull_request` runs the workflow file *from the PR*, so a
fork PR can edit it.

**Never** change the trigger to `pull_request_target`, and never add an
`issue_comment` trigger without an author check. Both run with your secrets on
PRs from outsiders.

## Good to know

| Topic | Detail |
|---|---|
| Permissions | The caller job must grant `contents: read` and `pull-requests: write`. A reusable workflow can't give itself more than the caller grants. |
| Secrets | The caller passes only `LLM_API_KEY`. Don't use `secrets: inherit`, which would pass every secret in the target repo. |
| What the AI provider receives | The PR's diff and any target repo file the reviewer looks up. A secret committed to the repo can be among them, so keep secrets out of the code. |
| Cost | One review makes several LLM calls: the last log line shows how many. See [`llm-providers.md`](llm-providers.md#cost-reference). |
| Upgrade timing | Target repos always run the reviewer repo's `main`. To control upgrades, replace `@main` in `uses:` *and* `ref: main` in the reusable checkout with the same tag or commit SHA. |
| Manual run | The **Run workflow** button only appears once the file is on the target repo's default branch. A manual run has no PR, so it only runs a smoke test that checks the GitHub token and the API key. |
| On/off | Set the target repo's `PR_REVIEW_ENABLED` variable to `on`. Unset or anything else means off (job skipped). Repos that copied the template before this switch existed keep running until they copy the new template. |
| Debug logs | Set the target repo's `LOG_LEVEL` variable to `DEBUG`. Unset means INFO. |
| Why two workflow files | The reviewer repo reviews itself with `self-review.yml`, because it runs the reviewer code from the PR, so a change to the reviewer is tested on itself. It serves other repos with `pr-review-reusable.yml`, which always runs `main`. |
