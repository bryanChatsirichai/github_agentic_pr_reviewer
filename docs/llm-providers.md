# LLM providers: setup and models

The reviewer has no built-in provider or model. You choose both with three settings, and switching never needs a code change.

> **Your code is sent to the provider you choose:** the PR's diff and any file the reviewer looks up. On Gemini's **free tier**, Google also uses it to improve its products, so don't use that tier for private code unless that is acceptable.

## Set up a provider

### 1. Pick a provider

| Provider | `LLM_PROVIDER_OR_URL` | `LLM_MODEL`, for example | API key | Tried with this reviewer? |
|---|---|---|---|---|
| **OpenAI** (recommended) | `openai` | `gpt-6-luna` | [Get key](https://platform.openai.com/api-keys) | Yes, including code lookups |
| **Google (Gemini)** | `google_genai` | `gemini-3.5-flash-lite` | [Get key](https://aistudio.google.com/apikey) | Yes, but not with code lookups |
| **Anthropic (Claude)** | `anthropic` | `claude-haiku-5-5` | [Get key](https://platform.claude.com/settings/keys) | No |
| **DeepSeek**, through OpenRouter | `https://openrouter.ai/api/v1` | `deepseek/deepseek-v4.1-flash` | [Get key](https://openrouter.ai/settings/keys) | No. [Read this first](#deepseek) |
| **xAI (Grok)** | `https://api.x.ai/v1` | `grok-4.7` | [Get key](https://console.x.ai) | No |
| **Groq** | `https://api.groq.com/openai/v1` | `openai/gpt-oss-120b` | [Get key](https://console.groq.com/keys) | No |
| **Any other** | Its `https://` address | As the provider spells it | | No. [Check what it needs](#using-another-provider) |

### 2. Add the three settings

All three are required, with the same names in both places:

- **On GitHub:** in the repo whose PRs are reviewed, go to Settings → Secrets and variables → Actions. Add `LLM_API_KEY` as a **secret**, and `LLM_MODEL` and `LLM_PROVIDER_OR_URL` as **variables**. The [multi-repo guide](multi-repo-integration.md#for-each-target-repo) has the full setup, including how to turn the reviewer on.
- **Locally:** put all three in `.env`.

Example `.env` for OpenAI:

```bash
LLM_API_KEY=your-openai-key
LLM_MODEL=gpt-6-luna
LLM_PROVIDER_OR_URL=openai
```

Example `.env` for DeepSeek through OpenRouter:

```bash
LLM_API_KEY=your-openrouter-key
LLM_MODEL=deepseek/deepseek-v4.1-flash
LLM_PROVIDER_OR_URL=https://openrouter.ai/api/v1
```

### 3. Test it

Do this locally whenever you change the provider or the model. Both checks connect to GitHub first, so `.env` also needs `GITHUB_TOKEN` (e.g. from `gh auth token`) and `GITHUB_REPOSITORY` (`owner/repo`).

```bash
# Quick check: connects to GitHub, then makes one small LLM call. Posts nothing
uv run python -m orchestrator.main

# Full check: reviews PR 123 and posts the result on it, so use a test PR
uv run python -m orchestrator.main --pr 123 --event opened
```

| The log says | Meaning |
|---|---|
| `[done] exit 0` | It worked. Only the full check shows that the model can look up code and return a valid review |
| `[tool] no review with lookups, reviewing from the diff only` | Code lookups failed, so the review used the diff alone. Try another model |
| `LLM_… not set` | That setting is missing |
| `LLM_PROVIDER_OR_URL=… can't be used` | The provider name is wrong. Use a value from step 1 |
| Invalid key, or model not found | The three settings don't belong to the same provider |

### Good to know

- **To switch provider, change all three settings.** With OpenRouter, you only change `LLM_MODEL`.
- **Only use an address you trust.** Your key and code go there. `http://` addresses are rejected, because they are not encrypted.
- **Don't put a password or token in the address.** It is printed in the Actions log, which anyone can read on a public repo.

## DeepSeek

**Use DeepSeek through OpenRouter, as shown above. Don't use DeepSeek's own API (`https://api.deepseek.com`): most reviews would fail.** According to its docs (checked 2026-12-16):

- **The review format isn't supported.** The reviewer asks for output that follows a JSON schema. DeepSeek's [chat API](https://api-docs.deepseek.com/api/create-chat-completion/) accepts only plain text or plain JSON.
- **Code lookups fail.** DeepSeek thinks before it answers by default, and [expects those thoughts back](https://api-docs.deepseek.com/guides/thinking_mode) with each lookup result. The reviewer doesn't send them.

On OpenRouter, many companies host the DeepSeek models, and most of them support both: 30 of 32 for `deepseek-v4.1-flash` on 2026-12-16. OpenRouter [prefers the ones that do](https://openrouter.ai/docs/guides/routing/provider-selection).

- **Your code goes to whichever company OpenRouter picks.** You can limit which ones in its [privacy settings](https://openrouter.ai/settings/privacy).
- **The price depends on that company too.**

## Using another provider

It needs three things:

1. An **OpenAI-compatible chat API** at an `https://` address.
2. **Tool calls**, so the model can look up code.
3. **JSON-schema output** (`response_format` with `json_schema`), so the review can be read. Plain JSON mode is not enough.

Points 2 and 3 often depend on the model. Groq, for example, offers JSON-schema output [on some models only](https://console.groq.com/docs/structured-outputs). OpenRouter has a [list of models that support both](https://openrouter.ai/models?supported_parameters=structured_outputs,tools).

## Models and prices

USD per 1M tokens, standard rates, checked 2026-12-15 (DeepSeek and Grok: OpenRouter's prices, 2026-12-16). **Prices change often**, so check the [official pages](#official-pages). "Per review" is an estimate for a PR like [#17](#cost-reference), without caching.

| Model | Input | Output | Per review | Verdict |
|---|---|---|---|---|
| `gpt-6-luna` | $0.10 | $0.50 | $0.01 | **Recommended for paid use.** The only model tried with code lookups so far |
| `gpt-5.6-luna` | $0.20 | $1.20 | $0.02 | Works, but costs twice as much as `gpt-6-luna` |
| `gpt-5.4-mini` | $0.75 | $4.50 | $0.09 | A quality step up from `gpt-5.6-luna`, at several times the price |
| `gemini-3.5-flash-lite` | $0.30 | $2.50 | $0.04, or free | **Recommended for free development.** About 5 s per call, follows format instructions |
| `gemini-3.8-flash` | $0.75, **$1.50 from 2027-01-01** | $3.75, **$7.50 from 2027-01-01** | $0.09, then $0.17, or free | Too slow on the free tier: 50 s to 2 min per call, and it ignored format instructions |
| `claude-haiku-5-5` | $0.10; $0.50 above 100K tokens | $0.50; $2.50 above 100K tokens | $0.01 | Not tried. A tenth of the price of Haiku 4.5 for prompts up to 100K tokens |
| `claude-haiku-4-5` | $1.00 | $5.00 | $0.11 | Not tried. May be retired with 60 days' notice: Anthropic only promised to keep it until 2026-10-15 |
| `claude-sonnet-5-5` | $2.00 | $10.00 | $0.23 | Not tried. For when review quality matters more than cost |
| `deepseek/deepseek-v4.1-flash` | about $0.05 | about $0.48 | $0.01 | Not tried. Price varies by host |
| `deepseek/deepseek-v4-pro-0813` | about $0.66 | about $1.98 | $0.07 | Not tried. Price varies by host |
| `grok-4.7` | $2.00 | $6.00 | $0.21 | Not tried |

- **Verdicts are this project's own experience** from October to December 2026, not benchmarks.
- **Long prompts cost more:** above 272K input tokens, both Luna models charge 2x for input and 1.5x for output.
- **Free tier:** only Google has one here. [AI Studio](https://aistudio.google.com/) shows your daily limit. In October 2026 this project saw about 500 requests a day on `gemini-3.5-flash-lite` and about 20 on `gemini-3.8-flash`.

## Cost reference

One review makes several LLM calls, because the reviewer can look up code before it answers. Measured on PR #17 (11 files, `gpt-6-luna`): 4 calls, 86,879 input tokens (65% cached) and 5,350 output tokens, **about $0.01**.

- **Your cost will differ.** It depends on PR size, on how much the model looks up, and on how it counts tokens. Set a spending limit with your provider.
- **Free tiers count calls, not reviews.** Four calls use up four requests of the daily limit.
- **Re-checks add calls:** one per earlier finding in a changed file, and one per finding a developer explained.
- **New findings add calls:** at least two, for the critic that checks them. PR #17 was measured before the critic existed. With it, PR #21 (16 files, one new finding) took 9 calls and 231,988 input tokens, of which the critic used 4 calls and 60,278 tokens.
- **Uncertain findings add more:** the reviewer looks up the critic's doubt and the critic checks again, at least four calls. On test PR #26, one uncertain finding added 9.
- **Caching:** repeated input costs a tenth of the normal price or less. OpenAI cached it automatically in our runs. Claude needs it switched on (`cache_control`), which this project does not do yet. Not checked for Google.

## Gateways: one key for many providers

With a gateway, you switch between models from different companies by changing only `LLM_MODEL`. The trade-off is that your code passes through one more company. Neither has been tried with this reviewer.

| | [OpenRouter](https://openrouter.ai/docs/faq) | [OpenCode Console](https://opencode.ai/docs/zen/) |
|---|---|---|
| Models | Over 400, including OpenAI, Anthropic, Google, DeepSeek and xAI | OpenAI, Anthropic and Google |
| Price | The providers' own prices, plus 5.5% (at least $0.80) when you buy credits by card | The providers' own prices, plus 4.6% + $0.31 per credit purchase |
| Data kept | Doesn't log prompts by default. The company running the model has its own rules | 30 days for OpenAI and Anthropic, up to 55 days for Google |
| Free models | Some, with a daily limit | Only inside OpenCode, not for this reviewer |

## Official pages

| Provider | Prices | Limits and retirement dates |
|---|---|---|
| OpenAI | [Pricing](https://developers.openai.com/api/docs/pricing) | [Rate limits](https://developers.openai.com/api/docs/guides/rate-limits) · [Deprecations](https://developers.openai.com/api/docs/deprecations) |
| Google | [Pricing](https://ai.google.dev/gemini-api/docs/pricing) | [Rate limits](https://ai.google.dev/gemini-api/docs/rate-limits) · [Deprecations](https://ai.google.dev/gemini-api/docs/deprecations) |
| Anthropic | [Pricing](https://platform.claude.com/docs/en/about-claude/pricing) | [Deprecations](https://platform.claude.com/docs/en/about-claude/model-deprecations) |
| DeepSeek, through OpenRouter | [Models and prices](https://openrouter.ai/deepseek) | [Limits and fees](https://openrouter.ai/docs/faq) |
