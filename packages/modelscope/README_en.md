# <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/modelscope-color.svg" alt="modelscope logo" height="40"> modelscope

English | [中文](README_zh.md)

ModelScope API-Inference: Alibaba's model hub behind OpenAI-compatible, Anthropic-compatible and Responses endpoints. Free API-Inference for registered users.

| Provides |
|---|
| `modelscope--chat_completions` |
| `modelscope--messages` |
| `modelscope--open_responses` |

Maturity: beta. Tests pass and the lanes were called live on 2026-12-20 (see Live verification). Only the chat lane was exercised end to end (non-stream, stream, tools, tool round trip); the other two were called non-stream with tools, and `/v1/messages` was also streamed.

Moved here from `llm-rosetta-shim-contrib/providers/modelscope`.

## Setup

Create a token at <https://modelscope.cn/my/myaccesstoken> and set `MODELSCOPE_API_KEY`. The account must have email verification completed: without it every inference call answers `403 "For account security, please complete your profile via email verification"` (observed on this account before it was verified). The older docs also tie inference to a real-name-verified Alibaba Cloud account.

## Live verification (2026-12-20)

Calls used a `MODELSCOPE_API_KEY` of a verified account against `https://api-inference.modelscope.cn`. All calls were tiny (`max_tokens` at most 300).

| Call | Model | Result |
|---|---|---|
| `GET /v1/models` | n/a | 200, 43 entries, no type field, ids `org/Model` (also 200 without a key) |
| `POST /v1/chat/completions` | `Qwen/Qwen3.8-27B` | 200; `content` plus `reasoning_content`; `usage.completion_tokens_details.reasoning_tokens` |
| same, `stream: true` + `stream_options.include_usage` | same | 200; 229 chunks, `reasoning_content` and `content` deltas, one `stop`, a usage chunk, `[DONE]` |
| tool call, `tool_choice: auto` | same | 200, `tool_calls[0].function = get_weather {"city": "Paris"}`, `finish_reason: tool_calls` |
| tool-result round trip | same | 200, the model answered from the tool result |
| `POST /v1/messages` (Bearer and `x-api-key`, with `anthropic-version`) | same | 200; `text` and `thinking` blocks; with tools a `tool_use` block, `stop_reason: tool_use`; stream events `message_start`, `ping`, `content_block_*`, `message_delta`, `message_stop` |
| `POST /v1/responses` | same | 200; `reasoning` and `message` output items; with tools a `function_call` item; `stream: true` answered 200 (events not inspected) |
| `POST /v1/embeddings` | a chat model | 400 `InvalidParameter` (the request was treated as a chat call); no embedding model is in the catalogue |
| `POST /v1/rerank` | n/a | 404 |
| `POST /v1/images/generations` | `Qwen/Qwen-Image` | 200 `{"task_status": "SUCCEED", "task_id": ...}` (an async task API); the result was not fetched, so image generation is **unverified** |
| `GET /usage`, `/dashboard/billing/usage`, `/account/usage`, `/quota`, `/billing` | n/a | all 404: no usage endpoint |

### Which models answer

A one-request chat probe of all 43 catalogue ids on 2026-12-20 gave 13 working chat models: `deepseek-ai/DeepSeek-V4-Pro-0813`, `deepseek-ai/DeepSeek-V4.1-Flash-1017`, `MiniMax/MiniMax-M1-80k`, `opencompass/CompassJudger-1-32B-Instruct`, `Qwen/Qwen3.8-27B`, `Qwen/Qwen3.8-Flash-Next`, `Qwen/Qwen4-35B-A3B`, `Shanghai_AI_Laboratory/Intern-S2-Preview`, both `XGenerationLab/XiYanSQL-QwenCoder-32B-*` ids and three `XingChen-AGI/*` ids. The others failed per model, and nothing in the catalogue predicts which:

- `400 "Model id : <id> , has no provider supported"`: the largest group (for example `Qwen/Qwen3.5-*`, `stepfun-ai/Step-*`, `ZhipuAI/GLM-5.2`, `moonshotai/Kimi-K3.1-Pro`, `MiniMax/MiniMax-M3`).
- `401` (`授权令牌无效`, `user token expired`, `The model does not exist or you do not have access to it`): for example the `PaddlePaddle/ERNIE-4.5-*`, `Shanghai_AI_Laboratory/Intern-S1*`, `OpenGVLab/InternVL3_5-241B-A28B` and `MedAIBase/AntAngelMed` ids.
- `403` early access (`early-access/EA-29B-A4B`) and `403 Invalid auth header` for the two image-editing models.
- `404 model_not_found` (`nex-agi/*`).
- `429` busy: `ZhipuAI/GLM-4.7-Flash` (`{"error": {"code": "1305", "message": "该模型当前访问量过大，请您稍后再试"}}`); `deepseek-ai/DeepSeek-V4.1-Flash-1214` answered 429 in the sweep and 200 minutes later, so a 429 here is transient and per model.

The model list is a snapshot of one account on one day; do not read it as a catalogue guarantee.

## Quirks

- Each chat choice carries both `message` and `delta`, plus `reasoning_content` and empty `function_calls` and `tool_calls` keys. Reasoning models can spend a small `max_tokens` entirely on `reasoning_content` and return an empty `content`.
- Error envelopes differ: chat uses `{"error": {"message", "request_id"}}` or `{"error": {"code", "message"}}`; some 401 and 403 bodies are the gateway's own `{"traceId", "msgCode", ...}` or `{"path", "errorType", ...}`; the embeddings route used `{"errors": {"message"}}`.
- `/v1/messages` accepts the key as Bearer or as `x-api-key`.
- The image-editing models are in `/v1/models` but refuse chat; the chat picker drops ids containing `image` (`llm/*/transforms.py`).

## Quota

There is no usage endpoint, and no response carried a rate-limit header (200, 400, 401, 403 and 429 were all checked; the header names seen are CORS, `X-Dashscope-*`, `X-Request-Id` and timing headers). The 2000 calls per day and 500 per model figures come from a 2026-11-13 measurement and were **not** re-measured: do not quote them as current.

The quota probe (`quota.py`) is declared `in_band` on all three lanes: it never polls, and classifies an HTTP 429 as a 60-second cooldown. Caveat: the live 429s are per model, not per account, so a cooldown on the credential after one busy model is coarser than the evidence supports. Whether the gateway applies the cooldown to the credential or to the model is not confirmed here.

`error_class_rules`: a 403 body matching `email verification|account security` is classified `credential`; other 4xx pass through.

## Not provided

- **Embeddings lane**: no embedding model in the catalogue.
- **Rerank lane**: `/v1/rerank` is 404.
- **Image lane**: the async task API exists (`/v1/images/generations` returned a task id) but the result flow was not exercised.
- **Decisions lane**: not applicable; ModelScope has no decision-style API.

## Tests

`python -m pytest packages/modelscope -q`: offline, synthetic fixtures. Covers registration of all three lanes, the in-band probe (429 classification, malformed bodies, resolution reports unsupported), the model-list transform on every lane (image models dropped, malformed entries skipped) and the 403 rule. Streaming and tool-call behaviour were checked live, not in CI.
