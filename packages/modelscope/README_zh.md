# <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/modelscope-color.svg" alt="modelscope logo" height="40"> modelscope

[English](README_en.md) | 中文

ModelScope API-Inference:阿里巴巴的模型社区,提供 OpenAI 兼容、Anthropic 兼容和 Responses 端点。注册用户可免费使用 API-Inference。

| 提供 |
|---|
| `modelscope--chat_completions` |
| `modelscope--messages` |
| `modelscope--open_responses` |

成熟度:beta。测试通过,三个 lane 已于 2026-12-20 实机调用(见实机验证)。只有 chat lane 做过端到端验证(非流式、流式、tools、tool 往返);另外两个做过带 tools 的非流式调用,`/v1/messages` 还做过流式调用。

从 `llm-rosetta-shim-contrib/providers/modelscope` 迁入。

## 设置

在 <https://modelscope.cn/my/myaccesstoken> 创建 token,并设置 `MODELSCOPE_API_KEY`。账号必须已完成邮箱验证:否则每次推理调用都会返回 `403 "For account security, please complete your profile via email verification"`(在本账号验证之前观察到)。较早的文档还把推理与已完成实名认证的阿里云账号绑定。

## 实机验证 (2026-12-20)

调用使用已验证账号的 `MODELSCOPE_API_KEY`,目标为 `https://api-inference.modelscope.cn`。所有调用都很小(`max_tokens` 最多 300)。

| 调用 | 模型 | 结果 |
|---|---|---|
| `GET /v1/models` | n/a | 200,43 条,无 type 字段,id 形如 `org/Model`(不带密钥也返回 200) |
| `POST /v1/chat/completions` | `Qwen/Qwen3.8-27B` | 200;`content` 加 `reasoning_content`;`usage.completion_tokens_details.reasoning_tokens` |
| 同上,`stream: true` + `stream_options.include_usage` | 同上 | 200;229 个 chunk,含 `reasoning_content` 和 `content` 增量、一个 `stop`、一个 usage chunk、`[DONE]` |
| tool call,`tool_choice: auto` | 同上 | 200,`tool_calls[0].function = get_weather {"city": "Paris"}`,`finish_reason: tool_calls` |
| tool 结果往返 | 同上 | 200,模型依据 tool 结果作答 |
| `POST /v1/messages`(Bearer 和 `x-api-key`,带 `anthropic-version`) | 同上 | 200;`text` 和 `thinking` 块;带 tools 时有 `tool_use` 块,`stop_reason: tool_use`;流事件 `message_start`、`ping`、`content_block_*`、`message_delta`、`message_stop` |
| `POST /v1/responses` | 同上 | 200;`reasoning` 和 `message` 输出项;带 tools 时有 `function_call` 项;`stream: true` 返回 200(未检查事件) |
| `POST /v1/embeddings` | 一个 chat 模型 | 400 `InvalidParameter`(请求被当作 chat 调用处理);目录中没有 embedding 模型 |
| `POST /v1/rerank` | n/a | 404 |
| `POST /v1/images/generations` | `Qwen/Qwen-Image` | 200 `{"task_status": "SUCCEED", "task_id": ...}`(异步任务 API);未获取结果,因此图像生成**未验证** |
| `GET /usage`、`/dashboard/billing/usage`、`/account/usage`、`/quota`、`/billing` | n/a | 全部 404:没有用量端点 |

### 哪些模型能响应

2026-12-20 对目录中全部 43 个 id 各做了一次 chat 探测,得到 13 个可用的 chat 模型:`deepseek-ai/DeepSeek-V4-Pro-0813`、`deepseek-ai/DeepSeek-V4.1-Flash-1017`、`MiniMax/MiniMax-M1-80k`、`opencompass/CompassJudger-1-32B-Instruct`、`Qwen/Qwen3.8-27B`、`Qwen/Qwen3.8-Flash-Next`、`Qwen/Qwen4-35B-A3B`、`Shanghai_AI_Laboratory/Intern-S2-Preview`、两个 `XGenerationLab/XiYanSQL-QwenCoder-32B-*` id 和三个 `XingChen-AGI/*` id。其余模型逐个失败,目录中没有任何信息可以预测哪些会失败:

- `400 "Model id : <id> , has no provider supported"`:数量最多的一组(例如 `Qwen/Qwen3.5-*`、`stepfun-ai/Step-*`、`ZhipuAI/GLM-5.2`、`moonshotai/Kimi-K3.1-Pro`、`MiniMax/MiniMax-M3`)。
- `401`(`授权令牌无效`、`user token expired`、`The model does not exist or you do not have access to it`):例如 `PaddlePaddle/ERNIE-4.5-*`、`Shanghai_AI_Laboratory/Intern-S1*`、`OpenGVLab/InternVL3_5-241B-A28B` 和 `MedAIBase/AntAngelMed` 这些 id。
- `403` 抢先体验(`early-access/EA-29B-A4B`),以及两个图像编辑模型的 `403 Invalid auth header`。
- `404 model_not_found`(`nex-agi/*`)。
- `429` 繁忙:`ZhipuAI/GLM-4.7-Flash`(`{"error": {"code": "1305", "message": "该模型当前访问量过大,请您稍后再试"}}`);`deepseek-ai/DeepSeek-V4.1-Flash-1214` 在扫描中返回 429,几分钟后返回 200,因此这里的 429 是暂时的,且按模型区分。

模型列表只是某个账号在某一天的快照;不要把它当作目录保证。

## 特性

- 每个 chat choice 同时带有 `message` 和 `delta`,另有 `reasoning_content` 以及空的 `function_calls` 和 `tool_calls` 键。推理模型可能把较小的 `max_tokens` 全部花在 `reasoning_content` 上,返回空的 `content`。
- 错误信封不统一:chat 使用 `{"error": {"message", "request_id"}}` 或 `{"error": {"code", "message"}}`;部分 401 和 403 响应体是网关自己的 `{"traceId", "msgCode", ...}` 或 `{"path", "errorType", ...}`;embeddings 路由使用 `{"errors": {"message"}}`。
- `/v1/messages` 接受以 Bearer 或 `x-api-key` 传递的密钥。
- 图像编辑模型出现在 `/v1/models` 中,但拒绝 chat;chat 选择器会丢弃包含 `image` 的 id(`llm/*/transforms.py`)。

## 配额

没有用量端点,也没有响应带有速率限制头(200、400、401、403 和 429 都检查过;看到的头名称是 CORS、`X-Dashscope-*`、`X-Request-Id` 和计时头)。每天 2000 次调用、每个模型 500 次的数字来自 2026-11-13 的测量,**没有**重新测量:不要把它们当作当前值引用。

配额探测(`quota.py`)在三个 lane 上都声明为 `in_band`:它从不轮询,并把 HTTP 429 归类为 60 秒冷却。注意:实机观察到的 429 是按模型而非按账号的,因此一个繁忙模型之后对凭据做冷却,比证据所能支持的更粗。网关是对凭据还是对模型应用冷却,此处未确认。

`error_class_rules`:响应体匹配 `email verification|account security` 的 403 归类为 `credential`;其他 4xx 原样透传。

## 未提供

- **Embeddings lane**:目录中没有 embedding 模型。
- **Rerank lane**:`/v1/rerank` 返回 404。
- **图像 lane**:异步任务 API 存在(`/v1/images/generations` 返回了任务 id),但结果获取流程未验证。
- **Decisions lane**:不适用;ModelScope 没有 decision 风格的 API。

## 测试

`python -m pytest packages/modelscope -q`:离线,使用合成 fixture。覆盖三个 lane 的注册、in-band 探测(429 分类、格式错误的响应体、解析报告不支持)、每个 lane 上的模型列表 transform(丢弃图像模型、跳过格式错误的条目)以及 403 规则。流式和 tool call 行为是实机检查的,不在 CI 中。
