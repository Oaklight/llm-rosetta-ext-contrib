# <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@latest/icons/workersai.svg" alt="cloudflare_workers_ai logo" height="40"> cloudflare_workers_ai

[English](README_en.md) | 中文

Cloudflare Workers AI：基于 OpenAI 兼容端点的无服务器 GPU 推理，另有一条走原生 `/ai/run` 路由的 Clef decision 模型 lane。

| 提供 |
|---|
| `cloudflare_workers_ai--chat_completions` —— 聊天、tool call、流式 |
| `cloudflare_workers_ai--embeddings` —— 文本 embedding |
| `cloudflare_workers_ai--open_responses` —— Responses API，仅限 GPT-OSS 模型 |
| `cloudflare_workers_ai--clef` —— Clef decision 模型（System One 线路格式） |

成熟度：beta。实机验证：已于 2026-12-20 完成（见下文）。Clef decisions lane 为 experimental：请求路径已实机验证，响应路径存在已知的核心限制（见下文）。

## 设置

需要两项凭据：

- 一个具有 `Workers AI - Read` 和 `Workers AI - Edit` 权限的 API 令牌（shim 读取 `CLOUDFLARE_API_TOKEN`，或读取 provider 的 `api_key`）；
- 账户 id，以 `account_id` 表单字段声明。

### 获取 API 令牌和账户 id

以下步骤来自 Workers AI REST API 指南（2026-12-20 查阅）：

1. 在 Cloudflare 控制台打开 **Workers AI** 页面：<https://dash.cloudflare.com/?to=/:account/ai/workers-ai>。
2. 选择 **Use REST API**。
3. 在令牌步骤下，选择 **Create a Workers AI API Token**，检查预填的权限，选择 **Create API Token**，再选择 **Copy API Token**。请保存该值；该令牌会继续列在 **My Profile > API Tokens** 中，可在那里管理。
4. 在 **Get Account ID** 下，复制 **Account ID**。

若要手动创建令牌而不使用模板（My Profile > API Tokens > Create Token > Create Custom Token），请在该账户上授予 `Workers AI - Read` 和 `Workers AI - Edit`。请按用途为其命名，例如 `llm-rosetta-ext`，这样吊销时无需猜测。

请把这些值放入网关环境中，不要写入本扩展内的任何文件：

```
CLOUDFLARE_API_TOKEN=<the token>
CLOUDFLARE_ACCOUNT_ID=<the account id>
```

网关只读取 `CLOUDFLARE_API_TOKEN`。网关不读取 `CLOUDFLARE_ACCOUNT_ID`；请用它来构造 provider 的 `base_url`（见下文）。

在配置网关之前，若要检查这一对值，请在设置好两个变量的情况下运行下面的命令（它打印的是模型列表的状态码，不会打印令牌）：

```bash
curl -s -o /dev/null -w '%{http_code}\n' \
  -H "Authorization: Bearer $CLOUDFLARE_API_TOKEN" \
  "https://api.cloudflare.com/client/v4/accounts/$CLOUDFLARE_ACCOUNT_ID/ai/models/search?per_page=1"
```

`200` 表示令牌与账户 id 匹配。任何其他状态码都表示需要再检查这一对值或令牌权限；响应体带有 Cloudflare 的错误码（见 Workers AI errors 页面）。

账户 id 是 URL 的一部分，而网关不会展开 `base_url` 中的占位符。OpenAI 兼容的 lane 自带 `https://api.cloudflare.com/client/v4/accounts/ACCOUNT_ID/ai/v1`；decisions lane 自带 `https://api.cloudflare.com/client/v4/accounts/ACCOUNT_ID/ai`（没有 `/ai/v1`）。请在各自的 provider 中把 `base_url` 设置为你的真实账户 id。若要进行模型发现，还需把 provider 的 `models_path` 设置为 `https://api.cloudflare.com/client/v4/accounts/<id>/ai/models/search`（chat、embeddings 和 Responses 这几条 lane 都会过滤该目录；见下文）。

## 实机验证（2026-12-20）

使用 Workers Free 计划账户的令牌，从本机对 `https://api.cloudflare.com/client/v4/accounts/<account>/ai/v1` 进行探测：

| 调用 | 模型 | 结果 |
|---|---|---|
| `POST /chat/completions`（非流式） | `@cf/meta/llama-3.3-70b-instruct-fp8-fast` | 200，`usage` 含 `neurons` |
| `POST /chat/completions`（流式） | 同上 | 200；SSE 流；两个 `finish_reason: stop` chunk；每个 chunk 都带 `usage` 对象（每个 chunk 的增量，多数为零） |
| tool call，`tool_choice: auto` | 同上 | 200，`finish_reason: tool_calls`，`tool_calls[].function.arguments` |
| tool 结果往返（assistant `content: null`） | 同上 | **400** `code 5006`；使用 `content: ""` 则可行 —— lane 会替你修复这一点 |
| `tool_choice: "required"` | 同上 | 200 |
| 并行 tool call | 同上 | 模型把调用以 JSON 数组形式放在 `content` 中作答，而不是放在 `tool_calls` 中 —— 这是模型行为，不是 API 的问题 |
| 推理模型 | `@cf/zai-org/glm-4.7-flash` | 200；`message.reasoning` 和 `message.reasoning_content` 都带有推理轨迹，`stop_reason` 为数字 id |
| 推理模型，仅限付费 | `@cf/deepseek-ai/deepseek-v4.1-flash-1017` | **403** `code 5035`（需要 Workers Paid） |
| `POST /embeddings` | `@cf/baai/bge-m3` | 200，`data[].embedding` 为浮点列表（bge-m3 为 1024 维）；响应中没有 `usage` 对象 |
| `POST /embeddings` | `@cf/google/embeddinggemma-2` | 400 `code 5006`（仅支持多模态输入的 schema；已从该 lane 中排除） |
| `POST /responses` | `@cf/openai/gpt-oss-20b` | 200；`output` 项的类型为 `reasoning` 和 `message`；`usage` 含 `input_tokens`/`output_tokens` 和 `neurons` |
| `POST /responses` | `@cf/meta/llama-3.3-70b-instruct-fp8-fast` | 400（Responses 仅限 GPT-OSS） |
| `POST /rerank` | —— | **无路由**（`code 7000`）；rerank 只存在于原生 `/ai/run` 端点，且请求体不同（`query`/`contexts`），不是 OpenAI 形态的路由 |
| `POST /images/generations`、`POST /audio/speech` | —— | **无路由**（`code 7000`）；图像/音频模型只在原生 `/ai/run` 端点上 |
| `GET /ai/v1/models` | —— | 405（`code 7001` "GET not supported"）；模型发现只能用 `/ai/models/search` |
| `GET /ai/models/search` | —— | 200；共 350 个，未加过滤时返回 54 个；`result_info.total_count` 为 350。条目带有 `task.name`、`properties[]`（含 `context_window`、`price`、`function_calling`、`reasoning`、`vision`、`require_workers_paid`） |

观察到的错误：`5006`（400，输入错误）、`5007`（400，没有该模型）、`8007`（400，例如 `temperature` 超出范围 —— 必须在 `[0, 2]` 内）、`7000`/`7001`/`7003`（400/405/404，路由）、`5035`（403，模型需要 Workers Paid）、`10000`（401，令牌错误）、`3036`（429，每日免费额度 —— 见配额）。`max_tokens` 和 `max_completion_tokens` 都被接受。

### 特性与坑

- **Assistant `content: null` 会被拒绝**（HTTP 400）。OpenAI 的形态对仅带 `tool_calls` 的 assistant 轮次使用 `content: null`；Workers AI 要求字符串。该 lane 的 `post_ir_transforms` 会在发出的请求体上把 assistant 的 null `content` 改写为 `""`。
- **流式会发出两个 `finish_reason: stop` chunk**，第一个带零值 usage 对象，后一个带累计值；每个 chunk 都有 per-chunk `usage`（多数为零）。不要把它们相加。
- **`neurons` 随 `usage` 一起返回**，chat 和 Responses 响应均如此 —— 它是 API 返回的唯一计量信号。
- **免费与付费模型**：搜索目录用 `properties[].require_workers_paid == "true"` 标记需付费的模型（text-gen 示例：`@cf/thinkingmachines/inkling-2-small`、`@cf/deepseek-ai/deepseek-v4.1-flash-1214`、`@cf/deepseek-ai/deepseek-v4.1-flash-1017`、`@cf/zai-org/glm-5.3`）。这些模型在 Free 计划上返回 403/`5035`。模型列表 transform 有意保留它们 —— 选择器无法表达计划门槛，而付费账户需要这份列表；免费计划的调用方会看到 403。
- **`/ai/v1/models` 不存在**；模型发现必须使用带 `page`/`per_page` 的搜索端点（`per_page=100` 返回了 `total_count` 350 中的 54 个，且看不出如何继续翻页 —— 请把该目录视为尽力而为）。
- **此令牌无法使用 GraphQL analytics**：`aiInferenceAdaptiveGroups` 返回 "not authorized for that account" —— 读取 analytics 需要 `Account Analytics: Read` 令牌权限，本扩展既不要求也不会创建该权限。
- **`/responses` 仅限 GPT-OSS**；其他模型会以 HTTP 400 失败。

## Lanes

| Lane | 格式 | 说明 |
|---|---|---|
| `cloudflare_workers_ai--chat_completions` | chat_completions | 流式 + 非流式，tool call；修复 assistant 的 null `content` |
| `cloudflare_workers_ai--embeddings` | openai (embeddings) | 仅限 Text Embeddings 任务；多模态 embedding 模型会被上游拒绝 |
| `cloudflare_workers_ai--open_responses` | open_responses | 仅限 GPT-OSS 模型 |
| `cloudflare_workers_ai--clef` | systemone (decisions) | experimental；仅限 `@cf/cloudflare/clef`；见下文 *Decisions lane* |

Rerank：只能通过原生 `/ai/run` 路由、以 Cloudflare 特有的请求体形态访问，不能通过 OpenAI 形态的 `/rerank`；未声明任何 lane。

## Decisions lane（`cloudflare_workers_ai--clef`）

Workers AI 通过 `POST https://api.cloudflare.com/client/v4/accounts/<account>/ai/run/@cf/cloudflare/clef` 原生提供 Cloudflare 的 **Clef** decision 模型。线路格式是 TypeSafe System One 格式 —— 与核心的 `systemone` decision 格式互相转换时使用的是同一种 —— 因此该 lane 声明 `format: systemone`，无需方言 shim。与其他 lane 不同，base URL **没有** `/ai/v1` 后缀，账户 id 占位符的处理方式相同。该路由是原生路径，不是 OpenAI 兼容路径：`/ai/v1/chat/completions` 会拒绝 decision 请求体（它首先校验 `messages` 数组）。

问题类型（均于 2026-12-20 实机验证）：

| 类型 | 标准 | 实机结果 |
|---|---|---|
| `noul` | 无需 | HTTP 200；answer 带有 `noul` 概率（例如紧急时为 `0.99`，低严重度状态下为 `0.74`–`0.81`） |
| `choice` | 选项→描述 映射 | HTTP 200；answer 带有 `choice`、各选项的 `probabilities`、`confidence` |
| `score` | 有序的等级描述列表 | HTTP 200；answer 带有加权 `score`、`legend`、以等级索引为键的 `probabilities`、`confidence` |

实机证据（2026-12-20，Workers Free 计划，极小输入）：

| 调用 | 结果 |
|---|---|
| `POST .../ai/run/@cf/cloudflare/clef`（noul + choice + score 放在同一请求体） | **200**，`usage: {input_tokens: 346, output_tokens: 0}` |
| `POST .../ai/run/@cf/cloudflare/clef-2`（短选择器 `clef-2`） | **200** |
| `POST .../ai/run/@cf/cloudflare/clef-omni`（短选择器 `clef-omni`） | **200** |
| `POST .../ai/run/@cf/cloudflare/clef-flash`（短选择器 `clef-flash`） | **200** |
| 同一请求体发往 `/ai/v1/chat/completions` | **400**（需要 `messages`；该路由在路由分发之前先校验 OpenAI 形态） |
| 请求体中带 `model: "@cf/cloudflare/clef"` | **400** `code 5006` —— 该路由要求使用短选择器（此路由上为 `^\s*(clef|clef-flash)\s*$`；各变体路由各自固定） |
| 未知的问题 `type`、缺少 `criteria`，或任何 schema 违规 | **400** `code 5006`，附带通用的 "required properties at '/' are 'model,state,questions'" 消息 —— 该消息不会指出具体出错的字段 |
| 仅限付费的模型 / 账户被封禁 / 每日免费额度用尽 | 此账户无法对 Clef 触达（Clef 的任何目录条目都没有 `require_workers_paid`；10k neurons 免费池未耗尽）。预期：`403` `5035`、`403` `3023`、`429` `3036`，与其他 lane 相同 —— 对该路由未验证 |

Decision 模型说明：

- **Chat 选择器**：Clef 模型在目录中归类为 `Text Generation`，因此 chat lane 的模型列表现在会排除 `@cf/cloudflare/clef*` 系列；无法在 chat lane 中提供它们（该路由校验的是 decision 请求体，而不是 chat 消息）。
- **模型列表**：该 lane 仅提供 `@cf/cloudflare/clef`。其他 Clef 变体存在于目录中（`@cf/cloudflare/clef-2`、`clef-omni`、`clef-flash`，任务均为 `Text Generation`），但每条路由只服务一个短选择器，而网关的 typed（decisions）管线会把 `default_path` 中的 `{model}` 渲染为空字符串 —— 因此目前无法做到按请求的模型格式化路径。变通办法是每个变体一条静态 lane；这里只提供 `clef`。若核心支持 typed lane 在 `default_path` 中替换 `{model}`，则一条 lane 即可服务整个系列。
- **上游模型名**：目录 id `@cf/cloudflare/clef` 会被该路由拒绝；请求体的 `model` 必须是 `clef`。该 lane 的模型列表 transform 会输出 `upstream_map = {"@cf/cloudflare/clef": "clef"}`，因此批量添加路径会自动完成这项配置。手动设置时必须把上游模型设为 `clef`。
- **响应 envelope（核心的后续事项，端到端未验证）**：该路由以 Cloudflare 的 envelope 作答 —— `{"result": {model, answers, usage}, "success": true, "errors": [], "messages": []}` —— 但核心的 `systemone` 转换器期望的是裸的 `{model, answers, usage}` 形态，而 typed（decisions）管线不应用任何 shim 的响应 transform。转换完整 envelope 会抛出 `KeyError: 'model'`，随后网关会带着 `x-rosetta-conversion: passthrough` 把原始上游响应体透传。后果：**请求**路径已完整转换（System One 规范形式）；**响应**则以原始 Cloudflare envelope 到达，而不是 System One IR。修复需要改动核心 —— 例如让 typed lane 可声明 `response_body_transforms`，或让 systemone 转换器解开 `{"result": ..., "success": true}` envelope —— 这里有意不做绕过。在此之前，该 lane 的客户端必须读取 `result.answers`，并容忍 `x-rosetta-conversion: passthrough` 响应头。已作为核心后续事项跟踪。
- **图像**：Clef 接受图像（每个请求最多 4 张，见模型页面的文档）。systemone 转换器把 IR 图像内容部分映射到线路的 `images` 数组，因此图像输入会经过请求路径；此处未做实机测试（探测只用了纯文本）。
- **`usage`** 带有 `input_tokens` 和 `output_tokens: 0`（decisions 只对输入计量）。decision 响应中未观察到 `neurons` 字段，尽管它们消耗同一份每日免费额度；该 lane 声明了同样的 in-band 配额探测。
- 这四个 Clef 模型在目录中**都没有** `require_workers_paid` 标记，因此免费计划可以调用它们；免费池用尽后，它们按付费用量计费（每百万输入 token `$0.24` / `$0.038`）。

## 配额

Workers AI 给每个账户每天 10,000 neurons，在 00:00 UTC 重置（定价文档，2026-12-20 查阅）。**没有可用密钥查询剩余余额的端点**；剩余 neurons 只能在控制台和 GraphQL analytics 数据集中看到，而 Workers AI 令牌在没有额外 analytics 权限时无法读取后者（2026-12-20 验证："not authorized for that account"）。每个响应的 `usage.neurons` 是唯一的程序化信号。

因此该 lane 声明了一个 **in-band** 配额探测：从不轮询，只用于对推理被拒绝的情况分类。HTTP 429 且 code 为 `3036`（"daily free allocation"）时，会降级该凭据，冷却至下一个 00:00 UTC；其他任何 429 的冷却为 60 秒。5035（模型需要 Workers Paid）属于 `request` 错误类，不是凭据或配额信号。

`error_class_rules`：`3023`（账户被封禁，403）→ credential；`5035`（模型需要付费计划，403）→ request。`3036` 有意**不**作为凭据规则 —— 它由配额探测负责。Clef decisions lane 声明了同样的 in-band 探测和同样的规则；decisions 消耗同一个每日 neuron 池。

## 本扩展不做的事

- 没有 rerank、图像或音频 lane：这些端点只有原生形态；添加它们需要核心的格式或 transport，而不是 shim（后续事项，此处未做）。原生 `/ai/run` 路由现在被 Clef decisions lane 使用；其他仅原生支持的模型（例如 rerank）仍未提供。
- 选择器中没有按模型的计划门槛（目录中存在 `require_workers_paid` 属性，但 transform 契约无法表达它）—— 需要改动核心才能呈现。
- Clef decisions lane 只提供 `@cf/cloudflare/clef`：每个 Clef 变体都是各自独立的静态原生路由，而 typed lane 无法把 `{model}` 模板化到 `default_path`，因此要提供 clef-2 / clef-flash / clef-omni，要么再加三条静态 lane，要么改动核心（typed lane 的 `{model}` 替换）。
- 原生路由的响应 envelope 不会被核心 decision 管线解开（见 decisions 一节）；端到端的 System One IR 客户端需要该核心修复。
- 账户 id 写在 URL 中的易用性问题：网关不展开 `base_url` 中的占位符，因此运维人员需把 id 粘贴到 provider 配置中（或用它设置 `base_url`）。若核心提供从已声明字段对 `base_url` 做模板化的功能，即可去掉该占位符；目前未实现，仅作文档说明。

## 测试

`python -m pytest packages/cloudflare_workers_ai -q` —— 离线测试，使用依照上述实机形态构造的合成 fixture：lane 注册、凭据字段、配额声明与 in-band 分类（含格式错误的响应体）、全部四条 lane 的模型列表 transform、null assistant content 的修复、错误分类，以及 decision lane 的 systemone 线路往返。流式、tool call 和网络路径是实机测试，不在 CI 中运行。
