# <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/digitalocean.svg" alt="digitalocean logo" height="40"> digitalocean

[English](README_en.md) | 中文

DigitalOcean Serverless Inference:OpenAI 兼容的 Chat Completions、Responses 和 Anthropic Messages lane,外加 embeddings 和 rerank,覆盖 DigitalOcean 托管和第三方的基础模型,使用 model access key 签名。

| 提供 | 默认 base URL | 凭据 |
|:---|:---|:---|
| `digitalocean--chat_completions` | `https://inference.do-ai.run/v1` | `MODEL_ACCESS_KEY` |
| `digitalocean--open_responses` | `https://inference.do-ai.run/v1` | `MODEL_ACCESS_KEY` |
| `digitalocean--messages` | `https://inference.do-ai.run/v1` | `MODEL_ACCESS_KEY` |
| `digitalocean--embedding` | `https://inference.do-ai.run/v1` | `MODEL_ACCESS_KEY` |
| `digitalocean--rerank` | `https://inference.do-ai.run/v1` | `MODEL_ACCESS_KEY` |

成熟度:beta。测试通过;实机验证于 2026-12-20 完成(chat、流式、tools、发现、embeddings、rerank、responses、messages,见下文)。

## 端点调查(实机,2026-12-20)

| 端点 | 结果 |
|:---|:---|
| `GET /v1/models` | 200;71 条,无能力 type 字段。id 混合了 chat、embeddings、rerank、图像、TTS 和视频模型,另有 `router:*` 条目和 `typesafe-jev-1.13.0`。 |
| `POST /v1/chat/completions` | 200,非流式和 SSE 流式均可;tool calls(单个、并行、`tool_choice: none/required`);`response_format` json_object;推理模型上的 `reasoning_effort`;`stream_options.include_usage` 下的 usage chunk。 |
| `POST /v1/embeddings` | 200;OpenAI 格式(`data[].embedding`、`usage`)。适用于 `all-mini-lm-l6-v2`、`bge-m3`、`e5-large-v2`、`gte-large-en-v1.5`、`multi-qa-mpnet-base-dot-v1`、`qwen3-embedding-0.6b`。 |
| `POST /v1/rerank` | 200;`bge-reranker-v2-m3` 返回 Cohere 格式(`results[].index/relevance_score`)。 |
| `POST /v1/responses` | 200;Responses 格式,接入为 `digitalocean--open_responses`。非流式、SSE 流式、function tools(必须带 `strict`)、reasoning 输出项。 |
| `POST /v1/messages` | 200;Anthropic Messages 格式,接入为 `digitalocean--messages`。非流式、SSE 流式、`tool_use`/`tool_result` 往返、`thinking` 块。 |
| `POST /v1/images/generations` | 403 `not available for your subscription tier`(针对 `openai-gpt-image-2`)。 |
| async-invoke 路径 | 404;未发现 async-invoke 端点。 |
| `api.digitalocean.com/v2/*`(计费、账号) | model access key 得到 403 `Forbidden`:该凭据无法读取用量/余额。 |

## 实机验证 (2026-12-20)

使用 model access key 调用 `https://inference.do-ai.run/v1`(小 `max_tokens`,花费极少):

- 发现:`GET /v1/models` 返回 71 个模型。
- Chat:`mistral-3-14B`、`deepseek-v4.1-flash`、`glm-5.3-flash`、`openai-gpt-oss-120b` 的非流式和流式均有响应。`openai-gpt-4o-mini`、`openai-gpt-5.4-nano` 和 `anthropic-claude-*`(经 `/v1/messages`)返回 `403 not available for your subscription tier`。
- 流式:SSE,带 `data:` 行、`[DONE]` 终止符、首个增量为空的 chunk,并且(在 `stream_options.include_usage: true` 时)最后一个 chunk 的 `choices` 数组为空并携带 `usage`(含 `cache_created_input_tokens`、`cache_creation`、`cache_read_input_tokens`、`speed`)。需要 `stream_options.include_usage`;没有它则不发送 usage chunk。
- 推理模型(`deepseek-v4.1-flash`、`openai-gpt-oss-120b`)流式返回 `delta.reasoning_content`,并遵循 `reasoning_effort`。`max_tokens` 很小时,推理会耗尽预算,`content` 返回 `null`,`finish_reason: "length"`。
- Tools:`mistral-3-14B` 对两个城市返回了并行 tool call;完整的 tool 往返成功。tool call id 是 9 个字符的字母数字串(例如 `zxe3xe3qc`);服务器以 400 拒绝其他长度(见特性)。
- Responses(`POST /v1/responses`):`mistral-3-14B`、`deepseek-v4.1-flash`、`openai-gpt-oss-120b`、`glm-5.3-flash`、`kimi-k2.6`、`qwen3.8-max`、`minimax-m3.1-flash` 和 `nemotron-3.5-super-vl` 的非流式有响应,(mistral-3-14B)流式也有响应。SSE 事件序列是标准的 Responses 序列(`response.created` … `response.completed`)。`deepseek-v4.1-flash` 输出带 `reasoning_text` 内容的 `reasoning` 输出项;usage 带有 `output_tokens_details.reasoning_tokens`。function tools 需要显式的布尔值 `strict`(省略则 400);使用 `"strict": false` 时,`function_call` / `function_call_output` 往返成功。可用 `reasoning: {"effort": ...}` 调节推理(接受并返回 200;效果未验证)。`openai-gpt-4o-mini` 和 `anthropic-claude-haiku-4.5` 返回 403。
- Messages(`POST /v1/messages`):同样这八个模型的非流式有响应;`mistral-3-14B` 和 `deepseek-v4.1-flash` 做了流式(`message_start`、`content_block_*`、`message_delta`、`message_stop`)。认证可用 `x-api-key`(scheme 默认值,带 `anthropic-version: 2023-06-01`),也可用 `Authorization: Bearer`;上游不要求 `anthropic-version`(不带它的请求返回 200)。Tool use 往返可用(`tool_use` → `tool_result`)。`thinking: {"type": "enabled"|"disabled"}` 被遵循;thinking 块返回空 signature(流式)或没有 signature(非流式)。`openai-gpt-4o-mini` 和 `anthropic-claude-haiku-4.5` 返回 403。`output_config.effort` 被接受并返回 200;效果未验证。
- Embeddings:上面全部六个模型都返回 200。
- Rerank:`bge-reranker-v2-m3` 返回 200。
- 观察到的错误:400(格式错误的请求体;`mistral-3-14B` 上的 `reasoning_effort`)、401(`{"id": "Unauthorized", ...}`)、403(受层级限制的模型)、404(未知模型)。未观察到 200 带错误的情况。未观察到 429(未主动触发)。

## 特性

- **tool call id 必须是 9 个字母数字字符。** 服务器生成 9 个字符的 id 并原样回传;客户端发送其他长度的 id 会被拒绝,返回 `400 {"error": {"message": "Tool call id was ... but must be a-z, A-Z, 0-9, with a length of 9.", "type": "invalid_request_error"}}`。往返使用服务器签发的 id 可行。
- **非推理模型上的 `reasoning_effort`**:`mistral-3-14B` 以 400 拒绝它,`chat_template is not supported for Mistral tokenizers.`
- **错误格式因状态码和端点而异。** 401 是 `{"id": "Unauthorized", "message": "Unable to authenticate you"}`;chat/embeddings/rerank 上的其他错误是 `{"error": {"message", "type"}, "message": ..., "status_code": N}`。`/v1/responses` 使用 `{"error": {"code", "message", "param", "type"}}`(例如 `invalid_request_error`、`not_found_error`、`authentication_error`)。`/v1/messages` 使用 `{"error": {"message", "type"}, "request_id": "", "type": "error", "source": "digitalocean"}`。未观察到 200 带错误响应体的情况,因此没有声明 error-class 规则。
- **Responses tools 需要 `strict`。** function tool 省略 `strict` 会得到 400(`function.strict Input should be a valid boolean`);`"strict": false` 可用,id 遵循 9 字符规则(`w8MeE2B4s`)。
- **Messages thinking 块没有签名。** 它们带空的 `signature`(流式)或没有(非流式);该 lane 设置 `unsigned_blocks: preserve`,让它们作为元数据保留,而不是作为已签名的 thinking 回放。
- **403 按模型而非按账号。** "this model is not available for your subscription tier" 表示该模型在这个密钥上受限;其他模型仍可正常使用。它不被当作配额信号。
- **非流式响应中的 tool calls**:`finish_reason: "tool_calls"`,`message.tool_calls[].function.arguments` 是 JSON 字符串。`tool_choice: "required"` 和 `"none"` 都被遵循。
- **`max_tokens` 和 `max_completion_tokens`** 都被接受(在 `deepseek-v4.1-flash` 上验证)。
- **Embeddings**:`dimensions` 被接受但被忽略,返回的向量保持模型原生长度。纯字符串 `input` 和列表一样被接受。
- **Rerank**:`top_n` 被接受但未生效(所有文档都会被打分)。
- **速率限制头**出现在每个响应上:`x-ratelimit-limit/remaining/reset-requests`、`x-ratelimit-*-tokens-per-minute`、`x-ratelimit-*-tokens-per-day`,在 embeddings 调用上还有 `x-ratelimit-*-embedding-tokens-per-*`(都列在 `access-control-expose-headers` 中)。配额契约无法读取响应头,因此这些只作参考(见配额)。

## 模型目录说明

`/v1/models` 列表没有能力 type。chat、Responses 和 Messages lane 通过 `llm/<format>/transforms.py` 排除了 2026-12-20 观察到的非 chat id(embeddings、rerank、`openai-gpt-image-2`、`stable-diffusion-3.5-large`、`qwen3-tts-voicedesign`、`wan2-2-t2v-a14b`);DigitalOcean 之后新增的非 chat 模型在列表更新前会被放行。embeddings 和 rerank lane 只保留实机验证过的 id。目录为许多(但不是全部)条目提供了 `context_length` 和 `max_output_tokens`。

用于验证的密钥是在一个无法调用 `anthropic-*`、`openai-gpt-4o-mini`、`openai-gpt-5.4-nano` 或 `openai-gpt-image-2` 模型的层级上签发的;列表中的其他模型没有逐个测试。

## 配额

不支持轮询。DigitalOcean 公共 API 拒绝 model access key(`/v2/account` 和计费路径返回 `403`),而 Serverless Inference 没有用量或余额端点;花费显示在控制面板中,并在那里按密钥设置上限。llm lane 改为声明 in-band 探测:HTTP 429 会使凭据降级 60 秒。任何其他状态都不是配额信号,尤其是按模型的 403 层级拒绝不是。

## 未接入的部分

- 图像生成和 async-invoke 端点对该密钥不可用/未验证。
- 没有 decisions lane:该厂商没有与 decisions 格式匹配的 decision 风格 API。

## 开发

- `llm-rosetta ext check .` 校验本文件夹(清单、目录树、打包)。
- 只导入标准库和 `llm_rosetta.contracts`。
