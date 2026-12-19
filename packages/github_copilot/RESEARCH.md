# GitHub Copilot: sanitized research notes (2026-12-19)

These notes record what a single individual account exposed on 2026-12-19. They contain no tokens, account identifiers or request headers with credentials. The model table is sanitized vendor metadata from `GET https://api.githubcopilot.com/models`; model IDs and names are public vendor identifiers.

Method: the stored device-flow credential was used to mint a Copilot bearer token through the extension's own exchange. Live model-plane probes were minimal and normal-rate: one `/models` read, bounded embedding/decision probes (one controlled set per model, plus a small batch/dimension/error check), and two FIM probes (an initial boundary probe and one opt-in lane smoke using a code-completion prompt); no bulk sweep, retry loop or quota workaround was used. Account snapshots were read at `GET https://api.github.com/copilot_internal/user` with the GitHub token before and after the bounded probes.

## 1. Model catalog snapshot (47 entries)

Counts by `capabilities.type`: **chat 41**, **embeddings 3**, **decisions 2**, **completion 1**.

Other metadata facts across the 47 entries:

- `model_picker_enabled` was `false` for all 47 entries; `model_picker_category` was present when noted below.
- `preview` was `true` for 7 entries.
- `policy`: `enabled` for 10, `disabled` for 15, `null`/absent for 22. A disabled policy is a plan/terms gate, not a statement that the ID is absent from the catalog.
- `supported_endpoints` was absent for 18 entries (the language-server code falls back to `/chat/completions` for such legacy chat entries); 14 entries listed `['/responses','ws:/responses']`, 7 listed `['/v1/messages','/chat/completions']`, 4 listed `['/chat/completions']`, and one each listed `['/responses']`, `['/v1/decisions']`, `['/v1/systemone']`, `['/chat/completions','/v1/messages']`.
- All 47 carried the same `warning_message`: the billing plan changed to usage-based billing and model multipliers no longer apply. The two Claude Fable entries also had a warning about Anthropic data retention / safety classifier and Business/Enterprise ZDR eligibility.

### 1.1 All 47 entries (sanitized metadata)

`Picker` shows `model_picker_enabled` plus `model_picker_category`; `Limits` abbreviates the vendor keys (`context_window_tokens` = `max_context_window_tokens`, `output_tokens` = `max_output_tokens`, `prompt_tokens` = `max_prompt_tokens`, `non_streaming_output_tokens` = `max_non_streaming_output_tokens`). `Supports` lists true flags and numeric/array values. Tokenizer is the vendor `tokenizer` field.

| ID | Name | Type | Family | supported_endpoints | Picker | Policy | Preview | Limits | Supports | Tokenizer |
|:---|:---|:---|:---|:---|:---|:---|:---|:---|:---|:---|
| `albatross` | albatross | chat | `albatross` | /responses | no/lightweight | enabled | yes | context_window_tokens=262144, output_tokens=131072, prompt_tokens=131072, vision 50 imgs/20971520B | parallel_tool_calls, reasoning=low,medium,high,xhigh,max, streaming, tool_calls, vision | o200k_base |
| `claude-fable-5.1` | Claude Fable 5.1 | chat | `claude-fable-5.1` | /v1/messages,/chat/completions | no/powerful | disabled | no | context_window_tokens=264000, output_tokens=64000, non_streaming_output_tokens=16000, prompt_tokens=200000, vision 1 imgs/3145728B | adaptive_thinking, max_thinking_budget=32000, min_thinking_budget=1024, parallel_tool_calls, reasoning=low,medium,high,xhigh,max, streaming, structured_outputs, tool_calls, vision | o200k_base |
| `claude-fable-5.2` | Claude Fable 5.2 | chat | `claude-fable-5.2` | /v1/messages,/chat/completions | no/powerful | disabled | no | context_window_tokens=1000000, output_tokens=128000, non_streaming_output_tokens=16000, prompt_tokens=1000000, vision 1 imgs/3145728B | adaptive_thinking, parallel_tool_calls, reasoning=low,medium,high,xhigh,max, streaming, structured_outputs, tool_calls, vision | o200k_base |
| `claude-haiku-5.5` | Claude Haiku 5.5 | chat | `claude-haiku-5.5` | /v1/messages,/chat/completions | no/lightweight | disabled | no | context_window_tokens=200000, output_tokens=100000, non_streaming_output_tokens=16000, prompt_tokens=100000, vision 5 imgs/3145728B | adaptive_thinking, parallel_tool_calls, reasoning=low,medium,high,xhigh,max, streaming, structured_outputs, tool_calls, vision | o200k_base |
| `claude-opus-5.5` | Claude Opus 5.5 | chat | `claude-opus-5.5` | /v1/messages,/chat/completions | no/powerful | disabled | no | context_window_tokens=328000, output_tokens=128000, non_streaming_output_tokens=16000, prompt_tokens=200000, vision 1 imgs/3145728B | adaptive_thinking, parallel_tool_calls, reasoning=low,medium,high,xhigh,max, streaming, structured_outputs, tool_calls, vision | o200k_base |
| `claude-opus-5` | Claude Opus 5 | chat | `claude-opus-5` | /v1/messages,/chat/completions | no/powerful | disabled | no | context_window_tokens=264000, output_tokens=64000, non_streaming_output_tokens=16000, prompt_tokens=200000, vision 1 imgs/3145728B | adaptive_thinking, max_thinking_budget=32000, min_thinking_budget=1024, parallel_tool_calls, reasoning=low,medium,high,xhigh,max, streaming, structured_outputs, tool_calls, vision | o200k_base |
| `claude-sonnet-5.5` | Claude Sonnet 5.5 | chat | `claude-sonnet-5.5` | /v1/messages,/chat/completions | no/versatile | disabled | no | context_window_tokens=328000, output_tokens=128000, non_streaming_output_tokens=16000, prompt_tokens=200000, vision 5 imgs/3145728B | adaptive_thinking, parallel_tool_calls, reasoning=low,medium,high,xhigh,max, streaming, structured_outputs, tool_calls, vision | o200k_base |
| `claude-sonnet-5` | Claude Sonnet 5 | chat | `claude-sonnet-5` | /v1/messages,/chat/completions | no/versatile | disabled | no | context_window_tokens=264000, output_tokens=64000, non_streaming_output_tokens=16000, prompt_tokens=200000, vision 5 imgs/3145728B | adaptive_thinking, max_thinking_budget=32000, min_thinking_budget=1024, parallel_tool_calls, reasoning=low,medium,high,xhigh,max, streaming, structured_outputs, tool_calls, vision | o200k_base |
| `copilot-search-a` | Copilot Agent A | chat | `search-agent` | /chat/completions | no | — | yes | context_window_tokens=260000, output_tokens=16000, prompt_tokens=244000 | parallel_tool_calls, streaming, tool_calls | o200k_base |
| `copilot-search-b` | Copilot Search B | chat | `search-agent` | /chat/completions | no | — | yes | context_window_tokens=260000, output_tokens=16000, prompt_tokens=244000 | parallel_tool_calls, streaming, tool_calls | o200k_base |
| `eagle-bald` | Eagle | chat | `vscModelF` | /responses,ws:/responses | no/powerful | disabled | yes | context_window_tokens=1050000, output_tokens=128000, prompt_tokens=922000, vision 1 imgs/3145728B | parallel_tool_calls, reasoning=low,medium,high,xhigh,max, streaming, structured_outputs, tool_calls, vision | o200k_base |
| `gpt-5.4-nano` | GPT-5.4 nano | chat | `gpt-5.4-nano` | /responses,ws:/responses | no/versatile | — | no | context_window_tokens=400000, output_tokens=128000, prompt_tokens=272000, vision 1 imgs/3145728B | parallel_tool_calls, reasoning=none,low,medium,high,xhigh, streaming, structured_outputs, tool_calls, vision | o200k_base |
| `gpt-5.6-luna` | GPT-5.6 Luna | chat | `gpt-5.6-luna` | /responses,ws:/responses | no/lightweight | enabled | no | context_window_tokens=328000, output_tokens=128000, prompt_tokens=200000, vision 1 imgs/3145728B | parallel_tool_calls, reasoning=none,low,medium,high,xhigh,max, streaming, structured_outputs, tool_calls, vision | o200k_base |
| `gpt-5.6-sol` | GPT-5.6 Sol | chat | `gpt-5.6-sol` | /responses,ws:/responses | no/powerful | disabled | no | context_window_tokens=400000, output_tokens=128000, prompt_tokens=272000, vision 1 imgs/3145728B | parallel_tool_calls, reasoning=none,low,medium,high,xhigh,max, streaming, structured_outputs, tool_calls, vision | o200k_base |
| `gpt-6.1-sol` | GPT-6.1 Sol | chat | `gpt-6.1-sol` | /responses,ws:/responses | no/powerful | disabled | no | context_window_tokens=400000, output_tokens=128000, prompt_tokens=272000, vision 1 imgs/3145728B | parallel_tool_calls, reasoning=low,medium,high,xhigh,max, streaming, structured_outputs, tool_calls, vision | o200k_base |
| `gpt-6-astra` | GPT-6 Astra | chat | `gpt-6-astra` | /responses,ws:/responses | no/powerful | disabled | no | context_window_tokens=400000, output_tokens=128000, prompt_tokens=272000, vision 1 imgs/3145728B | parallel_tool_calls, reasoning=low,medium,high,xhigh,max, streaming, structured_outputs, tool_calls, vision | o200k_base |
| `gpt-6-luna-decisions` | GPT-6 Luna Decisions | decisions | `gpt-6-luna` | /v1/decisions | no | — | no | context_window_tokens=1000000, prompt_tokens=872000 | — | o200k_base |
| `gpt-6-luna` | GPT-6 Luna | chat | `gpt-6-luna` | /responses,ws:/responses | no/lightweight | enabled | no | context_window_tokens=400000, output_tokens=128000, prompt_tokens=272000, vision 1 imgs/3145728B | parallel_tool_calls, reasoning=none,low,medium,high,xhigh,max, streaming, structured_outputs, tool_calls, vision | o200k_base |
| `gpt-6-sol` | GPT-6 Sol | chat | `gpt-6-sol` | /responses,ws:/responses | no/powerful | disabled | no | context_window_tokens=400000, output_tokens=128000, prompt_tokens=272000, vision 1 imgs/3145728B | parallel_tool_calls, reasoning=none,low,medium,high,xhigh,max, streaming, structured_outputs, tool_calls, vision | o200k_base |
| `hawk-goshawk` | Hawk | chat | `vscModelF` | /responses,ws:/responses | no/lightweight | enabled | yes | context_window_tokens=1050000, output_tokens=128000, prompt_tokens=922000, vision 1 imgs/3145728B | parallel_tool_calls, reasoning=low,medium,high,xhigh,max, streaming, structured_outputs, tool_calls, vision | o200k_base |
| `hawk-redtail` | Hawk | chat | `vscModelF` | /responses,ws:/responses | no/lightweight | enabled | yes | context_window_tokens=1050000, output_tokens=128000, prompt_tokens=922000, vision 1 imgs/3145728B | parallel_tool_calls, reasoning=low,medium,high,xhigh,max, streaming, structured_outputs, tool_calls, vision | o200k_base |
| `kimi-k3.1-pro` | Kimi K3.1 Pro | chat | `kimi-k3.1-pro` | /chat/completions | no/powerful | disabled | no | context_window_tokens=1048576, output_tokens=131072, prompt_tokens=917504, vision 1 imgs/3145728B | parallel_tool_calls, reasoning=low,high,max, streaming, structured_outputs, tool_calls, vision | o200k_base |
| `kimi-k3-base` | Kimi K3 (GitHub) | chat | `kimi-k3-base` | /chat/completions | no/powerful | enabled | no | context_window_tokens=1048576, output_tokens=131072, prompt_tokens=917504, vision 1 imgs/3145728B | parallel_tool_calls, reasoning=low,high,max, streaming, structured_outputs, tool_calls, vision | o200k_base |
| `mai-code-2-flash` | MAI Code 2 Flash | chat | `vscModelF` | /responses,ws:/responses | no/lightweight | enabled | no | context_window_tokens=1050000, output_tokens=128000, prompt_tokens=922000, vision 1 imgs/3145728B | parallel_tool_calls, reasoning=low,medium,high,xhigh,max, streaming, structured_outputs, tool_calls, vision | o200k_base |
| `mai-code-2.1` | MAI Code 2.1 (Early Access) | chat | `mai-code-2.1` | /responses,ws:/responses | no/powerful | disabled | yes | context_window_tokens=428000, output_tokens=128000, prompt_tokens=300000, vision 1 imgs/3145728B | parallel_tool_calls, reasoning=low,medium,high,xhigh,max, streaming, structured_outputs, tool_calls, vision | o200k_base |
| `mai-code-2` | MAI Code 2 | chat | `vscModelF` | /responses,ws:/responses | no/powerful | disabled | no | context_window_tokens=1050000, output_tokens=128000, prompt_tokens=922000, vision 1 imgs/3145728B | parallel_tool_calls, reasoning=low,medium,high,xhigh,max, streaming, structured_outputs, tool_calls, vision | o200k_base |
| `microsoft-decision-1-1` | Microsoft-Decision-1.1 | decisions | `microsoft-decision-1-1` | /v1/systemone | no | — | no | — | — | o200k_base |
| `gpt-4o-mini-2024-07-18` | GPT-4o mini | chat | `gpt-4o-mini` | — | no | — | no | context_window_tokens=128000, output_tokens=4096, prompt_tokens=12288 | parallel_tool_calls, streaming, tool_calls | o200k_base |
| `gpt-4o-2024-11-20` | GPT-4o | chat | `gpt-4o` | — | no | — | no | context_window_tokens=128000, output_tokens=16384, prompt_tokens=64000 | parallel_tool_calls, streaming, tool_calls | o200k_base |
| `gpt-4o-2024-08-06` | GPT-4o | chat | `gpt-4o` | — | no | — | no | context_window_tokens=128000, output_tokens=16384, prompt_tokens=64000 | parallel_tool_calls, streaming, tool_calls | o200k_base |
| `text-embedding-3-small` | Embedding V3 small | embeddings | `text-embedding-3-small` | — | no | — | no | inputs=512 | dimensions | cl100k_base |
| `text-embedding-3-small-inference` | Embedding V3 small (Inference) | embeddings | `text-embedding-3-small` | — | no | — | no | — | dimensions | cl100k_base |
| `claude-haiku-4.5` | Claude Haiku 4.5 | chat | `claude-haiku-4.5` | /chat/completions,/v1/messages | no/lightweight | enabled | no | context_window_tokens=200000, output_tokens=32000, non_streaming_output_tokens=16000, prompt_tokens=128000, vision 5 imgs/3145728B | max_thinking_budget=32000, min_thinking_budget=1024, parallel_tool_calls, streaming, tool_calls, vision | o200k_base |
| `gpt-4.1-2025-04-14` | GPT-4.1 | chat | `gpt-4.1` | — | no | enabled | no | context_window_tokens=128000, output_tokens=16384, prompt_tokens=128000, vision 1 imgs/3145728B | parallel_tool_calls, streaming, structured_outputs, tool_calls, vision | o200k_base |
| `gpt-5.6-luna-free-auto` | GPT-5.6 Luna | chat | `gpt-5.6-luna` | /responses,ws:/responses | no/lightweight | — | no | context_window_tokens=328000, output_tokens=128000, prompt_tokens=200000, vision 1 imgs/3145728B | parallel_tool_calls, reasoning=none,low,medium,high,xhigh,max, streaming, structured_outputs, tool_calls, vision | o200k_base |
| `gpt-41-copilot` | GPT-4.1 Copilot | completion | `gpt-4.1` | — | no/versatile | — | no | — | streaming | o200k_base |
| `gpt-3.5-turbo-0613` | GPT 3.5 Turbo | chat | `gpt-3.5-turbo` | — | no | — | no | context_window_tokens=16384, output_tokens=4096, prompt_tokens=12288 | streaming, tool_calls | cl100k_base |
| `gpt-4` | GPT 4 | chat | `gpt-4` | — | no | — | no | context_window_tokens=32768, output_tokens=4096, prompt_tokens=32768 | streaming, tool_calls | cl100k_base |
| `gpt-4-0613` | GPT 4 | chat | `gpt-4` | — | no | — | no | context_window_tokens=32768, output_tokens=4096, prompt_tokens=32768 | streaming, tool_calls | cl100k_base |
| `gpt-4-0125-preview` | GPT 4 Turbo | chat | `gpt-4-turbo` | — | no | — | no | context_window_tokens=128000, output_tokens=4096, prompt_tokens=64000 | parallel_tool_calls, streaming, tool_calls | cl100k_base |
| `gpt-4o-2024-05-13` | GPT-4o | chat | `gpt-4o` | — | no | — | no | context_window_tokens=128000, output_tokens=4096, prompt_tokens=64000, vision 1 imgs/3145728B | parallel_tool_calls, streaming, tool_calls, vision | o200k_base |
| `gpt-4-o-preview` | GPT-4o | chat | `gpt-4o` | — | no | — | no | context_window_tokens=128000, output_tokens=4096, prompt_tokens=64000 | parallel_tool_calls, streaming, tool_calls | o200k_base |
| `gpt-4.1` | GPT-4.1 | chat | `gpt-4.1` | — | no/versatile | enabled | no | context_window_tokens=128000, output_tokens=16384, prompt_tokens=128000, vision 1 imgs/3145728B | parallel_tool_calls, streaming, structured_outputs, tool_calls, vision | o200k_base |
| `gpt-3.5-turbo` | GPT 3.5 Turbo | chat | `gpt-3.5-turbo` | — | no | — | no | context_window_tokens=16384, output_tokens=4096, prompt_tokens=12288 | streaming, tool_calls | cl100k_base |
| `gpt-4o-mini` | GPT-4o mini | chat | `gpt-4o-mini` | — | no | — | no | context_window_tokens=128000, output_tokens=4096, prompt_tokens=12288 | parallel_tool_calls, streaming, tool_calls | o200k_base |
| `gpt-4o` | GPT-4o | chat | `gpt-4o` | — | no | — | no | context_window_tokens=128000, output_tokens=4096, prompt_tokens=64000, vision 1 imgs/3145728B | parallel_tool_calls, streaming, tool_calls, vision | o200k_base |
| `text-embedding-ada-002` | Embedding V2 Ada | embeddings | `text-embedding-ada-002` | — | no | — | no | inputs=512 | — | cl100k_base |

### 1.2 Listing versus callable (2026-12-19)

The catalog lists 47 entries, but this run proved callability only for the probes below. All other entries, including `text-embedding-ada-002`, most chat models, and all `policy: disabled` models, are **listed but unprobed**.

| Lane / model | Probe | Outcome |
|:---|:---|:---|
| Chat / `gpt-4o-mini` | non-stream chat | HTTP 200; answered as `gpt-4o-mini-2024-07-18`, `finish_reason: stop`, text `pong`, usage `prompt 15 / completion 1 / total 16`. |
| Chat / SSE smoke | `POST /chat/completions`, `stream: true` | HTTP 200 `text/event-stream`; 7 `data:` lines ending `[DONE]`; text `one two three`; finish `stop`; usage `prompt 16 / completion 3 / total 19`. |
| Chat / tool smoke | forced function tool call | HTTP 200; function call `{"city":"Paris"}` with an id; usage `prompt 71 / completion 5 / total 76`; vendor returned `finish_reason: "stop"` with `tool_calls` present. |
| Embeddings / `text-embedding-3-small` with string `input` | `POST /embeddings`, `{"model":"text-embedding-3-small","input":"hello world"}` | HTTP 400, `Content-Type: text/plain`, body `Bad Request` (no JSON detail). |
| Embeddings / `text-embedding-3-small-inference` | `POST /embeddings`, `{"model":"text-embedding-3-small-inference","input":["hello world"]}` | HTTP 200 `application/json`; top-level keys `data`, `usage` only; one embedding. |
| Embeddings / `text-embedding-3-small-inference` + `dimensions:64` | same with `dimensions: 64` | HTTP 200; `data[0].embedding` length 64; usage `prompt_tokens 2`, `total_tokens 2`. |
| Embeddings / `text-embedding-3-small` + `dimensions:64` | array `input` with `dimensions: 64` | HTTP 200; controlled probe shows string input was the reason for the 400; response keys `data`, `usage`; one embedding of length 64; usage 2. |
| Decisions / `gpt-6-luna-decisions` | `POST /v1/decisions` | HTTP 200; response model `gpt-6-luna`; answers `predicate urgent probability 0.42`, `choice dept billing confidence 1.0`; usage `input_tokens 264`, `total_tokens 264`. |
| Decisions / `microsoft-decision-1-1` | `POST /v1/systemone` | HTTP 200; response model `microsoft-decision-1.1`; answers `noul is_urgent 0.995864`, choice dept `billing 0.75349 / technical 0.2465`; usage `input_tokens 80`, `output_tokens 2`. |
| Completion / `gpt-41-copilot` | FIM probe on `copilot-proxy.githubusercontent.com` | HTTP 200 `text/event-stream`; 5 `data:` lines ending `[DONE]`, 4 chunks; first chunk keys `choices` only; text `a - b`; no model, usage or tool calls. |
| Embeddings / batch of 2 + whitespace | `POST /embeddings`, `{"model":"text-embedding-3-small","input":["hello world"," hello world "]}` | HTTP 200; 2 vectors, indices `[0,1]`, default dim 1536, usage `prompt_tokens 5 / total_tokens 5`; norms `1.000302`/`1.000163`; cosine `0.807824`, max abs diff `0.091461` (whitespace is not normalized to the same vector). |
| Embeddings / `dimensions: 16` | `{"model":"text-embedding-3-small","input":["hello world"],"dimensions":16}` | HTTP 200; one 16-dim vector, norm `1.000184`, usage `prompt_tokens 2 / total_tokens 2`. |
| Embeddings / empty list | `{"model":"text-embedding-3-small","input":[]}` | HTTP 400, `Content-Type: text/plain; charset=utf-8`, body `Bad Request` (same opaque error as string input). |
| Decisions / controlled set (OpenAI wire) | `POST /v1/decisions`, `gpt-6-luna-decisions`, `predicate` + `choice` + `score` | HTTP 200; model `gpt-6-luna`; `urgent` 0.88; `dept` choice billing 1.0, confidence 1.0; `severity` score 1.28, probabilities Low 0.0 / Medium 0.72 / High 0.28, confidence 0.58; usage `input_tokens 384`, `output_tokens 0`, `total_tokens 384`. |
| Decisions / controlled set (System One) | `POST /v1/systemone`, `microsoft-decision-1-1`, `noul` + `choice` + `score` | HTTP 200; model `microsoft-decision-1.1`; `urgent` noul 0.962366; `dept` choice billing 0.999126, confidence 0.998252; `severity` score 1.492890, legend `0=Low/1=Medium/2=High`, probabilities 0.022694 / 0.461721 / 0.515584, confidence 0.273377; usage `input_tokens 95`, `output_tokens 3`. |
| Completion / FIM lane smoke | `github_copilot--fim_chat_completions` request transform + code-completion prompt to `copilot-proxy.githubusercontent.com` | HTTP 200 `text/event-stream`; 4 raw chunks, each key set only `choices`, finish `stop`, no model/usage; transformed Chat Completions stream: text `a - b`, model `gpt-41-copilot`, finish `stop`, no tool calls/usage; Messages fold: text `a - b`, `gpt-41-copilot`, `stop_reason: end_turn`, zero placeholder usage. |

No claim is made that the other listed IDs are callable on this account, or that a listed model is available on every endpoint shown by the catalog.

## 2. Account quota snapshot and billing evidence

`GET https://api.github.com/copilot_internal/user` with the GitHub token (not the Copilot token) answered HTTP 200:

- `copilot_plan: "individual"`
- `access_type_sku: "free_limited_copilot"`
- `quota_reset_date: "2027-01-01"`
- `chat_enabled: true`, `can_signup_for_limited: false`
- `quota_snapshots` keys were exactly `chat`, `completions`, `premium_interactions`.

| Bucket | entitlement | remaining | `percent_remaining` | `unlimited` | `overage_permitted` | `quota_id` |
|:---|---:|---:|---:|:---|:---|:---|
| `chat` | 200 | 200 | 100.0 | false | false | chat |
| `completions` | 2000 | 1999 | 99.9 | false | false | completions |
| `premium_interactions` | 0 | 0 | 0.0 | false | false | premium_interactions |

Findings and limits of this evidence:

- The only allowance buckets returned are chat, completions and premium interactions. There is **no separate embeddings or decisions quota bucket** in this account snapshot.
- The live embedding and decision probes answered HTTP 200 under the same account/plan. That proves endpoint access in this run, not that embeddings or decisions are free, unlimited, or exempt from the usage-based billing warning that was attached to every catalog entry.
- A before/after snapshot around the bounded embeddings and decisions probes was identical: every bucket value above was unchanged. Either those calls do not meter against these three buckets, or the snapshot is delayed/does not expose their billing. Neither conclusion proves free or unlimited use; the catalog's usage-based billing warning still applies.
- `premium_interactions` has zero entitlement and is not unlimited. It must be read as **not included**, not as "100% used" or "unlimited". `quota.py` maps zero-entitlement buckets to `status: "not_included"` and `used_percent: None` (still `exhausted: true`).
- `quota_reset_date` is `2027-01-01` on this snapshot. The reset date alone does not say which buckets reset or how billing meters embeddings/decisions.
- The probe read is advisory. It is authenticated with the GitHub token and must not be used to demote the model credential.

## 3. Wire formats observed

### 3.1 Chat Completions (implemented)

- `POST https://api.githubcopilot.com/chat/completions`
- `Authorization: Bearer <copilot token>` plus the provider manifest's static editor fingerprint headers, `x-request-id`, and the token exchange's second role for usage.
- Standard OpenAI Chat Completions JSON; SSE uses `text/event-stream` with `data: {...}` chunks ending `data: [DONE]`.
- `tools` and forced `tool_choice` worked in the live tool smoke. The vendor returned `finish_reason: "stop"` while `tool_calls` was present; downstream code should inspect `tool_calls` rather than rely on that finish reason.
- Not implemented: per-request `X-Initiator` and `Copilot-Vision-Request` headers. One simple native-chat vision probe (16x16 red PNG, `gpt-4.1`) succeeded without the vision header (`Red`); broader vision behavior is unverified (see section 3.5).

### 3.2 Embeddings (implemented lane `github_copilot--embedding`)

- `POST https://api.githubcopilot.com/embeddings`
- Same bearer token and static fingerprint headers.
- Request: `{"model": "<id>", "input": ["..."], "dimensions": <optional int>}`. Array input is required in practice: a string input returned HTTP 400 `text/plain` `Bad Request`; an empty list `[]` returned the same opaque 400. No structured error body was observed. Core's `openai` embedding converter normalizes a string input to a list before sending.
- Response observed: `{"data": [{"index": 0, "embedding": [...]}], "usage": {"prompt_tokens": 2, "total_tokens": 2}}`. Top-level `object` and `model` were absent; the converter fills the response envelope and model default.
- Batching: a batch of two short inputs returned two vectors in input order (`index` `[0,1]`) with `usage.prompt_tokens 5 / total_tokens 5`. No batch-size or rate probing was done; metadata declares `max_inputs` 512 for the catalog entries.
- Dimensions: omitting `dimensions` returned 1536-dimensional vectors; `dimensions: 16` returned 16 dimensions; earlier `dimensions: 64` probes returned 64. The catalog marks `supports.dimensions: true`; no invalid-dimensions probe beyond the empty-list 400 was run.
- Norm/input behavior: vector L2 norms were `1.000302`/`1.000163` (default dims) and `1.000184` (16 dims) — approximately unit length, not exactly 1.0. Input whitespace is not normalized: `"hello world"` and `" hello world "` produced different vectors (cosine `0.807824`, max abs diff `0.091461`).
- Catalog models: `text-embedding-3-small` (max_inputs 512, supports dimensions, tokenizer cl100k_base), `text-embedding-3-small-inference` (same family/tokenizer/supports, limits null), `text-embedding-ada-002` (limits max_inputs 512, supports empty, version string `text-embedding-3-small`). `text-embedding-3-small` and `-inference` were probed; `ada-002` was not.

### 3.3 Decisions (implemented lanes `github_copilot--openai_decisions` and `github_copilot--systemone`)

OpenAI Decisions wire (`gpt-6-luna-decisions`):

- `POST https://api.githubcopilot.com/v1/decisions`
- Request: `{"model": "gpt-6-luna-decisions", "input": "I was charged twice for my order.", "questions": [{"type": "predicate", "name": "urgent", "instructions": "Is this urgent?"}, {"type": "choice", "name": "dept", "instructions": "Which department?", "choices": [{"value": "billing", "description": "Payments"}, {"value": "technical", "description": "Bugs"}]}]}`
- Response: `{"model": "gpt-6-luna", "answers": [{"type": "predicate", "name": "urgent", "probability": 0.42}, {"type": "choice", "name": "dept", "choice": "billing", "probabilities": [{"value": "billing", "probability": 1.0}, {"value": "technical", "probability": 0.0}], "confidence": 1.0}], "usage": {"input_tokens": 264, "total_tokens": 264}}`. Note the response model is the chat-family name, not the request ID.

System One wire (`microsoft-decision-1-1`):

- `POST https://api.githubcopilot.com/v1/systemone`
- Request: `{"model": "microsoft-decision-1-1", "state": "I was charged twice for my order.", "questions": {"is_urgent": {"type": "noul", "instructions": "Is this urgent?", "criteria": {"true": "Urgent", "false": "Not urgent"}}, "department": {"type": "choice", "instructions": "Which department?", "criteria": {"billing": "Payments", "technical": "Bugs"}}}}` (the live request used this shape; the converter requires `instructions` on every question).
- Response: `{"model": "microsoft-decision-1.1", "answers": {"is_urgent": {"type": "noul", "noul": 0.995864}, "department": {"type": "choice", "choice": "billing", "probabilities": {"billing": 0.75349, "technical": 0.2465}, "confidence": 0.75349}}, "usage": {"input_tokens": 80, "output_tokens": 2}}`. Core's `systemone` converter matches this shape.

Both decision lanes return probabilistic typed answers, not chat completions. Their catalog `supports` maps were empty, so tool-call, streaming or vision behavior on these endpoints is unverified.


#### Controlled comparison and schema notes (2026-12-19)

Both models answered the same controlled customer-billing state and equivalent urgent/choice/severity questions:

| Aspect | `gpt-6-luna-decisions` (`/v1/decisions`) | `microsoft-decision-1-1` (`/v1/systemone`) |
|:---|:---|:---|
| Response model | `gpt-6-luna` | `microsoft-decision-1.1` |
| Question/answer shape | `questions` array; `answers` array with `type` + `name` | `questions` map; `answers` map keyed by question id |
| Assertion | `predicate` -> `{"type":"predicate","probability":0.88}` | `noul` -> `{"type":"noul","noul":0.962366}` |
| Choice | `choice` + `probabilities:[{value,probability}]`; billing 1.0/technical 0.0, confidence 1.0 | `choice` + `probabilities:{value:probability}`; billing 0.999126/technical 0.000874, confidence 0.998252 |
| Score | `score` 1.28; `probabilities:[{value,label,probability}]` Low 0/Medium 0.72/High 0.28; confidence 0.58 | `score` 1.492890; `legend:{0:Low,1:Medium,2:High}` + `probabilities:{0:0.022694,1:0.461721,2:0.515584}`; confidence 0.273377 |
| Usage | `input_tokens 384`, `output_tokens 0`, `total_tokens 384`, nested input/output detail maps | `input_tokens 95`, `output_tokens 3` |
| Policy metadata | `policy: null`; max context 1,000,000 / prompt 872,000; picker off | `policy: null`; limits null / supports `{}`; picker off |

Observations, not claims of statistical calibration:

- In both single controlled samples, `score` equals the probability-weighted ordinal of the returned level probabilities (OpenAI: `0*0 + 1*0.72 + 2*0.28 = 1.28`; System One: `0*0.022694 + 1*0.461721 + 2*0.515584 = 1.492890`). This is a schema/consistency observation, not proof of a general formula.
- Both binary choice confidences equal `top probability - runner-up probability` in these samples (OpenAI 1.0 - 0.0; System One 0.999126 - 0.000874 = 0.998252); with more than two choices the formula was not tested.
- Probabilities differ between models on the same state (urgent 0.88 vs 0.962; severity expected 1.28 vs 1.493). A single controlled sample per model cannot measure calibration, reliability, or determinism; no repeated sampling or bulk workload was run.
- OpenAI's wire answers include `predicate`/`choice`/`score` (and the converter recognizes `refusal` in responses); System One's wire uses `noul`/`choice`/`score` and has no refusal answer type (converter maps unsupported output to a maximally uncertain noul=0.5). Core's OpenAI Decisions converter keeps `input_tokens`/`output_tokens` and drops `total_tokens` and nested detail maps; both live schemas round-tripped through the extension lanes in unit tests.

### 3.4 FIM / inline completion (exposed ONLY as opt-in lossy prototype `github_copilot--fim_chat_completions`)

Source findings: `github/copilot.vim`'s `copilot-language-server` 1.408.0 and the FIM client code use:

- `POST https://copilot-proxy.githubusercontent.com/v1/engines/{engineModelId}/completions` (default model `gpt-41-copilot`; legacy `gpt-4o-copilot` references exist).
- Request body keys: `prompt` (prefix), `suffix`, `max_tokens`, `temperature`, `top_p`, `n`, `stop`, `stream`, `extra`; header `OpenAI-Intent: copilot-ghost` plus the same editor fingerprint family.
- Client defaults seen in the language server: `DEFAULT_MAX_COMPLETION_LENGTH=500`, `DEFAULT_MAX_PROMPT_LENGTH=8192-500=7692`, `DEFAULT_NUM_SNIPPETS=4`, default stops such as `["   ", "\n```"]`. These are client defaults, not measured server limits.
- Live probes with engine `gpt-41-copilot` and `stream: true` answered HTTP 200 with legacy completion SSE: raw chunks each carried only `choices` with `text`/`index`/`finish_reason`, `finish_reason` `stop` at the end, and no `model`, `usage`, or `tool_calls` fields.
- Catalog entry: `gpt-41-copilot`, type `completion`, vendor Azure OpenAI, family `gpt-4.1`, tokenizer o200k_base, supports `streaming` only, limits null, policy null.

What the opt-in prototype does (and does not do):

- The lane is separate from `github_copilot--chat_completions`, has its own host/path and `OpenAI-Intent: copilot-ghost` header, requires upstream streaming (`stream_required: true`), and never falls back automatically. Its model-list filter offers only `capabilities.type == "completion"` entries (`gpt-41-copilot`).
- Request transform: `messages` are flattened into one `prompt` with deterministic plain-text markers (`<|system|>`, `<|user|>`, `<|assistant|>`, `<|tool ...|>`), prior tool calls become plain text, and a trailing `<|assistant|>` cue is appended. `suffix` is always `""` because Chat Completions has no cursor/suffix. The request `model` is dropped; the engine is fixed by the path. Function `tools` definitions are rendered as prompt-level JSON instructions (no native tool-call channel, `tool_choice` not enforced); `validate_prompt_tool_call` is a caller-side JSON-schema-subset validator only. Other chat-only keys (`tool_choice`, `functions`, `function_call`, `response_format`, ...) are stripped; field names are logged, content is not. Images become an explicit `[image omitted: FIM prototype is text-only]` marker plus a warning; there is no silent fallback.
- Response transform: legacy `choices[].text` chunks become Chat Completions chunks with `delta.content` and passed-through `finish_reason`; the response model is the fixed engine id (`gpt-41-copilot`), because FIM echoes none. Text and finish reason are the only native information translated. No `tool_calls`, usage counts, refusal, or role channel exists; core's non-stream fold for Messages yields zero placeholder usage, not measured tokens.
- Live lane smoke (2026-12-19, one genuine code-completion prompt): HTTP 200 `text/event-stream`, 4 raw chunks with key set only `choices`, transformed Chat Completions stream text `a - b`, finish `stop`, model `gpt-41-copilot`, no usage/tool calls; Messages fold returned `a - b`, `stop_reason: end_turn`.
- Honest loss boundary: role isolation, system-message priority, native tool execution, images, exact model echo and usage accounting are lost. The suffix is empty; flattening can confuse models that rely on role separation. A bounded multi-turn/tool/image evaluation was run on 2026-12-19; see section 3.5 and EVALUATION.md.

Boundary and recommendation:

- This is **not** a generic chat transport. GitHub's inline-completion endpoint is intended for editor code completion; using it to disguise generic chat, evade model restrictions, or substitute for chat quotas is prohibited by this project's stated scope and may violate GitHub's terms/entitlements. Do not add automatic fallback from the native chat lane.
- Keep it opt-in and explicitly labelled lossy; the native `github_copilot--chat_completions` lane remains the default for chat. For real FIM use, a separate explicit completion format (prefix/suffix) would be more honest than a Chat Completions shim; this prototype exists only for controlled experiments and is not recommended for production chat. No bulk testing or quota-bypass behavior was implemented.

### 3.5 Bounded FIM chat-shim evaluation versus native chat (2026-12-19)

A controlled matrix compared `github_copilot--fim_chat_completions` with native `gpt-4.1` (`gpt-4.1-2025-04-14`) on the same prompts; full prompts, outputs, metrics and call accounting are in EVALUATION.md.

- Multi-turn/follow-up/JSON/streaming: FIM preserved four turns (fact turn, codename `Bluebird`, release `4.2`, streamed JSON `{"codename":"Bluebird","release":"4.2"}` with leading newline/pretty spacing); native returned the same facts with compact JSON. Both JSON outputs parsed; FIM emitted no usage/model in raw chunks.
- System adherence: both started with `ACK:`. FIM had 9 words including prefix (8 after) versus native 8 including prefix, so FIM exceeded the <=8-word cap by one if the prefix counts.
- Stop behavior: both stopped at `stop: ["STOP"]` with `red green blue `, finish `stop`.
- Prompt-level tools (not native): FIM emitted strict JSON `{"tool_call":{"name":"get_weather","arguments":{"city":"Paris","unit":"c"}}}`, native omitted optional `unit`; both validated against schema; both answered `The current temperature in Paris is 18°C.` after a plain-text tool result and returned plain text (`Hello` / `Hello!`) on the no-tool negative. No native `tool_calls` exist; `tool_choice` is not enforced; runtime does not auto-parse/execute. Caller-side validator negative tests cover malformed JSON, unknown tool, missing required, wrong type, enum/length/additional-property, array constraints, wrong arguments and multiple/malformed calls.
- Images/vision: FIM metadata (`gpt-41-copilot`) is streaming-only and request schema has no image/messages field; images become the explicit marker plus warning, no silent fallback. Native `gpt-4.1` answered `Red` for a 16x16 red PNG data URL with the current shim headers (HTTP 200, model `gpt-4.1-2025-04-14`); one synthetic image only.
- Quota: `chat` 200/200 unchanged; `completions` 1998→1988 for 10 FIM calls; `premium_interactions` 0/0. FIM calls clearly consumed completions; this is not free/unlimited use.

Extended 2026-12-19 evaluation (details in EVALUATION.md): a 16-turn stateful conversation passed 16/16 checks on both FIM and native `gpt-4.1`, with FIM prompt chars 281→2140 and native prompt tokens 67→514; FIM showed one fabricated `<|user|>` continuation (turn 6) and leading newlines, native none. Two sandboxed agentic tasks (bug-fix repo and local-doc research) both passed final checks/artifacts: FIM used 5+8 model calls, 11 valid prompt-level tool calls, 0 invalid JSON/retries, and used a failing test result to fix its answer JSON; native used 5+5 model calls, 11 tool calls. No native ChatCompletion `tool_calls` adapter was added: prompt-level JSON worked in this small sample, but stateless streaming transforms cannot guarantee native semantics and the lane still emits text only. Five FIM vision probes (negative control, base64 data-URL text red/blue, `images` field red/blue) all returned `NO_IMAGE`; the `images` field was accepted and ignored, while native `gpt-4.1` returned `Red`/`Blue` for the same PNGs. Extended quota: 34 FIM calls moved completions 1988→1954 (immediate snapshots can lag), chat 200/200 unchanged; no free/unlimited claim.

## 4. Extension integration and recommendations

Implemented in this package on 2026-12-19:

- `github_copilot--chat_completions` in `llm/chat_completions/provider.yaml` (existing behavior, now beside the second llm lane).
- `github_copilot--fim_chat_completions` in `llm/fim_chat_completions/`: separate experimental lossy opt-in FIM prototype; fixed engine `gpt-41-copilot`, empty suffix, flattened messages, text-only stream, no native tool_calls/usage/role isolation; prompt-level tool schema serialization plus caller-side validator; explicit image omission marker/log and no silent fallback; model list offers only `completion` entries; never default and no fallback.
- `github_copilot--embedding` at `/embeddings`, using core's `openai` embeddings format; `model_list_transform` keeps only entries whose `capabilities.type` is `embeddings`.
- `github_copilot--systemone` at `/v1/systemone`, using core's `systemone` decisions format; `model_list_transform` keeps entries whose `supported_endpoints` includes `/v1/systemone`.
- `github_copilot--openai_decisions` at `/v1/decisions`, using core's `openai_decisions` decisions format; `model_list_transform` keeps entries whose `supported_endpoints` includes `/v1/decisions`.
- `quota.py` zero-entitlement handling improved to `status: "not_included"` and `used_percent: None` for a 0-of-0 non-unlimited bucket, while still reporting it as blocking/exhausted. Live-shaped unit tests added.
- The chat lane's model list remains unfiltered (matching the previous behavior): all 47 entries are shown there. The embedding, decision and FIM lanes filter their own pickers. Operators should still pick models that are actually callable for the account; catalog presence is not entitlement.
- Bounded live probes confirmed embeddings batching/dimensions/error behavior and decision `predicate`/`choice`/`score` and `noul`/`choice`/`score` schemas. Quota snapshots before/after were unchanged; do not infer free/unlimited billing. Empirical calibration of decision probabilities was not established (one controlled sample per model).

Operational caveats to keep in mind:

- The quota probe has no embeddings or decisions bucket to show; its three windows are chat, completions and premium interactions only. Before/after snapshots around the bounded probes were identical. Do not infer free or unlimited embeddings/decisions from a 200 response or from bucket absence.
- The FIM prototype's flattened prompt has no enforcement of prompt length; the official client default was 500 max tokens, but server limits and truncation behavior were not measured. Its live smoke used one code-completion prompt only; chat-quality claims and tool behavior are unverified.
- The account snapshot's `premium_interactions` bucket is not included (0 of 0), not an exhausted paid pool.
- The provider still lacks dynamic per-request headers (`X-Initiator`, `Copilot-Vision-Request`) and has not verified vision.
- Only one individual account was probed. Business/enterprise hosts, policies, quotas and model access can differ. Model IDs and metadata change without notice.
- No bulk testing, quota bypass, publish or deployment was performed.
