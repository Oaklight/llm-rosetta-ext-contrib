# <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/claude-color.svg" alt="claude logo" height="40"> claude

[English](README_en.md) | 中文

通过厂商自带的 CLI 使用 Anthropic Claude。一个 shim、一个 transport 和三个 CLI 命令:

| 提供 | 说明 |
|---|---|
| `claude--messages` | 官方 Claude Code CLI 作为模型客户端,经由 loopback 中继(`claude_cli` transport) |
| `init`, `config`, `login` | `llm-rosetta claude` 命令,用于编辑和查看网关配置并启动厂商登录 |

该 lane 把凭据保留在 CLI 自己的登录存储中。可通过管理面板的 **Sign in** 按钮、`llm-rosetta claude login`,或直接在网关主机上使用该 lane 的 `CLAUDE_CONFIG_DIR`(默认为 `<data>/lanes/claude/claude`)运行 `claude auth login --claudeai` 来登录。

## 命令

```bash
llm-rosetta claude init [--provider claude]    # add the claude--messages provider
llm-rosetta claude config [--json]            # show only the Claude part of the config
llm-rosetta claude login [--provider claude]  # start the vendor sign-in flow
```

`init` 不会改动已有的 provider 条目,因此重复运行时其 `transport_options` 和其他设置得以保留。`config --json` 只输出筛选后的 Claude provider、模型和引用;非 JSON 形式是简短摘要。`login` 通过网关的 `credential --json` 命令驱动 CLI 自带的登录,并输出不含令牌的账号摘要,绝不输出凭据记录。

套餐窗口的读取无需模型轮次:shim 的 `quota.local` 命令向 CLI 发送 `get_usage` 控制请求,`llm/quota.py` 解码其 `rate_limits` 应答。

## 模型列表

管理面板的 **Fetch models** 会向该 lane 请求账号的模型目录。
CLI 没有列出模型的命令,因此 transport 会以目录模式启动一个短暂的轮次:
CLI 照常对其请求签名,中继在本地应答该请求,并复用其 header 发起 `GET /v1/models`,通过 `after_id` 翻页。
不消耗任何模型 token,读取一结束 CLI 就会被停止。
该列表跟随已登录的账号。

## Lane 选项

`transport_options` 由 transport 读取并校验;provider 条目可以覆盖任何键。
shim 在每个选项的默认值旁记录了其说明:

| 选项 | 作用 |
|---|---|
| `argv` | CLI 命令(默认 `claude`)。provider 可以指向另一个 install。 |
| `args` | 额外的 CLI 参数;shim 会加载该 lane 自己的 `--setting-sources user`。 |
| `env`, `env_unset` | 环境变量的覆盖与移除。shim 会移除网关进程的 Anthropic 计费变量。 |
| `upstream` | 让该轮经由组织网关而不是 Anthropic 的 API 发送。 |
| `processes` | 可同时运行的轮次数(默认 1;每个约占 ~250 MB)。 |
| `max_pending` | 本 provider 上可等待进程槽位的轮次数(默认 8;`0` 表示立即拒绝)。 |
| `global_max_pending` | 本 transport 上所有 provider 的等待轮次硬上限(默认 64;`0` 表示关闭)。 |
| `global_processes` | 本 transport 上所有 provider 的进程硬上限,取最小正值(`0` 为默认,仅保留单 provider 上限)。 |
| `queue_timeout` | 轮次等待槽位的秒数(默认 10),并始终截断到请求剩余预算。饱和时返回带 `Retry-After` 的 503,而非上游错误。 |
| `fallbacks` | 当请求的模型拒绝时,API 可改用其作答的模型 id(Anthropic 的 server-side-fallback beta)。默认为空。 |
| `system_prompt` | `system_reminder`(默认)保留 CLI 的提示词,并把宿主的系统文本作为 `<system-reminder>` 放到第一个用户轮次之前;`default_system` 通过 `--append-system-prompt-file` 把它追加在 CLI 的提示词之后。没有任何模式会替换 CLI 的提示词,且 CLI 的 stdin 无法重放 system 角色。 |

## 不允许 CLI 添加的内容

transport 在固定的环境下运行 CLI:memory、CLAUDE.md、文件提及、原生压缩和标题均已关闭,
内置 skill 和策略 skill 也已关闭;CLI 自带的拒绝回退已关闭,因此拒绝会连同其停止详情一起送达客户端,
而不是由隐藏的模型代为作答。回退映射仅覆盖 cyber、bio 和 frontier_llm 标志,
不会应答 `reasoning_extraction`。被重放的 assistant 轮次在 CLI 中会丢失其 thinking
block;中继会把宿主已签名的 block 放回去,因此推理是作为 thinking block 重放的,绝不会变成文本。当 CLI 的完整 assistant 消息省略了 thinking block 时,
非流式的回答会从该轮的流事件中取得其内容。

**风险:** Anthropic 的条款可能不允许从其他客户端驱动其 CLI。
账号可能被暂停。使用该 lane 风险自负,
并且最好使用备用账号。

成熟度:`experimental`。从 `llm-rosetta-shim-contrib/providers/claude` 和 `llm-rosetta-plugins-contrib/plugins/claude-cli` 迁移至此。
