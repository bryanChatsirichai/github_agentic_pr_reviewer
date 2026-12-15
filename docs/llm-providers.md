# LLM Provider Options

The reviewer works with Google (Gemini), OpenAI and Anthropic (Claude). The model is a config value, so the choice can be changed at any time.

> **Disclaimer**
>
> - **Prices and limits change often.** Everything marked "checked" was read from the providers' own pages on **2026-12-15**. Check the [official pages](#official-pages) before you rely on it.
> - **Cost figures are estimates**, not quotes. Your bill depends on PR size, on how much the AI looks up, and on caching. Set a spending limit with your provider.
> - **Your code is sent to the provider:** the PR's diff and any file the reviewer looks up. On Gemini's **free tier**, Google uses that content to improve its products; on the paid tier it does not. Don't use the free tier for private code unless that is acceptable.
> - **Verdicts are this project's own experience** from October to December 2026, not benchmarks.

## Models and prices

USD per 1M tokens, standard rates, checked 2026-12-15.

| Model | Input | Output | Free tier | Verdict |
|---|---|---|---|---|
| `gpt-6-luna` | $0.10 | $0.50 | No | **Recommended for paid use.** The only model tried with code lookups so far |
| `gpt-5.6-luna` (OpenAI default) | $0.20 | $1.20 | No | Works, but costs twice as much as `gpt-6-luna` |
| `gpt-5.4-mini` | $0.75 | $4.50 | No | A quality step up from `gpt-5.6-luna`, at several times the price |
| `gemini-3.5-flash-lite` (Google default) | $0.30 | $2.50 | Yes | **Recommended for free development.** About 5 s per call, follows format instructions |
| `gemini-3.8-flash` | $0.75, **$1.50 from 2027-01-01** | $3.75, **$7.50 from 2027-01-01** | Yes | Too slow on the free tier: 50 s to 2 min per call, and it ignored format instructions |
| `claude-haiku-4-5` (Claude default) | $1.00 | $5.00 | No | Not tried with code lookups. Anthropic only promised to keep it until 2026-10-15, so it may be retired with 60 days' notice |
| `claude-haiku-5-5` | $0.10; $0.50 above 100K tokens | $0.50; $2.50 above 100K tokens | No | Not tried with code lookups. A tenth of the price of Haiku 4.5 for prompts up to 100K tokens |
| `claude-sonnet-5-5` | $2.00 | $10.00 | No | Not tried with code lookups. For when review quality matters more than cost |

- **Long prompts:** above 272K input tokens, both Luna models charge 2x for input and 1.5x for output.
- **Free-tier limits:** Google no longer publishes daily limits per model; [AI Studio](https://aistudio.google.com/) shows yours. In October 2026 this project saw about 500 requests a day on `gemini-3.5-flash-lite` and about 20 on `gemini-3.8-flash`. Anthropic has no free tier and gives new accounts no free credits.
- **DeepSeek** was considered in October 2026 and not wired up. The model looked at then has since been replaced.

## Switching providers

`MODEL_PROVIDER` picks the provider (`agents/llm.py`). It is required and case-insensitive: if it is unset or unknown, the run logs an error and exits 1.

| `MODEL_PROVIDER` | Key (required) | Model (optional) | Default model |
|---|---|---|---|
| `google` | `GOOGLE_API_KEY` | `GOOGLE_MODEL` | `gemini-3.5-flash-lite` |
| `openai` | `OPENAI_API_KEY` | `OPENAI_MODEL` | `gpt-5.6-luna` |
| `claude` | `ANTHROPIC_API_KEY` | `CLAUDE_MODEL` | `claude-haiku-4-5` |

- **Locally:** set them in `.env`.
- **In CI:** keys are repo *secrets*; the provider and the model names are repo *variables*. Repos that call the reusable workflow pass them on as inputs (see [`templates/pr-review-caller.yml`](../templates/pr-review-caller.yml)).

With all three keys in place, changing `MODEL_PROVIDER` is the only step needed to switch.

## Cost reference

The reviewer can look up code before it answers, so one review makes several LLM calls. A measured example, PR #17 (11 files, `gpt-6-luna`): 4 calls, 86,879 input tokens (65% cached) and 5,350 output tokens, which comes to **about $0.01**.

The same token counts at other models' prices, without caching:

| Model | One review like PR #17 |
|---|---|
| `gpt-6-luna` | $0.01 |
| `claude-haiku-5-5` | $0.01 |
| `gpt-5.6-luna` | $0.02 |
| `gemini-3.5-flash-lite` | $0.04, or free within the daily limit |
| `gemini-3.8-flash` | $0.09, $0.17 from 2027-01-01 |
| `claude-haiku-4-5` | $0.11 |
| `claude-sonnet-5-5` | $0.23 |

This is a rough comparison: each model counts tokens differently and may look up more or less code.

- **Free tiers count calls, not reviews.** Four calls use up four requests of the daily limit.
- **Re-checks add calls:** one per earlier finding in a changed file, and one per finding a developer explained.
- **Caching:** repeated input costs a tenth of the normal price or less. OpenAI cached it automatically in our runs. Claude needs it switched on (`cache_control`), which this project does not do yet. Not checked for Google.

## Gateway option: OpenCode Console (not wired up)

[OpenCode Console](https://opencode.ai/docs/zen/) (called Zen when it was evaluated in October 2026) gives access to all three providers with one API key. It would be a fourth `MODEL_PROVIDER`, with its own `base_url`. The LangChain classes used here have not been tried against it.

- **Price:** the providers' own prices, plus 4.6% + $0.31 on each credit purchase.
- **No free tier for this use:** its free chat models only work inside OpenCode.
- **Data retention:** 30 days for OpenAI and Anthropic requests, up to 55 days for Google.
- **OpenCode Go** (subscription from $10/month) is meant for interactive coding agents, not for this.

**Verdict:** convenient if you want a single key, but not cheaper.

## Official pages

| Provider | Prices | Limits and retirement dates |
|---|---|---|
| Google | [Pricing](https://ai.google.dev/gemini-api/docs/pricing) | [Rate limits](https://ai.google.dev/gemini-api/docs/rate-limits) · [Deprecations](https://ai.google.dev/gemini-api/docs/deprecations) |
| OpenAI | [Pricing](https://developers.openai.com/api/docs/pricing) | [Rate limits](https://developers.openai.com/api/docs/guides/rate-limits) · [Deprecations](https://developers.openai.com/api/docs/deprecations) |
| Anthropic | [Pricing](https://platform.claude.com/docs/en/about-claude/pricing) | [Deprecations](https://platform.claude.com/docs/en/about-claude/model-deprecations) |
