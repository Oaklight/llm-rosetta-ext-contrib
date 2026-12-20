# cloudflare_workers_ai

Cloudflare Workers AI: serverless GPU inference on an OpenAI-compatible endpoint.

| Provides |
|---|
| `cloudflare_workers_ai--chat_completions` — chat, tool calls, streaming |
| `cloudflare_workers_ai--embeddings` — text embeddings |
| `cloudflare_workers_ai--open_responses` — Responses API, GPT-OSS models only |

Maturity: beta. Live verification: done 2026-12-20 (see below).

## Setup

Two credentials are needed:

- an API token with `Workers AI - Read` and `Workers AI - Edit` (the shim reads `CLOUDFLARE_API_TOKEN`, or the provider's `api_key`);
- the account id, declared as the `account_id` form field.

### Get the API token and account id

Steps from the Workers AI REST API guide (read 2026-12-20):

1. In the Cloudflare dashboard, open the **Workers AI** page: <https://dash.cloudflare.com/?to=/:account/ai/workers-ai>.
2. Select **Use REST API**.
3. Under the token step, select **Create a Workers AI API Token**, review the prefilled permissions, select **Create API Token**, then **Copy API Token**. Save the value; the token stays listed under **My Profile > API Tokens**, where it can be managed.
4. Under **Get Account ID**, copy the **Account ID**.

To build the token by hand instead of using the template (My Profile > API Tokens > Create Token > Create Custom Token), grant it `Workers AI - Read` and `Workers AI - Edit` on the account. Name it after its use, for example `llm-rosetta-ext`, so it can be revoked without guessing.

Put the values in the gateway environment, never in a file inside this extension:

```
CLOUDFLARE_API_TOKEN=<the token>
CLOUDFLARE_ACCOUNT_ID=<the account id>
```

The gateway reads `CLOUDFLARE_API_TOKEN` only. `CLOUDFLARE_ACCOUNT_ID` is not read by the gateway; use it to build the provider's `base_url` (below).

To check the pair before configuring the gateway, run this with both variables set (it prints the model list status, not the token):

```bash
curl -s -o /dev/null -w '%{http_code}\n' \
  -H "Authorization: Bearer $CLOUDFLARE_API_TOKEN" \
  "https://api.cloudflare.com/client/v4/accounts/$CLOUDFLARE_ACCOUNT_ID/ai/models/search?per_page=1"
```

`200` means the token and account id match. Any other status means the pair or the token permissions need a second look; the response body carries Cloudflare's error code (see the Workers AI errors page).

The account id is part of the URL, and the gateway does not expand placeholders in `base_url`. Each lane ships `https://api.cloudflare.com/client/v4/accounts/ACCOUNT_ID/ai/v1`; set the provider's `base_url` with your real account id. For model discovery, also set the provider's `models_path` to `https://api.cloudflare.com/client/v4/accounts/<id>/ai/models/search` (the chat, embeddings and Responses lanes all filter that catalogue; see below).

## Live verification (2026-12-20)

Probed with a Workers Free plan account token, from this machine, against `https://api.cloudflare.com/client/v4/accounts/<account>/ai/v1`:

| Call | Model | Result |
|---|---|---|
| `POST /chat/completions` (non-stream) | `@cf/meta/llama-3.3-70b-instruct-fp8-fast` | 200, `usage` incl. `neurons` |
| `POST /chat/completions` (stream) | same | 200; SSE stream; two `finish_reason: stop` chunks; every chunk carries a `usage` object (per-chunk increments, zero on most) |
| tool call, `tool_choice: auto` | same | 200, `finish_reason: tool_calls`, `tool_calls[].function.arguments` |
| tool-result round trip (assistant `content: null`) | same | **400** `code 5006`; works with `content: ""` — the lane repairs this for you |
| `tool_choice: "required"` | same | 200 |
| parallel tool calls | same | model answered with the calls as a JSON array in `content`, not as `tool_calls` — model behaviour, not the API's |
| reasoning model | `@cf/zai-org/glm-4.7-flash` | 200; `message.reasoning` and `message.reasoning_content` both carry the trace, `stop_reason` is a numeric id |
| reasoning model, paid-only | `@cf/deepseek-ai/deepseek-v4.1-flash-1017` | **403** `code 5035` (needs Workers Paid) |
| `POST /embeddings` | `@cf/baai/bge-m3` | 200, `data[].embedding` float list (1024 dims for bge-m3); no `usage` object in the response |
| `POST /embeddings` | `@cf/google/embeddinggemma-2` | 400 `code 5006` (multimodal-only input schema; excluded from the lane) |
| `POST /responses` | `@cf/openai/gpt-oss-20b` | 200; `output` items of type `reasoning` and `message`; `usage` has `input_tokens`/`output_tokens` and `neurons` |
| `POST /responses` | `@cf/meta/llama-3.3-70b-instruct-fp8-fast` | 400 (Responses is GPT-OSS-only) |
| `POST /rerank` | — | **no route** (`code 7000`); rerank exists only on the native `/ai/run` endpoint with a different body (`query`/`contexts`), not as an OpenAI-shaped route |
| `POST /images/generations`, `POST /audio/speech` | — | **no route** (`code 7000`); image/audio models are only on the native `/ai/run` endpoint |
| `GET /ai/v1/models` | — | 405 (`code 7001` "GET not supported"); discovery is `/ai/models/search` only |
| `GET /ai/models/search` | — | 200; 350 total, 54 returned without filters; `result_info.total_count` is 350. Entries carry `task.name`, `properties[]` (incl. `context_window`, `price`, `function_calling`, `reasoning`, `vision`, `require_workers_paid`) |

Errors observed: `5006` (400, bad input), `5007` (400, no such model), `8007` (400, e.g. `temperature` out of range — must be within `[0, 2]`), `7000`/`7001`/`7003` (400/405/404, routing), `5035` (403, model needs Workers Paid), `10000` (401, bad token), `3036` (429, daily free allocation — see quota). `max_tokens` and `max_completion_tokens` are both accepted.

### Quirks

- **Assistant `content: null` is rejected** (HTTP 400). The OpenAI shape uses `content: null` for assistant turns carrying only `tool_calls`; Workers AI requires a string. The lane's `post_ir_transforms` rewrite a null assistant `content` to `""` on the outgoing body.
- **Streaming emits two `finish_reason: stop` chunks**, the first with a zero usage object, the later with the cumulative one; per-chunk `usage` is present on every chunk (mostly zeros). Do not sum them.
- **`neurons` rides on `usage`** on both chat and Responses responses — it is the only metered signal the API returns.
- **Free vs paid models**: the search catalogue marks paid-gated models with `properties[].require_workers_paid == "true"` (text-gen examples: `@cf/thinkingmachines/inkling-2-small`, `@cf/deepseek-ai/deepseek-v4.1-flash-1214`, `@cf/deepseek-ai/deepseek-v4.1-flash-1017`, `@cf/zai-org/glm-5.3`). These answer 403/`5035` on a Free plan. The model-list transform keeps them on purpose — the picker cannot express a plan gate and paid accounts need the list; free-plan callers see the 403.
- **`/ai/v1/models` does not exist**; discovery must use the search endpoint with `page`/`per_page` (`per_page=100` returned 54 of `total_count` 350 with no obvious way to page further — treat the catalogue as best-effort).
- **GraphQL analytics is not usable with this token**: `aiInferenceAdaptiveGroups` answers "not authorized for that account" — reading analytics needs an `Account Analytics: Read` token permission, which this extension does not require or create.
- **`/responses` is GPT-OSS only**; other models fail with HTTP 400.

## Lanes

| Lane | Format | Notes |
|---|---|---|
| `cloudflare_workers_ai--chat_completions` | chat_completions | stream + non-stream, tool calls; repairs null assistant `content` |
| `cloudflare_workers_ai--embeddings` | openai (embeddings) | Text Embeddings task only; multimodal embedding models rejected upstream |
| `cloudflare_workers_ai--open_responses` | open_responses | GPT-OSS models only |

Decisions: not applicable — Workers AI has no decision-style API; the nearest things (text classification, `@cf/baai/bge-reranker-base`) are not that format. Rerank: reachable only via the native `/ai/run` route in a Cloudflare-specific body shape, not via an OpenAI-shaped `/rerank`; no lane is declared.

## Quota

Workers AI gives every account 10,000 neurons per day, reset at 00:00 UTC (pricing docs, read 2026-12-20). There is **no keyed endpoint for the remaining balance**; the remaining neurons are visible only in the dashboard and in the GraphQL analytics dataset, which a Workers AI token cannot read without an extra analytics permission (verified 2026-12-20: "not authorized for that account"). The per-response `usage.neurons` is the only programmatic signal.

The lane therefore declares an **in-band** quota probe: never polled, it only classifies an inference refusal. HTTP 429 with code `3036` ("daily free allocation") demotes the credential with a cooldown to the next 00:00 UTC; any other 429 gets a 60-second cooldown. A 5035 (model needs Workers Paid) is a `request` error class, not a credential or quota signal.

`error_class_rules`: `3023` (account blocked, 403) → credential; `5035` (model needs paid plan, 403) → request. `3036` is deliberately **not** a credential rule — it is the quota probe's job.

## What this extension does not do

- No rerank, image, audio or native-`/ai/run` lanes: those endpoints are native-shape only; adding them would need a core format or transport, not a shim (follow-up, not done here).
- No per-model plan gating in the picker (the `require_workers_paid` property exists in the catalogue but the transform contract cannot express it) — a core change would be needed to surface it.
- The account-id-in-URL ergonomics: the gateway does not expand placeholders in `base_url`, so the operator pastes the id into the provider config (or sets `base_url` with it). A core feature that templated `base_url` from a declared field would retire the placeholder; not implemented, documented instead.

## Tests

`python -m pytest packages/cloudflare_workers_ai -q` — offline, synthetic fixtures modelled on the live shapes above: lane registration, credential fields, quota declaration and in-band classification (incl. malformed bodies), model-list transforms for all three lanes, the null-assistant-content repair, error classification. Streaming, tool calls and the network path are exercised live, not in CI.
