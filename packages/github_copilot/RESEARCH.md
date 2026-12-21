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
- Request transform (current state after the later stateful adapter work): `messages` are flattened into one `prompt` with a fresh nonce role delimiter per request (`<|rosetta:<nonce>:role|>`), role-like markers in messages/tool calls/tool results/tool schemas are visibly escaped, prior tool calls become plain text, and a trailing `<|rosetta:<nonce>:assistant|>` cue is appended. A private `_rosetta_fim` metadata key carries nonce/model/tools/tool_choice; the `fim_bridge` transport strips it before upstream HTTP. `suffix` is always `""` because Chat Completions has no cursor/suffix. The request `model` is not sent as a FIM wire field; the engine is fixed by the path. Function `tools` definitions are rendered as prompt-level JSON instructions (no native tool-call channel), now accepting `{"tool_call": ...}` or multiple `{"tool_calls": [...]}` with JSON-Schema-subset validation; `tool_choice` modes `none`/`auto`/`required`/function-name are enforced by the stateful adapter with HTTP 400 validation errors, while the upstream wire still has no native tool channel. Other chat-only keys (`functions`, `function_call`, `response_format`, ...) are stripped; field names are logged, content is not. Images become an explicit `[image omitted: FIM prototype is text-only]` marker plus a warning; there is no silent fallback.
- Response path: the stateful `fim_bridge` transport buffers each FIM SSE response and emits standard Chat Completions bodies/chunks (text or validated `tool_calls` with generated IDs, `finish_reason: "tool_calls"` and no usage). The stateless `fim_to_chat_chunk` transform remains idempotent and can sanitize raw legacy `choices[].text` chunks for direct transform tests; the response model is the fixed engine id (`gpt-41-copilot`), because FIM echoes none. Upstream has no usage counts, refusal, or role channel; core's non-stream fold carries zero placeholder usage, not measured tokens. Sanitization escapes forged `<|...|>` markers without hiding following text. See EVALUATION.md section 11.
- Live lane smoke (2026-12-19, one genuine code-completion prompt, initial prototype): HTTP 200 `text/event-stream`, 4 raw chunks with key set only `choices`, transformed Chat Completions stream text `a - b`, finish `stop`, model `gpt-41-copilot`, no usage/tool calls; Messages fold returned `a - b`, `stop_reason: end_turn`.
- Honest loss boundary: role isolation, system-priority semantics, native tool semantics/execution, images, exact model echo and usage accounting are lost. The suffix is empty; flattening can confuse models that rely on role separation. Nonce markers/escaping and output sanitation harden the lane's delimiter channel but cannot make ordinary user text non-injectable. A bounded multi-turn/tool/image evaluation and later live adapter checks were run on 2026-12-19; see sections 3.5/3.6 and EVALUATION.md.

Boundary and recommendation:

- This is **not** a generic chat transport. GitHub's inline-completion endpoint is intended for editor code completion; using it to disguise generic chat, evade model restrictions, or substitute for chat quotas is prohibited by this project's stated scope and may violate GitHub's terms/entitlements. Do not add automatic fallback from the native chat lane.
- Keep it opt-in and explicitly labelled lossy; the native `github_copilot--chat_completions` lane remains the default for chat. For real FIM use, a separate explicit completion format (prefix/suffix) would be more honest than a Chat Completions shim; this prototype exists only for controlled experiments and is not recommended for production chat. No bulk testing or quota-bypass behavior was implemented.

### 3.5 Bounded FIM chat-shim evaluation versus native chat (2026-12-19)

A controlled matrix compared `github_copilot--fim_chat_completions` with native `gpt-4.1` (`gpt-4.1-2025-04-14`) on the same prompts; full prompts, outputs, metrics and call accounting are in EVALUATION.md.

- Multi-turn/follow-up/JSON/streaming: FIM preserved four turns (fact turn, codename `Bluebird`, release `4.2`, streamed JSON `{"codename":"Bluebird","release":"4.2"}` with leading newline/pretty spacing); native returned the same facts with compact JSON. Both JSON outputs parsed; FIM emitted no usage/model in raw chunks.
- System adherence: both started with `ACK:`. FIM had 9 words including prefix (8 after) versus native 8 including prefix, so FIM exceeded the <=8-word cap by one if the prefix counts.
- Stop behavior: both stopped at `stop: ["STOP"]` with `red green blue `, finish `stop`.
- Prompt-level tools (not native): FIM emitted strict JSON `{"tool_call":{"name":"get_weather","arguments":{"city":"Paris","unit":"c"}}}`, native omitted optional `unit`; both validated against schema; both answered `The current temperature in Paris is 18°C.` after a plain-text tool result and returned plain text (`Hello` / `Hello!`) on the no-tool negative. That earlier run used external prompt-level JSON only; no native `tool_calls` exist. The later `fim_bridge` adapter (section 3.6 and EVALUATION section 11) now exposes standard Chat Completions `tool_calls`/`tool_choice` from validated prompt JSON, still emulated and explicitly labelled non-native.
- Images/vision: FIM metadata (`gpt-41-copilot`) is streaming-only and request schema has no image/messages field; images become the explicit marker plus warning, no silent fallback. Native `gpt-4.1` answered `Red` for a 16x16 red PNG data URL with the current shim headers (HTTP 200, model `gpt-4.1-2025-04-14`); one synthetic image only.
- Quota: `chat` 200/200 unchanged; `completions` 1998→1988 for 10 FIM calls; `premium_interactions` 0/0. FIM calls clearly consumed completions; this is not free/unlimited use.

Extended 2026-12-19 evaluation (details in EVALUATION.md): a 16-turn stateful conversation passed 16/16 checks on both FIM and native `gpt-4.1`, with FIM prompt chars 281→2140 and native prompt tokens 67→514; FIM showed one fabricated `<|user|>` continuation (turn 6) and leading newlines, native none. Two sandboxed agentic tasks (bug-fix repo and local-doc research) both passed final checks/artifacts: FIM used 5+8 model calls, 11 valid prompt-level tool calls, 0 invalid JSON/retries, and used a failing test result to fix its answer JSON; native used 5+5 model calls, 11 tool calls. Later on the same date a stateful `fim_bridge` extension transport added per-request buffering, nonce role hardening, a standard Chat Completions `tool_calls` adapter and live checks; see section 3.6 and EVALUATION section 11. Five FIM vision probes (negative control, base64 data-URL text red/blue, `images` field red/blue) all returned `NO_IMAGE`; the `images` field was accepted and ignored, while native `gpt-4.1` returned `Red`/`Blue` for the same PNGs. Extended quota: 34 FIM calls moved completions 1988→1954 (immediate snapshots can lag), chat 200/200 unchanged; no free/unlimited claim.

### 3.6 Template/token mechanism vs transport vs vision embeddings; image-aware FIM research (2026-12-19)

Question: can an image be combined with prefix/suffix FIM, either on Copilot or in common inference stacks? Three layers must be separated:

1. **Template/token mechanism**: FIM is a token layout around prefix, suffix and middle, learned by code models and applied by the tokenizer/chat or completion template. vLLM `DeepseekV4Renderer` implements only `deepseek_v4`'s `render_completion_suffix`: `prefix`/`suffix` wrapped by `｜` (U+FF5C) and `▁` (U+2581) sentinels, e.g. `<｜fim▁begin｜>{prefix}<｜fim▁hole｜>{suffix}<｜fim▁end｜>`; the base renderer returns `None` (suffix unsupported). SGLang registers `deepseek_coder`, `star_coder` (`<fim_prefix>`, `<fim_suffix>`, `<fim_middle>`) and `qwen_coder` (`<|fim_prefix|>`, `<|fim_suffix|>`, `<|fim_middle|>`), with `FimPosition.MIDDLE` or `END`. llama.cpp `format_prompt_infill` uses model FIM tokens (`[FIM_REP]`, `[FIM_SEP]`, `[FIM_PRE]`, `[FIM_SUF]`, `[FIM_MID]`). These are text/token-string transformations only; they carry no pixels.
2. **Wire transport / API surface**: vLLM `/v1/completions` has `CompletionRequest.suffix` (and `prompt_embeds`), but explicit checks reject `suffix` with `echo`, `prompt_embeds` or `truncate_prompt_tokens`; suffix requires a text prompt and `render_completion_suffix`; its completion path has no `image_url` content parts. SGLang `/v1/completions` has `CompletionRequest.suffix`, `images_config` and `mm_processor_kwargs`, but `serving_completions` builds `GenerateReqInput` with `text`/`input_ids` and no `image_data`; FIM template application (`generate_completion_prompt_from_request`) is pure text. llama.cpp `/completion` accepts a multimodal prompt object `{"prompt_string": ..., "multimodal_data": [base64...]}` with media markers, but its `/infill` handler explicitly rejects a non-string `prompt` and calls `format_prompt_infill` with a comment that the prompt tokens could "maybe be multimodal"; its OpenAI `/v1/completions` explicitly rejects `suffix` (`unsupported_params`). Copilot FIM wire evidence is `prompt`/`suffix` strings only; `images` was accepted as an unknown field and ignored. No first-class image-bearing FIM wire field was found in these servers or in Copilot docs/source searches.
3. **Vision embeddings / prefill**: an image path needs a media loader, a vision encoder/projector and placeholder-token expansion into embedding-space features (`multi_modal_data`/`mm_kwargs`). vLLM's `DeepseekV4Renderer.render_messages` uses `parse_chat_messages`/`mm_data` on the chat path and `_build_prompt` attaches `multi_modal_data`; `BaseMultiModalProcessor.apply` runs the HF multimodal processor, applies prompt updates (image placeholder expansion to feature size) and returns `mm_kwargs`/`mm_hashes`/`mm_placeholders`. SGLang's chat path uses `_process_messages` and `mm_processor.process_mm_data_async(image_data=..., input_text=...)`; the chat protocol has `image_url` content parts (`ChatCompletionMessageContentImagePart`), while the completion request has no image payload field. Sending base64 text or an ignored JSON field does not enter any of these paths.

**Aria token-name collision.** vLLM's multi-image example for `rhymes-ai/Aria` uses the literal prompt fragment `<fim_prefix><|img|><fim_suffix>` as an image placeholder inside a chat template (`<|im_start|>user\n{placeholders}{question}...`) and passes `image_data` plus the multimodal projector. Those tokens are Aria's multimodal placeholder delimiters, not code FIM prefix/suffix tokens; the image is still preprocessed into vision embeddings. Search hits with `<fim_prefix>` and `<|img|>` should therefore not be read as evidence of image-aware code FIM.

**Broad search result.** Web/GitHub searches for image-aware FIM, multimodal fill-in-the-middle, VLM infill and image+prefix/suffix completion did not identify an established hosted API with first-class image+FIM wire fields. Text FIM APIs (e.g. DeepSeek FIM completion) document prefix/suffix text only; Hugging Face inference-pro and academic FIM work (e.g. arXiv 2412.16589, 2509.24637) are code/text infill; image-conditioned code generation demos use chat multimodal messages (multimodal conversation) rather than FIM; "VLM infill" searches mostly surface image inpainting or vision-language masking, not image+code-FIM. This is a bounded search result, not proof of absence everywhere.

Candidate approaches and experiment outcomes:

| Candidate | Mechanism | Result / evidence | Status |
|:---|:---|:---|:---|
| FIM image-bearing wire field | Send `images`/image payload alongside `prompt`/`suffix` to Copilot FIM | Live probes: base64 data-URL text red/blue returned `NO_IMAGE`; `images:[data URL]` red/blue returned HTTP 200 `NO_IMAGE` and had no effect; FIM request builder/source has `prompt`/`suffix` only | Blocked on Copilot; no image perception |
| FIM template/token + vision payload bridge | Inject FIM sentinels and ask Copilot FIM to consume image attachment/tokens/embeddings | Copilot FIM has no image prefill, media loader or projector on this endpoint; base64 text is only text; vLLM/SGLang/llama.cpp code paths separate FIM text rendering from multimodal chat/prefill | Blocked for Copilot; would need server/model-level multimodal FIM support |
| Native multimodal preprocessor / explicit routing | Route image requests to native chat `image_url` (`gpt-4.1`), not FIM | Live red/blue PNG probes: native `gpt-4.1` returned `Red`/`Blue`; FIM returned `NO_IMAGE` | Works on native lane; not FIM; requires explicit operator routing, no silent fallback |
| OCR/caption-to-text fallback | Convert image to text externally, then send text into FIM | Not implemented; even if added it would be a clearly labelled lossy text fallback, not image perception by FIM | Not a FIM image path; would require explicit disclosure |

Because the first two approaches are blocked by evidence, the mixed image+text/tool E2E acceptance matrix (2+ images same request, images across turns, tools before/after images) is not claimed or implemented for FIM. The native lane remains the only verified vision path; `github_copilot--fim_chat_completions` stays text-only with the explicit image-omission marker/log and no silent fallback. If a future endpoint exposes image-bearing FIM input and prefill, `chat_to_fim`/`fim_bridge` metadata is the natural extension point, but no such capability is claimed now.

Source links (pinned commits inspected 2026-12-19):

- vLLM commit `f943c94721223f4f11613370a8c01f832943f471`: [`vllm/entrypoints/openai/completion/protocol.py`](https://github.com/vllm-project/vllm/blob/f943c94721223f4f11613370a8c01f832943f471/vllm/entrypoints/openai/completion/protocol.py), [`vllm/renderers/online_renderer.py`](https://github.com/vllm-project/vllm/blob/f943c94721223f4f11613370a8c01f832943f471/vllm/renderers/online_renderer.py), [`vllm/renderers/base.py`](https://github.com/vllm-project/vllm/blob/f943c94721223f4f11613370a8c01f832943f471/vllm/renderers/base.py), [`vllm/renderers/deepseek_v4.py`](https://github.com/vllm-project/vllm/blob/f943c94721223f4f11613370a8c01f832943f471/vllm/renderers/deepseek_v4.py), [`vllm/multimodal/processing/processor.py`](https://github.com/vllm-project/vllm/blob/f943c94721223f4f11613370a8c01f832943f471/vllm/multimodal/processing/processor.py), [`vision_language_multi_image_offline.py` (Aria placeholder)](https://github.com/vllm-project/vllm/blob/f943c94721223f4f11613370a8c01f832943f471/examples/generate/multimodal/vision_language_multi_image_offline.py), [`docs/serving/online_serving/openai_compatible_server.md`](https://github.com/vllm-project/vllm/blob/f943c94721223f4f11613370a8c01f832943f471/docs/serving/online_serving/openai_compatible_server.md).
- SGLang commit `05d95f563872c0bf1a89fa8a6661b40508d36a05`: [`python/sglang/srt/parser/code_completion_parser.py`](https://github.com/sgl-project/sglang/blob/05d95f563872c0bf1a89fa8a6661b40508d36a05/python/sglang/srt/parser/code_completion_parser.py), [`python/sglang/srt/entrypoints/openai/serving_completions.py`](https://github.com/sgl-project/sglang/blob/05d95f563872c0bf1a89fa8a6661b40508d36a05/python/sglang/srt/entrypoints/openai/serving_completions.py), [`python/sglang/srt/entrypoints/openai/protocol.py`](https://github.com/sgl-project/sglang/blob/05d95f563872c0bf1a89fa8a6661b40508d36a05/python/sglang/srt/entrypoints/openai/protocol.py), [`python/sglang/srt/entrypoints/openai/serving_tokenize.py`](https://github.com/sgl-project/sglang/blob/05d95f563872c0bf1a89fa8a6661b40508d36a05/python/sglang/srt/entrypoints/openai/serving_tokenize.py).
- llama.cpp commit `517de4be6d22b2a9d6612a384d8d4520ba519cd5`: [`tools/server/README.md`](https://github.com/ggml-org/llama.cpp/blob/517de4be6d22b2a9d6612a384d8d4520ba519cd5/tools/server/README.md), [`tools/server/server-context.cpp`](https://github.com/ggml-org/llama.cpp/blob/517de4be6d22b2a9d6612a384d8d4520ba519cd5/tools/server/server-context.cpp), [`tools/server/server-common.cpp`](https://github.com/ggml-org/llama.cpp/blob/517de4be6d22b2a9d6612a384d8d4520ba519cd5/tools/server/server-common.cpp).
- Background search: [DeepSeek FIM completion docs](https://api-docs.deepseek.com/guides/fim_completion/), [Hugging Face inference-pro (infilling)](https://github.com/huggingface/blog/blob/main/inference-pro.md), [arXiv 2412.16589](https://arxiv.org/abs/2412.16589), [arXiv 2509.24637](https://arxiv.org/abs/2509.24637).

## 4. Extension integration and recommendations

Implemented in this package on 2026-12-19:

- `github_copilot--chat_completions` in `chat/llm/provider.yaml` (canonical lane directory under the vendor manifest).
- `github_copilot--fim_chat_completions` in `fim2chat/llm/` plus `transport/` (`fim_bridge`): separate experimental lossy opt-in FIM prototype; fixed engine `gpt-41-copilot`, empty suffix, flattened messages with nonce role delimiters and escaping, text-only upstream, no native tool_calls/usage; stateful per-request adapter emits standard Chat Completions text/tool_calls (emulated) with IDs, multiple calls, finish_reason and tool_choice validation/errors; output sanitation without hiding text; explicit image omission marker/log and no silent fallback; model list offers only `completion` entries; never default and no fallback.
- `github_copilot--embedding` at `/embeddings`, using core's `openai` embeddings format; `model_list_transform` keeps only entries whose `capabilities.type` is `embeddings`.
- `github_copilot--systemone` at `/v1/systemone`, using core's `systemone` decisions format; `model_list_transform` keeps entries whose `supported_endpoints` includes `/v1/systemone`.
- `github_copilot--openai_decisions` at `/v1/decisions`, using core's `openai_decisions` decisions format; `model_list_transform` keeps entries whose `supported_endpoints` includes `/v1/decisions`.
- `quota.py` zero-entitlement handling improved to `status: "not_included"` and `used_percent: None` for a 0-of-0 non-unlimited bucket, while still reporting it as blocking/exhausted. Live-shaped unit tests added.
- The chat lane's model list remains unfiltered (matching the previous behavior): all 47 entries are shown there. The embedding, decision and FIM lanes filter their own pickers. Operators should still pick models that are actually callable for the account; catalog presence is not entitlement.
- Bounded live probes confirmed embeddings batching/dimensions/error behavior and decision `predicate`/`choice`/`score` and `noul`/`choice`/`score` schemas. Quota snapshots before/after were unchanged; do not infer free/unlimited billing. Empirical calibration of decision probabilities was not established (one controlled sample per model).

Operational caveats to keep in mind:

- The quota probe has no embeddings or decisions bucket to show; its three windows are chat, completions and premium interactions only. Before/after snapshots around the bounded probes were identical. Do not infer free or unlimited embeddings/decisions from a 200 response or from bucket absence.
- The FIM prototype's flattened prompt has no enforcement of prompt length; the official client default was 500 max tokens, but server limits and truncation behavior were not measured. Chat-quality claims and native tool semantics are not claimed; the adapter is emulated prompt-level protocol adaptation. `n > 1` returns choice 0 only (warning).
- The account snapshot's `premium_interactions` bucket is not included (0 of 0), not an exhausted paid pool.
- The native chat/embedding/decision HTTP lanes originally lacked dynamic per-request headers (`X-Initiator`, `Copilot-Vision-Request`); the 2026-12-20 follow-up implements them for the native chat lane through `copilot_http` (see section 4). The FIM `fim_bridge` transport still does not implement them and remains text-only; native `gpt-4.1` vision was verified only for synthetic PNG probes, not FIM.
- Only one individual account was probed. Business/enterprise hosts, policies, quotas and model access can differ. Model IDs and metadata change without notice.
- No bulk testing, quota bypass, publish or deployment was performed.

## 4. Reasoning and vision follow-up (2026-12-20)

Public sources inspected:
- `ericc-ch/copilot-api` master `src/lib/api-config.ts` (`copilotHeaders` adds `copilot-vision-request: true` when `vision`), `src/services/copilot/create-chat-completions.ts` (sets `enableVision` from any `image_url` content part; older `X-Initiator` rule checks whether any message role is `assistant`/`tool`).
- `hrz6976/copilot-api` dev (newer fork): `src/services/copilot/create-chat-completions.ts` derives `enableVision` the same way and sets `x-initiator` from the **last** message role; `src/lib/types/chat-completions.ts` carries `reasoning_effort`, `thinking_budget`, `max_completion_tokens` on requests and `reasoning_text`, `reasoning_content`, `reasoning_opaque`, `reasoning` on messages/deltas; `src/routes/messages/completions-translation.ts` maps Anthropic `thinking.budget_tokens` to `thinking_budget` and `output_config.effort` to `reasoning_effort`; `src/routes/messages/completions-stream-translation.ts` reads `reasoning_text ?? reasoning_content ?? reasoning` and `reasoning_opaque`; `src/routes/translation/chat-to-anthropic.ts` reads the same aliases.

Live catalog (2026-12-20, `GET https://api.githubcopilot.com/models`, 47 entries): `capabilities.supports` keys are `adaptive_thinking`, `dimensions`, `max_thinking_budget`, `min_thinking_budget`, `parallel_tool_calls`, `reasoning_effort`, `streaming`, `structured_outputs`, `tool_calls`, `vision`. Per-model `reasoning_effort` arrays vary (for example `gpt-5.6-luna`: `none,low,medium,high,xhigh,max`; `kimi-k3-base`: `low,high,max`). Chat entries carry `vision: true` with image limits.

Live probes on one `free_limited_copilot` account:
- Gateway `github-copilot-chat/gpt-4.1` advertises `capabilities: ["text","tools"]`; a vision request is rejected by the gateway before upstream with `every candidate lacks: vision`.
- Direct upstream `gpt-4.1` with a 16×16 blue PNG data URL and `Copilot-Vision-Request: true` + `X-Initiator: user`: HTTP 200, content `Blue`, model `gpt-4.1-2025-04-14`, usage prompt 274 / completion 1 / total 275.
- Streaming red PNG through the new `copilot_http` transport: HTTP 200, 4 chunks, text `Red.`.
- Direct upstream `gpt-4.1` with `reasoning_effort: "high"`: HTTP 400 `invalid_reasoning_effort` (`does not support reasoning effort`).
- Direct upstream `gpt-5.6-luna` and `gpt-5.6-luna-free-auto` with `reasoning_effort: "low"`: HTTP 400 `model_not_supported`; no live reasoning response field was observed on this account.

Implementation boundary: the native chat lane gets `default_capabilities: [text, vision, tools, reasoning]`, `reasoning_effort` range `low..max`, `thinking` budget → `thinking_budget`, response alias normalization to `reasoning_content`, and the `copilot_http` transport for the two dynamic headers. The FIM lane remains text-only with no image or reasoning path.
