# ChatGPT Web (instant) — `chatgpt_web`

[English](README_en.md) | 中文

`chatgpt_web--open_responses` 通过 ChatGPT 的**网页版聊天后端**
（`chatgpt.com/backend-api`）接入，而不是 OpenAI API，也不是 Codex 套餐后端。
它只为一件事存在：网页/手机端的 **Instant** 模式。

OpenAI 帮助中心（2027-01-02 查阅）说明：ChatGPT 与 Codex 共享同一份额度，
*Instant 的文本对话不计入该额度*；即使 ChatGPT 自动切换到更高推理，也按高推理计费：

- <https://help.openai.com/en/articles/20001625>（ChatGPT 与 Codex 共享用量）
- <https://help.openai.com/en/articles/20001354>（在 ChatGPT 中选择模型）

同仓库的 `chatgpt` 扩展用 Sign in with ChatGPT 访问 `api.openai.com/v1`，
`codex` 扩展访问 `chatgpt.com/backend-api/codex`；Codex 活动计入额度。
两者都到不了 Instant 所在的网页对话接口。

**成熟度：experimental。已于 2027-01-02 在已登录的 ChatGPT 账号上实机验证**：
`/backend-api/models` 返回 25 个模型 slug；对 `gpt-6-instant` 的流式补全请求
返回 HTTP 200 并流式输出 `Hi!`。下文协议细节来自公开的开源网页客户端（与
chatgpt.com 浏览器端发出的请求同形）。用量额度未被消耗这一点没有通过程序验证，
请在测试对话前后对比 `Settings > Usage`。

## 风险与限制

- `chatgpt.com/backend-api` 是未公开、未文档化的接口，OpenAI 可随时更改或限制；
  浏览器版本变化可能使 `transport/pow.py` 中的 proof-of-work / Turnstile 载荷失效。
- 网页接口带有浏览器校验（Cloudflare、sentinel、proof-of-work、Turnstile）。
  本通道使用 Python 标准库 TLS，**不模拟** Chrome TLS 指纹，因此可能被返回 HTML
  质询页而拒绝；此时会如实报告为非 JSON 上游应答，不做绕过。
- 从网关驱动网页后端并非官方支持的集成。请在 OpenAI 条款范围内使用，建议使用小号。
- **仅文本。** 声明了 `tools` 的请求会以 HTTP 400 拒绝；网页对话载荷不携带客户端工具定义。
  不处理附件与图片上传，图片/文件部分会变成占位文本。
- **默认无状态。** 完整历史必须放在 `input` 中；除非设置
  `transport_options.save_history: true`，通道发送
  `history_and_training_disabled: true`，避免网关流量写入账号聊天记录。
- Instant 与思考模式：显式选择 `*-instant` 模型时始终留在 Instant（客户端的推理强度
  不会将其升级）。其他模型若 `reasoning.effort` 为 `none`/`minimal`，对
  `transport/wire.py` 表中的 GPT-4/5 系列会映射到对应的 `*-instant` 模型；
  表外的模型 slug 按配置原样透传。

## 安装

```bash
pip install "git+https://github.com/Oaklight/llm-rosetta-ext-contrib@main#subdirectory=packages/chatgpt_web"
```

## 凭据

通道使用已登录的 **chatgpt.com 浏览器会话**。`auth.py` 在
`GET https://chatgpt.com/api/auth/session` 将其换成短期网页访问令牌，并在 JWT 的
`exp` 过期后用保存的 cookie 重新换取。

以下任一种方式提供：

- provider 的 `api_key`（或环境变量 `CHATGPT_WEB_SESSION`）：chatgpt.com 的 Cookie 头
  （如 `__Secure-next-auth.session-token=...`）、浏览器导出的 cookie JSON，或
  `__Secure-next-auth.session-token` / `__Secure-authjs.session-token` 的值本身；
- 直接提供网页访问令牌（JWT）——用到过期为止，无法刷新；
- 通过管理面板的 **Install a record** 输入框安装记录（含 `session_cookie` 的 JSON 对象，见下文）。

较新的版本会把较大的会话 cookie 拆成分片（`__Secure-next-auth.session-token.0`、
`.1` 等，可在开发者工具 Cookie 表中看到）。请粘贴完整的 Cookie 头或所有分片；
交换逻辑会按编号顺序拼接回基础 cookie。单个分片不是有效凭据。

请通过 **Providers → 该 provider → Credential → Install a record**（或
`PUT /admin/api/config/providers/<name>/credential`）以 JSON 对象安装：
provider 编辑器里的设置字段（`auth_fields`）最多 200 字符，放不下会话 cookie：

```json
{"session_cookie": "__Secure-next-auth.session-token.0=...; __Secure-next-auth.session-token.1=..."}
```

输入框会预填上述模板，并显示复制 cookie 的步骤（F12 → Network（网络）→
任一 chatgpt.com 请求 → 复制 Cookie 头）。把其中的 `...` 替换为复制到的内容；
未修改的模板会被直接拒绝，不会发起网络请求。

值也可以是完整 Cookie 头、拼接后的 `__Secure-next-auth.session-token=...`、裸 cookie 值，
或用 `access_token` 键提供访问令牌。把同样的值填进 provider 的 `api_key`（或环境变量
`CHATGPT_WEB_SESSION`）也可以。

cookie 以 `0600` 权限保存在该 provider 的状态目录；不会写入日志，也不会作为静态头发给上游。

## 模型列表

`GET /backend-api/models?iim=false&is_gizmo=false` 返回
`{"models": [{slug, title, enabled, is_hidden, ...}]}`。shim 的
`llm/transforms.py` 保留网页选择器中可见的条目，并以 `slug` 作为模型 id。
在网关中把所需的 instant 模型（例如 `gpt-5-6-instant`）加为模型即可；若列表里没有，
直接把模型条目命名为该 slug。

## 请求面

- 默认（`transport_options.sentinel: true`）先调用
  `POST /backend-api/sentinel/chat-requirements`，返回的 chat token、
  proof-of-work 答案与 Turnstile token 随对话请求发送。
- `POST /backend-api/conversation` 把 Open Responses 的 `instructions` 与 `input`
  转换为网页 `messages`（`author.role` 为 `user`/`assistant`/`system`）。
  `reasoning.effort` 映射为网页 `effort`（`standard`/`extended`）或 instant 模型。
- 网页 SSE 补丁流（`{"p": "/message/content/parts/0", "o": "append", "v": ...}`、
  消息信封、`[DONE]`）被转换为 Open Responses 事件（`response.created`、消息 item/part、
  `output_text.delta`、`response.completed`；错误帧转为 `error` + `response.failed`）。
- 必须流式（`stream_required: true`）；非流式客户端由网关的流到响应重组处理。
- `transport_options`：
  - `save_history`（布尔，默认 `false`）——允许 ChatGPT 保存对话；
  - `sentinel`（布尔，默认 `true`）——设为 `false` 时跳过 sentinel 调用。

## 验证

2027-01-02 在已登录的 ChatGPT 账号上完成实机验证（本地网关，模型 `gpt-6-instant`）：

1. 在管理面板的 **Install a record** 中安装 chatgpt.com Cookie 头（分片 `.0`/`.1`
   会话 cookie）；`/api/auth/session` 返回账号邮箱与网页访问令牌。
2. `GET /backend-api/models` 返回 25 个网页模型 slug，包括 `gpt-6-instant`、
   `gpt-6-2-instant`、`gpt-6-thinking` 与 `gpt-6`。
3. 对 `gpt-6-instant` 的 `POST /v1/chat/completions`（`stream: true`，不带工具）
   返回 HTTP 200，并在 2.3 秒内流式输出 `Hi!`。
4. 额度未被消耗这一点**没有**通过程序验证：请手动对比 Instant 文本对话前后的
   `Settings > Usage`。

## 致谢与相关工作

请求/流格式及 sentinel 的 PoW/Turnstile 实现参考公开的开源 ChatGPT 网页客户端
（如 `yetone/magpie` 的共享额度读取，以及 `chat2api` 类网页适配器的对话载荷）。
同仓库 `chatgpt` 扩展的 README 记录了 2026-12-20 的实测：其 Sign in with ChatGPT
令牌会被 `chatgpt.com/backend-api/*` 以 401 拒绝。
