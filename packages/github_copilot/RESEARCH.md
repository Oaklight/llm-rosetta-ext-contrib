# GitHub Copilot: sanitized research notes (2026-12-19)

These notes record what a single individual account exposed on 2026-12-19. They contain no tokens, account identifiers or request headers with credentials. The model table is sanitized vendor metadata from `GET https://api.githubcopilot.com/models`; model IDs and names are public vendor identifiers.

Method: the stored device-flow credential was used to mint a Copilot bearer token through the extension's own exchange. Live model-plane probes were minimal and normal-rate (one `/models` read, controlled embedding/decision probes, one FIM probe); no bulk sweep, retry loop or quota workaround was used. The account snapshot was read once at `GET https://api.github.com/copilot_internal/user` with the GitHub token.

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
- `premium_interactions` has zero entitlement and is not unlimited. It must be read as **not included**, not as "100% used" or "unlimited". `quota.py` maps zero-entitlement buckets to `status: "not_included"` and `used_percent: None` (still `exhausted: true`).
- `quota_reset_date` is `2027-01-01` on this snapshot. The reset date alone does not say which buckets reset or how billing meters embeddings/decisions.
- The probe read is advisory. It is authenticated with the GitHub token and must not be used to demote the model credential.

## 3. Wire formats observed

### 3.1 Chat Completions (implemented)

- `POST https://api.githubcopilot.com/chat/completions`
- `Authorization: Bearer <copilot token>` plus the provider manifest's static editor fingerprint headers, `x-request-id`, and the token exchange's second role for usage.
- Standard OpenAI Chat Completions JSON; SSE uses `text/event-stream` with `data: {...}` chunks ending `data: [DONE]`.
- `tools` and forced `tool_choice` worked in the live tool smoke. The vendor returned `finish_reason: "stop"` while `tool_calls` was present; downstream code should inspect `tool_calls` rather than rely on that finish reason.
- Not implemented: per-request `X-Initiator` and `Copilot-Vision-Request` headers; vision was not probed.

### 3.2 Embeddings (implemented lane `github_copilot--embedding`)

- `POST https://api.githubcopilot.com/embeddings`
- Same bearer token and static fingerprint headers.
- Request: `{"model": "<id>", "input": ["..."], "dimensions": <optional int>}`. Array input is required in practice: a string input returned HTTP 400 `text/plain` `Bad Request` with no JSON detail. Core's `openai` embedding converter normalizes a string input to a list.
- Response observed: `{"data": [{"index": 0, "embedding": [...]}], "usage": {"prompt_tokens": 2, "total_tokens": 2}}`. Top-level `object` and `model` were absent; the converter fills the response envelope and model default.
- Catalog models: `text-embedding-3-small` (max_inputs 512, supports dimensions, tokenizer cl100k_base), `text-embedding-3-small-inference` (same family/tokenizer/supports, limits null), `text-embedding-ada-002` (limits max_inputs 512, supports empty, version string `text-embedding-3-small`). Only the first two were probed.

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

### 3.4 FIM / inline completion (researched, NOT exposed as a chat lane)

Source findings: `github/copilot.vim`'s `copilot-language-server` 1.408.0 and the FIM client code use:

- `POST https://copilot-proxy.githubusercontent.com/v1/engines/{engineModelId}/completions` (default model `gpt-41-copilot`; legacy `gpt-4o-copilot` references exist).
- Request body keys: `prompt` (prefix), `suffix`, `max_tokens`, `temperature`, `top_p`, `n`, `stop`, `stream`, `extra`; header `OpenAI-Intent: copilot-ghost` plus the same editor fingerprint family.
- Client defaults seen in the language server: `DEFAULT_MAX_COMPLETION_LENGTH=500`, `DEFAULT_MAX_PROMPT_LENGTH=8192-500=7692`, `DEFAULT_NUM_SNIPPETS=4`, default stops such as `["   ", "\n```"]`. These are client defaults, not measured server limits.
- Live probe with engine `gpt-41-copilot`, prefix/suffix and `stream: true` answered 200 with legacy completion chunks: `choices[].text`, no `model`, no `usage`, no `tool_calls`, and `finish_reason` only `stop`.
- Catalog entry: `gpt-41-copilot`, type `completion`, vendor Azure OpenAI, family `gpt-4.1`, tokenizer o200k_base, supports `streaming` only, limits null, policy null.

Why it is not exposed as a chat-completions-like interface:

- **Lossy mapping:** chat messages carry roles, system instructions, tool schemas and tool results; FIM carries only a text prefix and suffix. A naive flattening loses the role/tool structure, cannot reliably preserve tool calls, and has no response fields for `tool_calls`, model identity, usage, refusal or role.
- **Misclassification risk:** GitHub's inline-completion lane is intended for code completions in an editor. Routing generic chat through it would misrepresent the traffic and could be a terms/entitlement violation, not a clever transport choice. The local mock prototype in `/tmp/copilot-fim-prototype/fim_as_chat_mock.py` demonstrated the loss list without network calls.
- **Recommendation:** do not implement FIM as a generic chat transport, and do not use it to bypass quotas. If a future use case is strictly editor-style code completion and the project accepts a separate non-chat lane, expose it as an explicit completion format with prompt/suffix semantics; that is outside this chat-focused shim and was not implemented.

## 4. Extension integration and recommendations

Implemented in this package on 2026-12-19:

- `github_copilot--chat_completions` (existing; unchanged behavior).
- `github_copilot--embedding` at `/embeddings`, using core's `openai` embeddings format; `model_list_transform` keeps only entries whose `capabilities.type` is `embeddings`.
- `github_copilot--systemone` at `/v1/systemone`, using core's `systemone` decisions format; `model_list_transform` keeps entries whose `supported_endpoints` includes `/v1/systemone`.
- `github_copilot--openai_decisions` at `/v1/decisions`, using core's `openai_decisions` decisions format; `model_list_transform` keeps entries whose `supported_endpoints` includes `/v1/decisions`.
- `quota.py` zero-entitlement handling improved to `status: "not_included"` and `used_percent: None` for a 0-of-0 non-unlimited bucket, while still reporting it as blocking/exhausted. Live-shaped unit tests added.
- The chat lane's model list remains unfiltered (matching the previous behavior): all 47 entries are shown there. The three new lanes filter their own pickers. Operators should still pick models that are actually callable for the account; catalog presence is not entitlement.

Operational caveats to keep in mind:

- The quota probe has no embeddings or decisions bucket to show; its three windows are chat, completions and premium interactions only. Do not infer free or unlimited embeddings/decisions from a 200 response or from the absence of a bucket.
- The account snapshot's `premium_interactions` bucket is not included (0 of 0), not an exhausted paid pool.
- The provider still lacks dynamic per-request headers (`X-Initiator`, `Copilot-Vision-Request`) and has not verified vision.
- Only one individual account was probed. Business/enterprise hosts, policies, quotas and model access can differ. Model IDs and metadata change without notice.
- No bulk testing, quota bypass, publish or deployment was performed.
