# <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/openai.svg" alt="chatgpt: ChatGPT plan lane logo" height="40"> chatgpt: ChatGPT plan lane

[English](README_en.md) | 中文

`chatgpt--open_responses` 提供的是 ChatGPT 套餐额度(Go/Plus/Pro),而不是 Platform API 计费。它使用与 `openai--open_responses` 相同的 Open Responses 线路格式;凭据、模型列表和可接受的请求面则有所不同。

完整的用户文档:
<https://llm-rosetta.readthedocs.io/en/latest/guide/providers/openai_chatgpt/>

成熟度:`beta`(测试加一次实机记录)。从 `llm-rosetta-shim-contrib/providers/openai_chatgpt` 迁移至此。

## 安装

```bash
pip install "git+https://github.com/Oaklight/llm-rosetta-ext-contrib@main#subdirectory=packages/chatgpt"
```

## 实机验证:2026-11-21

代码树中没有带日期的实机记录;该日期取自对 2026-10-11..2026-11-21 期间 125 个生产请求的读取(#1660 使用证据)。`auth.py` 是一个 OAuth exchange(`auth.kind == "oauth"`);`quota.py` 带有 `chatgpt_twin` twin probe(仅供参考,使用 Codex 凭据)以及叶子所指名的带内 `openai_codex` 分类器。

配额 probe 的实机检查(2026-12-20,只读 GET,生产网关上的一个已登录账号;令牌值从不记录日志):该套餐的 OAuth 访问令牌(audience 为 `https://api.openai.com/v1`,scopes 为 `chatgpt.tokens.use.direct email offline_access openid profile resource.invoke`,有效期约 15 分钟)可以通过 `GET https://api.openai.com/v1/models` 认证(200),但没有任何用量端点接受它:

| 请求 | 结果 |
| --- | --- |
| `chatgpt.com/backend-api/wham/usage`(带与不带 Codex header) | 401 `no_matching_rule` / `rejected_by_access_enforcement` |
| `chatgpt.com/backend-api/codex/usage`、`/me`、`/accounts/check/v4-2023-04-27` | 401,同一代码 |
| `api.openai.com/v1/usage`、`/v1/me`、`/v1/organization/usage/completions` | 401 `no_matching_rule` |
| `api.openai.com/v1/dashboard/billing/usage` | 401 `invalid_api_key`(该端点需要 API key) |
| `api.openai.com/v1/wham/usage`、`/v1/codex/usage` | 404 |

该访问令牌不携带 `chatgpt_account_id`(`https://api.openai.com/auth` claim 只包含 `encrypted_auth_metadata` 和 `per_user_salt`;ID 令牌只包含 `per_user_salt`),因此对该令牌,`OpenAICodexProbe.headers()` 不返回 `chatgpt-account-id` header。

### Codex twin:如何读取额度(2026-12-20)

SIWC 令牌无法读取套餐配额。能读取的是 Codex 应用对同一个 ChatGPT 账号的自有登录,这也是 magpie 所用的方法。因此本扩展附带了第二个 probe `chatgpt_twin`,它会:

1. 从 `$CODEX_HOME/auth.json` 读取 Codex 登录;若该处是同级 `codex` 扩展自己的(会自动刷新的)凭据记录 `$CODEX_HOME/credential.json`,也读取它——把 `CODEX_HOME` 指向该 provider 的状态目录即可;默认 `~/.codex/auth.json`。本扩展只读:不在这里刷新或写入;
2. 通过询问 `GET chatgpt.com/backend-api/wham/usage/chatpass/apps`(带 Codex 令牌和 `chatgpt-account-id`)中是否列出了该登录的 client id,来确认这一对令牌属于同一个 ChatGPT 账号,且必须恰好出现一次,否则不做任何读取;
3. 此后才读取 `GET chatgpt.com/backend-api/wham/usage`,并像 `OpenAICodexProbe` 那样解析各个窗口。

该 probe 的角色是 `codex`,因此读数仅**供参考**:会显示,但绝不用于降级某个模型凭据。它会以失败关闭(fail closed)的方式运行:没有 Codex 登录、登录已过期、没有匹配的应用列表条目或匹配多于一个,都会如实说明,而不会显示另一个账号的数字。它尚未经过实机验证:为本次变更可用的主机上都没有 Codex 登录,因此该请求序列仅由 mock 测试覆盖。要在某台主机上启用实机读数,请用 Codex 应用登录一次(`codex login`),或在网关里登录同级 `codex` 扩展并把 `CODEX_HOME` 指向它的 provider 状态目录,让本 probe 读取那个扩展持续刷新的记录;下一次配额轮询会获取到它。该 lane 在 `quota.probe` 中保留 `chatgpt_twin`;带内分类器(`429` / `subscription_sharing_usage_limit_exceeded`)保持不变。未尝试:从推理请求的响应 header 中读取速率限制(这会消耗套餐用量)。

## 凭据

- 没有 `api_key_env`:凭据由该文件旁的 `auth.py` 生成。
- 在管理面板的 **Providers → Auth → Start browser sign-in** 中登录
  (网关返回一个授权 URL;运维人员把回调 URL 粘贴回来),
  或使用 `llm-rosetta-gateway credential <provider> --out record.json`
  生成一条记录并安装它。
- 在已连接状态下再次启动浏览器登录即是重新登录:新的
  challenge 会取代待处理的那个,完成的回调会替换
  该记录。
- 访问令牌的有效期为 3600 s。`connection.token_refresh_interval` 为 2880 s,
  因此定时刷新器会提前十二分钟续期;其余情况由被动的 401 刷新
  覆盖。刷新是异步的(`asyncio`;阻塞的 HTTP 在
  工作线程上运行,命令使用异步子进程)。

## 模型列表

该路由返回 `{models: [{slug, visibility, …}]}`,shim 保留
标记为 `visibility: "list"` 的条目。这是已登录账号
的权限范围,而不是 Platform API 的目录:模型数量会比
`openai--open_responses` 少,且不同套餐或应用授权的集合各不相同。套餐变更后请
重新获取该列表。

## 请求面

`store: false` 是强制的;`previous_response_id` 以及 `llm/transforms.py` 中列出的字段会被剥离。`input` 中任何位置的 `system`/`developer` 条目都会被该路由拒绝(`400 System messages are not allowed`),因此
shim 还会运行 IR hoist 转换:开头的条目变为 `instructions`,
靠后的条目变为用户轮次。必须使用流式:非流式的 Responses 客户端
会被以 `400` 拒绝,并指明 `stream=true`。只声明了 `web_search` 这一个托管工具。套餐额度仅为带内:probe 对拒绝进行分类,
从不轮询。
