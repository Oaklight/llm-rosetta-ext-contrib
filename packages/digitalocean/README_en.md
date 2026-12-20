# <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/digitalocean.svg" alt="digitalocean logo" height="40"> digitalocean

English | [中文](README_zh.md)

DigitalOcean Serverless Inference: OpenAI-compatible Chat Completions, Responses and Anthropic Messages lanes plus embeddings and rerank, over DigitalOcean-hosted and third-party foundation models, signed with a model access key.

| Provides | Default base URL | Credential |
|:---|:---|:---|
| `digitalocean--chat_completions` | `https://inference.do-ai.run/v1` | `MODEL_ACCESS_KEY` |
| `digitalocean--open_responses` | `https://inference.do-ai.run/v1` | `MODEL_ACCESS_KEY` |
| `digitalocean--messages` | `https://inference.do-ai.run/v1` | `MODEL_ACCESS_KEY` |
| `digitalocean--embedding` | `https://inference.do-ai.run/v1` | `MODEL_ACCESS_KEY` |
| `digitalocean--rerank` | `https://inference.do-ai.run/v1` | `MODEL_ACCESS_KEY` |

Maturity: beta. Tests pass; live verification was done on 2026-12-20 (chat, stream, tools, discovery, embeddings, rerank, responses, messages — see below).

## Endpoint survey (live, 2026-12-20)

| Endpoint | Result |
|:---|:---|
| `GET /v1/models` | 200; 71 entries, no capability type field. Ids mix chat, embeddings, rerank, image, TTS and video models, plus `router:*` entries and `typesafe-jev-1.13.0`. |
| `POST /v1/chat/completions` | 200 non-stream and SSE stream; tool calls (single, parallel, `tool_choice: none/required`); `response_format` json_object; `reasoning_effort` on reasoning models; usage chunk under `stream_options.include_usage`. |
| `POST /v1/embeddings` | 200; OpenAI shape (`data[].embedding`, `usage`). Works for `all-mini-lm-l6-v2`, `bge-m3`, `e5-large-v2`, `gte-large-en-v1.5`, `multi-qa-mpnet-base-dot-v1`, `qwen3-embedding-0.6b`. |
| `POST /v1/rerank` | 200; Cohere shape (`results[].index/relevance_score`) for `bge-reranker-v2-m3`. |
| `POST /v1/responses` | 200; Responses shape, wired as `digitalocean--open_responses`. Non-stream, SSE stream, function tools (`strict` required), reasoning output items. |
| `POST /v1/messages` | 200; Anthropic Messages shape, wired as `digitalocean--messages`. Non-stream, SSE stream, `tool_use`/`tool_result` round trip, `thinking` blocks. |
| `POST /v1/images/generations` | 403 `not available for your subscription tier` (for `openai-gpt-image-2`). |
| async-invoke paths | 404; no async-invoke endpoint found. |
| `api.digitalocean.com/v2/*` (billing, account) | 403 `Forbidden` for a model access key — no usage/balance read exists for this credential. |

## Live verification (2026-12-20)

Called with a model access key against `https://inference.do-ai.run/v1` (small `max_tokens`, minimal spend):

- Discovery: `GET /v1/models` returned 71 models.
- Chat: `mistral-3-14B`, `deepseek-v4.1-flash`, `glm-5.3-flash`, `openai-gpt-oss-120b` answered non-stream and stream. `openai-gpt-4o-mini`, `openai-gpt-5.4-nano` and `anthropic-claude-*` (via `/v1/messages`) answered `403 not available for your subscription tier`.
- Stream: SSE with `data:` lines, `[DONE]` terminator, empty-first-delta chunk, and (with `stream_options.include_usage: true`) a final chunk with an empty `choices` array carrying `usage` (with `cache_created_input_tokens`, `cache_creation`, `cache_read_input_tokens`, `speed`). Requires `stream_options.include_usage`; without it no usage chunk is sent.
- Reasoning models (`deepseek-v4.1-flash`, `openai-gpt-oss-120b`) stream `delta.reasoning_content` and honour `reasoning_effort`. With a tiny `max_tokens`, reasoning consumes the budget and `content` comes back `null` with `finish_reason: "length"`.
- Tools: `mistral-3-14B` returned a parallel tool call for two cities; a full tool round trip succeeded. Tool-call ids are 9-char alphanumeric (e.g. `zxe3xe3qc`); the server refuses other lengths with 400 (see quirks).
- Responses (`POST /v1/responses`): `mistral-3-14B`, `deepseek-v4.1-flash`, `openai-gpt-oss-120b`, `glm-5.3-flash`, `kimi-k2.6`, `qwen3.8-max`, `minimax-m3.1-flash` and `nemotron-3.5-super-vl` answered non-stream and (mistral-3-14B) stream. SSE event sequence is the standard Responses one (`response.created` … `response.completed`). `deepseek-v4.1-flash` emits a `reasoning` output item with `reasoning_text` content; usage carries `output_tokens_details.reasoning_tokens`. Function tools require an explicit boolean `strict` (omitting it is a 400); with `"strict": false` a `function_call` / `function_call_output` round trip succeeded. Reasoning can be steered with `reasoning: {"effort": ...}` (accepted with 200; effect not verified). `openai-gpt-4o-mini` and `anthropic-claude-haiku-4.5` answer 403.
- Messages (`POST /v1/messages`): the same eight models answered non-stream; `mistral-3-14B` and `deepseek-v4.1-flash` streamed (`message_start`, `content_block_*`, `message_delta`, `message_stop`). Auth works as `x-api-key` (the scheme default, with `anthropic-version: 2023-06-01`) and also as `Authorization: Bearer`; `anthropic-version` is not required upstream (a request without it answered 200). Tool use round trip works (`tool_use` → `tool_result`). `thinking: {"type": "enabled"|"disabled"}` is honoured; thinking blocks come back with an empty signature (stream) or none (non-stream). `openai-gpt-4o-mini` and `anthropic-claude-haiku-4.5` answer 403. `output_config.effort` was accepted with 200; effect not verified.
- Embeddings: all six models above answered 200.
- Rerank: `bge-reranker-v2-m3` answered 200.
- Errors observed: 400 (malformed body; `reasoning_effort` on `mistral-3-14B`), 401 (`{"id": "Unauthorized", ...}`), 403 (tier-gated model), 404 (unknown model). No 200-with-error observed. No 429 observed (not provoked).

## Quirks

- **Tool-call ids must be 9 alphanumeric characters.** The server mints 9-char ids and echoes them; a client-sent id of any other length is rejected with `400 {"error": {"message": "Tool call id was ... but must be a-z, A-Z, 0-9, with a length of 9.", "type": "invalid_request_error"}}`. Round-tripping server-issued ids works.
- **`reasoning_effort` on non-reasoning models**: `mistral-3-14B` rejects it with 400 `chat_template is not supported for Mistral tokenizers.`
- **Error shapes differ by status and by endpoint.** 401 is `{"id": "Unauthorized", "message": "Unable to authenticate you"}`; other errors are `{"error": {"message", "type"}, "message": ..., "status_code": N}` on chat/embeddings/rerank. `/v1/responses` uses `{"error": {"code", "message", "param", "type"}}` (e.g. `invalid_request_error`, `not_found_error`, `authentication_error`). `/v1/messages` uses `{"error": {"message", "type"}, "request_id": "", "type": "error", "source": "digitalocean"}`. No 200-with-error body was observed, so no error-class rules are declared.
- **Responses tools need `strict`.** Omitting `strict` on a function tool is a 400 (`function.strict Input should be a valid boolean`); `"strict": false` works and the ids follow the 9-char rule (`w8MeE2B4s`).
- **Messages thinking blocks are unsigned.** They carry an empty `signature` (stream) or none (non-stream); the lane sets `unsigned_blocks: preserve` so they are kept as metadata rather than replayed as signed thinking.
- **403 is per-model, not account-wide.** "this model is not available for your subscription tier" means the model is gated on this key; other models keep working. It is not treated as a quota signal.
- **Tool calls in non-stream responses**: `finish_reason: "tool_calls"`, `message.tool_calls[].function.arguments` as a JSON string. `tool_choice: "required"` and `"none"` both honored.
- **`max_tokens` and `max_completion_tokens`** are both accepted (verified on `deepseek-v4.1-flash`).
- **Embeddings**: `dimensions` is accepted but ignored — the returned vector keeps the model's native length. A plain string `input` is accepted as well as a list.
- **Rerank**: `top_n` is accepted but not honored (all documents are scored).
- **Rate-limit headers** on every response: `x-ratelimit-limit/remaining/reset-requests`, `x-ratelimit-*-tokens-per-minute`, `x-ratelimit-*-tokens-per-day`, plus `x-ratelimit-*-embedding-tokens-per-*` on embeddings calls (all listed in `access-control-expose-headers`). The quota contract cannot read response headers, so these are informational only (see Quota).

## Model catalogue notes

The `/v1/models` listing has no capability type. The chat, Responses and Messages lanes exclude the non-chat ids observed on 2026-12-20 (embeddings, rerank, `openai-gpt-image-2`, `stable-diffusion-3.5-large`, `qwen3-tts-voicedesign`, `wan2-2-t2v-a14b`) via `llm/<format>/transforms.py`; new non-chat models DigitalOcean adds will pass through until the list is updated. The embeddings and rerank lanes keep only the ids verified live. The catalogue carries `context_length` and `max_output_tokens` for many (not all) entries.

The key used for verification was issued against a tier that cannot call the `anthropic-*`, `openai-gpt-4o-mini`, `openai-gpt-5.4-nano` or `openai-gpt-image-2` models; other models on the list were not individually exercised.

## Quota

Unsupported for polling. The model access key is refused by the DigitalOcean public API (`403` on `/v2/account` and billing paths) and Serverless Inference has no usage or balance endpoint; spend is shown in the Control Panel and capped per key there. The llm lanes declare an in-band probe instead: an HTTP 429 demotes the credential for 60 seconds. Any other status is not a quota signal — in particular the per-model 403 tier refusal is not.

## What is not wired

- Image generation and async-invoke endpoints are not available/verified for this key.
- No decisions lane: the vendor offers no decision-style API matching the decisions format.

## Develop

- `llm-rosetta ext check .` validates this folder (manifest, tree, packaging).
- Import only the standard library and `llm_rosetta.contracts`.
