# <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/codex.svg" alt="Codex (ChatGPT plan) — `codex--open_responses` logo" height="40"> Codex (ChatGPT plan) — `codex--open_responses`

[English](README_en.md) | 中文

通过 llm-rosetta 提供 ChatGPT plan 的 Codex 后端服务，使用与官方 Codex CLI 相同的路由、
凭据和请求头。这就是 OpenAI 所说的面向 Codex agent 的"Sign in with ChatGPT"：
与驱动 Codex app 的是同一个后端，通过你自己的 Codex 登录访问。

成熟度：experimental。本文件中的所有说法均未在真实账户上实机验证；
每条说法要么是取自 Codex CLI 自身客户端和公开文档的线路事实，要么标注为未验证。
在运行完下文"验证"一节的检查之前，请不要以"它不能用"为由提交 bug。

## 它是什么，不是什么

这**不是** SIWC（`openai_chatgpt`）lane。该 lane 以 ChatGPT _app_ 的身份登录
（`chatgpt.tokens.use.direct`），OpenAI 不允许它读取配额，只提供 `/v1` API。
本 lane 走的是 **Codex 路由**：它复用 Codex CLI 保存在磁盘上的凭据，
并访问 `https://chatgpt.com/backend-api/codex`，即 Codex app 使用的同一接口。
下面的一切都源于这一区别。

它也**不是**绕过 plan 的方法：请求消耗的窗口、credits 和速率限制与 Codex app 相同，
Codex app 会被拒绝的时候，它也恰好会被拒绝。

## 路由

| 选择 | 说明 |
| --- | --- |
| **A（本 lane）** | 使用 Codex CLI 的 token、`chatgpt-account-id` 请求头和 Codex 客户端身份请求头，直接通过 HTTPS 访问 `chatgpt.com/backend-api/codex`。**不**使用 zstd 请求压缩（近期的 Codex 构建会发送压缩请求）；后端接受纯 JSON。 |
| B（未使用） | 启动 `codex app-server` 并通过 JSON-RPC 与其通信。更忠实，但重得多；此处未实现。 |

请求细节：

- `POST {base}/responses` — Open Responses 线路格式，SSE 流式
  （`stream_required: true`），`store: false`，system 消息被提升。
- 请求头：`Authorization: Bearer <codex access token>`，`chatgpt-account-id`
  （从 token 的 `https://api.openai.com/auth` claim 中解码），以及固定的身份请求头
  `originator: codex_cli_rs`、`User-Agent:
  codex_cli_rs/0.179.0`、`version`、`OpenAI-Beta: responses=experimental`。
- 模型来自同一主机上的 `GET /models?client_version=0.179.0`；
  列表内容取决于你的 plan 和该客户端版本所能看到的模型。

## 凭据处理

- 来源：`$CODEX_HOME/auth.json`（默认 `~/.codex/auth.json`），即 Codex CLI 维护的文件。
- **只读。** 本扩展从不写入、也从不刷新该文件。
  刷新由 Codex CLI 负责，它持有轮换的 refresh token。
- 过期：access token 过期时会抛出 setup 错误，提示你运行任意 Codex 命令或
  `codex login`；它绝不会被静默刷新。
- 形如 `OPENAI_API_KEY` 的 Codex 登录会被拒绝，并指向 API lane，
  因为本 lane 是为 ChatGPT plan 而设。
- 除了作为 `Authorization` 请求头发往 `chatgpt.com` 之外，任何凭据都不会离开本机。

## 配额

`quota.probe: codex` 使用相同的 token 和 `chatgpt-account-id` 请求头读取
`GET https://chatgpt.com/backend-api/wham/usage`。窗口、重置时间、plan 和 credits
的解析方式与 `openai_chatgpt` 的 unpacker 相同。该读数**尚未**验证
（本次变更的作者在评估时没有可用的 Codex 凭据）；参见"验证"。

## 限制与说明

- `codex/backend` 是未文档化、未公开的接口。OpenAI 可能随时更改或限制它，
  包括按客户端版本限制。
- 此处的客户端版本常量（`0.179.0`）决定了请求画像的时间点；
  当它过旧时，模型列表可能缩减（后端会把较新的模型限制给较新的客户端）。
  当实机检查显示模型列表过时时，请更新它。
- 如果 `~/.codex/auth.json` 不存在，则该 lane 不可用：
  网关会报告"需要登录"，并且不会发送任何内容。
- 这不是受官方认可的集成。请像使用 ChatGPT plan 的其他方式一样使用它，并遵守 OpenAI 的条款。

## 验证

截至本次变更，尚未实机验证。在已有 Codex 登录的机器上验证：

1. `codex login`（或确认 `codex whoami` 可用）。
2. 在网关中配置本 lane，并发送一个流式请求。
3. 检查 `/v1/models`（或管理面板）是否列出了你的 plan 的模型。
4. 检查配额面板显示的窗口是否与 `codex` 自身一致。

完成后请在此处记录日期和结果。

## 致谢与相关工作

路线 A 与 magpie（yetone/magpie）、opencode、Hermes 和 openclaw 的做法一致；
magpie 和 Hermes 记录了对 `/wham/usage` 和 `/wham/usage/chatpass/apps` 的读取。
SIWC 的对应逻辑（通过匹配的 Codex 登录读取同一配额）位于同级 `openai_chatgpt` 扩展的 `quota.py` 中。
