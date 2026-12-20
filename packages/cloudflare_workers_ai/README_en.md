# <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@latest/icons/workersai.svg" alt="cloudflare_workers_ai logo" height="40"> cloudflare_workers_ai

English | [中文](README_zh.md)

Cloudflare Workers AI: serverless GPU inference on an OpenAI-compatible endpoint, plus a Clef decision-model lane on the native `/ai/run` route.

| Provides |
|---|
| `cloudflare_workers_ai--chat_completions` — chat, tool calls, streaming |
| `cloudflare_workers_ai--embeddings` — text embeddings |
| `cloudflare_workers_ai--open_responses` — Responses API, GPT-OSS models only |
| `cloudflare_workers_ai--clef` — Clef decision models (System One wire format) |

Maturity: beta. Live verification: done 2026-12-20 (see below). The Clef decisions lane is experimental: the request path is verified live, the response path carries a known core limitation (see below).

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

The account id is part of the URL, and the gateway does not expand placeholders in `base_url`. The OpenAI-compatible lanes ship `https://api.cloudflare.com/client/v4/accounts/ACCOUNT_ID/ai/v1`; the decisions lane ships `https://api.cloudflare.com/client/v4/accounts/ACCOUNT_ID/ai` (no `/ai/v1`). Set the provider's `base_url` with your real account id in each. For model discovery, also set the provider's `models_path` to `https://api.cloudflare.com/client/v4/accounts/<id>/ai/models/search` (the chat, embeddings and Responses lanes all filter that catalogue; see below).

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
| `cloudflare_workers_ai--clef` | systemone (decisions) | experimental; `@cf/cloudflare/clef` only; see *Decisions lane* below |

Rerank: reachable only via the native `/ai/run` route in a Cloudflare-specific body shape, not via an OpenAI-shaped `/rerank`; no lane is declared.

## Decisions lane (`cloudflare_workers_ai--clef`)

Workers AI serves Cloudflare's **Clef** decision models natively at `POST https://api.cloudflare.com/client/v4/accounts/<account>/ai/run/@cf/cloudflare/clef`. The wire format is the TypeSafe System One format — the same one the core's `systemone` decision format converts to and from — so the lane declares `format: systemone` and needs no dialect shim. Unlike the other lanes, the base URL has **no** `/ai/v1` suffix, and the account id placeholder works the same way. The route is the native path, not the OpenAI-compatible one: `/ai/v1/chat/completions` rejects decision bodies (it validates a `messages` array first).

Question types (all verified live 2026-12-20):

| Type | Criteria | Live result |
|---|---|---|
| `noul` | none needed | HTTP 200; answer carries `noul` probability (e.g. `0.99` urgent / `0.74`–`0.81` on low-severity states) |
| `choice` | option→description map | HTTP 200; answer carries `choice`, per-option `probabilities`, `confidence` |
| `score` | ordered list of level descriptions | HTTP 200; answer carries weighted `score`, `legend`, `probabilities` keyed by level index, `confidence` |

Live evidence (2026-12-20, Workers Free plan, tiny inputs):

| Call | Result |
|---|---|
| `POST .../ai/run/@cf/cloudflare/clef` (noul + choice + score in one body) | **200**, `usage: {input_tokens: 346, output_tokens: 0}` |
| `POST .../ai/run/@cf/cloudflare/clef-2` (short selector `clef-2`) | **200** |
| `POST .../ai/run/@cf/cloudflare/clef-omni` (short selector `clef-omni`) | **200** |
| `POST .../ai/run/@cf/cloudflare/clef-flash` (short selector `clef-flash`) | **200** |
| Same body to `/ai/v1/chat/completions` | **400** (`messages` required; the route validates the OpenAI shape before routing) |
| `model: "@cf/cloudflare/clef"` in the body | **400** `code 5006` — the route requires the short selector (`^\s*(clef|clef-flash)\s*$` on this route; each variant route pins its own) |
| Unknown question `type`, missing `criteria`, or any schema violation | **400** `code 5006` with a generic "required properties at '/' are 'model,state,questions'" message — the message does not name the actual offending field |
| Paid-only model / account blocked / daily free allocation spent | not reachable from this account for Clef (no `require_workers_paid` on any Clef catalogue entry; 10k-neuron free pool not exhausted). Expected: `403` `5035`, `403` `3023`, `429` `3036` as for the other lanes — unverified for this route |

Decision-model notes:

- **Chat picker**: the Clef models are catalogued as `Text Generation`, so the chat lane's model list now excludes the `@cf/cloudflare/clef*` family; serving them there is impossible (the route validates a decision body, not chat messages).
- **Model list**: the lane serves `@cf/cloudflare/clef` only. The other Clef variants exist in the catalogue (`@cf/cloudflare/clef-2`, `clef-omni`, `clef-flash`, all task `Text Generation`) but each route serves exactly one short selector, and the gateway's typed (decisions) pipeline renders `{model}` in `default_path` as an empty string — so a per-request model-formatted path is not possible today. One static lane per variant is the workaround; only `clef` ships here. A core change (typed lanes substituting `{model}` in `default_path`) would let one lane serve the family.
- **Upstream model name**: the catalogue id `@cf/cloudflare/clef` is rejected by the route; the body's `model` must be `clef`. The lane's model-list transform emits `upstream_map = {"@cf/cloudflare/clef": "clef"}` so the bulk-add path configures that automatically. Manual setups must set the upstream model to `clef`.
- **Response envelope (core follow-up, unverified end-to-end)**: the route answers with Cloudflare's envelope — `{"result": {model, answers, usage}, "success": true, "errors": [], "messages": []}` — but the core `systemone` converter expects the bare `{model, answers, usage}` shape, and the typed (decisions) pipeline applies no shim response transforms. Converting the full envelope raises `KeyError: 'model'`, and the gateway then passes the raw upstream body through with `x-rosetta-conversion: passthrough`. Consequences: the **request** path is fully converted (System One canonical form); the **response** arrives as the raw Cloudflare envelope, not as System One IR. Fixing this needs a core change — e.g. let typed lanes declare `response_body_transforms`, or teach the systemone converter to unwrap a `{"result": ..., "success": true}` envelope — which is deliberately not hacked around here. Until then, clients of this lane must read `result.answers` and tolerate the `x-rosetta-conversion: passthrough` header. Tracked as a core follow-up.
- **Images**: Clef accepts images (up to 4 per request, documented on the model pages). The systemone converter maps IR image content parts to the wire `images` array, so image inputs flow through the request path; not live-tested here (text-only probes).
- **`usage`** carries `input_tokens` and `output_tokens: 0` (decisions meter input only). No `neurons` field was observed on decision responses, though they draw from the same daily free allocation; the lane declares the same in-band quota probe.
- The four Clef models carry **no** `require_workers_paid` marker in the catalogue, so the free plan can call them; they are paid-usage models (`$0.24` / `$0.038` per M input tokens) once the free pool is spent.

## Quota

Workers AI gives every account 10,000 neurons per day, reset at 00:00 UTC (pricing docs, read 2026-12-20). There is **no keyed endpoint for the remaining balance**; the remaining neurons are visible only in the dashboard and in the GraphQL analytics dataset, which a Workers AI token cannot read without an extra analytics permission (verified 2026-12-20: "not authorized for that account"). The per-response `usage.neurons` is the only programmatic signal.

The lane therefore declares an **in-band** quota probe: never polled, it only classifies an inference refusal. HTTP 429 with code `3036` ("daily free allocation") demotes the credential with a cooldown to the next 00:00 UTC; any other 429 gets a 60-second cooldown. A 5035 (model needs Workers Paid) is a `request` error class, not a credential or quota signal.

`error_class_rules`: `3023` (account blocked, 403) → credential; `5035` (model needs paid plan, 403) → request. `3036` is deliberately **not** a credential rule — it is the quota probe's job. The Clef decisions lane declares the same in-band probe and the same rules; decisions draw from the same daily neuron pool.

## What this extension does not do

- No rerank, image or audio lanes: those endpoints are native-shape only; adding them would need a core format or transport, not a shim (follow-up, not done here). The native `/ai/run` route is now used by the Clef decisions lane; other native-only models (e.g. rerank) remain unserved.
- No per-model plan gating in the picker (the `require_workers_paid` property exists in the catalogue but the transform contract cannot express it) — a core change would be needed to surface it.
- The Clef decisions lane ships only `@cf/cloudflare/clef`: each Clef variant is its own static native route and typed lanes cannot template `{model}` into `default_path`, so serving clef-2 / clef-flash / clef-omni needs either three more static lanes or a core change (typed-lane `{model}` substitution).
- The response envelope from the native route is not unwrapped by the core decision pipeline (see the decisions section); end-to-end System One IR clients need that core fix.
- The account-id-in-URL ergonomics: the gateway does not expand placeholders in `base_url`, so the operator pastes the id into the provider config (or sets `base_url` with it). A core feature that templated `base_url` from a declared field would retire the placeholder; not implemented, documented instead.

## Tests

`python -m pytest packages/cloudflare_workers_ai -q` — offline, synthetic fixtures modelled on the live shapes above: lane registration, credential fields, quota declaration and in-band classification (incl. malformed bodies), model-list transforms for all four lanes, the null-assistant-content repair, error classification, and the decision-lane systemone wire round-trip. Streaming, tool calls and the network path are exercised live, not in CI.
