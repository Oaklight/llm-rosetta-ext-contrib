# <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/antigravity-color.svg" alt="antigravity: Google Antigravity over ACP logo" height="40"> antigravity: 通过 ACP 接入 Google Antigravity

[English](README_en.md) | 中文

Antigravity 作为 [llm-rosetta](https://github.com/Oaklight/llm-rosetta) 的 provider,
通过厂商自带的 `agy` CLI(1.6.x)以 ACP 方式接入。

本扩展自带 `antigravity_acp` transport,不使用网关内置的 `acp` lane。它启动
`agy acp --process-per-session` 并与之使用 Agent Client Protocol 通信,因此 Google
登录、访问令牌和项目都保留在 `agy` 中。这是使用该套餐时刻意选择的最直接的方式:
Google 会暂停在 Antigravity 自家客户端之外调用 Code Assist 的账号,而驱动厂商的 CLI
能让请求保持在 Google 预期的客户端之内。该风险并未消除。

## 安装

```bash
pip install "git+https://github.com/Oaklight/llm-rosetta-ext-contrib@main#subdirectory=packages/antigravity"
```

## 要求

- Python >= 3.10
- `llm-rosetta >= 0.14.0.dev42`(核心的扩展 transport 与 contract 接口)
- 网关主机上需有 **`agy` 1.6.0 或更新版本**。官方安装脚本为
  `curl -fsSL https://antigravity.google/cli/install.sh | bash`;更旧的版本会在握手时被拒绝,
  并提示运行 `agy update`。

## 登录

在网关主机的终端中运行一次 `agy` 并完成 Google 登录,或使用管理面板的 **Sign in** 按钮。
两者驱动的是同一个 `agy acp --login`,并传入该 lane 的配置目录(`--gemini-dir <acp_home>`),
因此登录结果会落在该 lane 的持久配置中。面板会显示 URL,并把粘贴的验证码写回。

`acp_home` 是该 lane 的持久配置目录:默认为 `<data_dir>/lanes/<provider>`。
每个 lane 都做凭据隔离:transport、管理面板登录和 quota 命令启动 `agy` 时,把 `HOME`、
`XDG_CONFIG_HOME`、`XDG_STATE_HOME`、`XDG_DATA_HOME`、`XDG_CACHE_HOME`、`GEMINI_HOME`
指向该目录,并设置 `SSH_CONNECTION` 与 `AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1`,
使 `agy` 把 Google 登录写入该 lane 自己的令牌文件
(`<home>/antigravity-cli/antigravity-oauth-token[-unified]`),而不是宿主机共享的 keyring。
因此同一台机器上的两个 provider 条目持有两个独立账号,宿主机自身的 `agy` 登录既不会被读取,
也不会被修改。面板只从该文件读取账号地址和令牌过期时间,绝不返回令牌本身。

令牌文件保留在持久配置中,因此把 `server.data_dir` 挂载到卷上,即可在重启或镜像升级后复用登录。
当 CLI 报告成功但暂时读不到令牌文件时,面板会在 `<acp_home>/.llm-rosetta-login.json`
记录一个不含机密的标记。

**Sign out** 只删除该 lane 的令牌文件和标记,不碰宿主机 keyring 和其他 lane;不会在上游撤销
Google 授权。

### 切换或共享配置目录

在 provider 配置中把 `transport_options.home` 设为绝对路径;transport 的 `--gemini-dir`、
工作目录、管理面板登录和 quota 命令都会使用该目录。默认值展开网关的 `{lane_home}`:

```jsonc
{
  "providers": {
    "antigravity": {
      "type": "antigravity--acp",
      "transport_options": { "home": "/srv/llm-rosetta/agy-work" }
    }
  }
}
```

要切换账号,添加第二个 provider 条目并配置另一个 `home`,再在管理面板中登录即可。每个 lane
把令牌存在自己的目录里,两个账号不会冲突。`transport_options.harden: false` 会关闭网关自有
配置,同时关闭凭据隔离;仅在显式指定 `--gemini-dir` 并自行管理环境时使用。

要运行另一个 `agy` 构建,把 `transport_options.argv` 指向它;配置目录仍由 `home` 决定:

```jsonc
{
  "providers": {
    "antigravity": {
      "type": "antigravity--acp",
      "transport_options": {
        "home": "/srv/llm-rosetta/agy-work",
        "argv": ["/opt/agy-1.6/bin/agy", "acp"]
      }
    }
  }
}
```

`transport_options.harden`(默认 `true`)会追加
`--dangerously-skip-permissions=false`、`--process-per-session`、`--disable-telemetry`、
`--include-default-customizations=false` 和 `--gemini-dir <home>`,移除操作员写的 `--agent`,
并写入加固后的配置。`--disable-telemetry` 关闭 agy 的 Clearcut 事件上报,
`--include-default-customizations=false` 跳过加载 agy 自带的默认定制内容;认证、模型列表和
quota 仍会按需访问 Google。transport 还设置 `AGY_CLI_DISABLE_AUTO_UPDATE=true`,
避免固定版本的 CLI 自我覆盖或执行后台更新检查。

### 准入控制、分阶段计时与可选流量

每个 transport 实例在所有 provider 之间共享一个资源感知的准入控制器。
等待中的轮次受 provider 内 FIFO 队列和 transport 全局上限约束;同一会话前缀的
请求在 provider 内串行。饱和时返回 `503 local_capacity` 与 `Retry-After`。
弹性目标采样 cgroup v2 的 CPU/内存和 PSI,只调整后续准入,不会终止正在进行的轮次。
`transport_options` 中的可选配置:

| 选项 | 默认值 | 作用 |
|---|---|---|
| `elastic` | `true` | 让本地 CPU/内存压力决定共享并发轮次目标 |
| `processes` | `null` | provider 级硬并发上限;`null` 使用弹性目标 |
| `max_pending` | `8` | 该 provider 允许排队的轮次数(`0` 表示立即拒绝) |
| `global_max_pending` | `64` | 整个 transport 的排队轮次上限(`0` 表示不限制) |
| `global_processes` | `0` | transport 级硬并发上限(`0` 表示不额外限制) |
| `queue_timeout` | `null` | 固定排队超时秒数;`null` 使用宿主 deadline 和断连检测 |

每轮都在请求 profile(`antigravity_acp_timing`)中记录有界分阶段耗时
(`queue_ms`、`spawn_ms`、`session_new_ms`、`model_switch_ms`、`first_event_ms`、
`total_ms`),transport 还提供 `capacity_snapshot()` 给 `/admin/api/capacity`
和 `/health`。加固模式默认设置 `AGY_CLI_MODEL_API_MAX_RETRIES=0`,避免一次宿主请求
在占用会话 worker 和准入槽位时变成静默重试风暴;需要时可通过环境变量显式覆盖。


## 配置 provider

```jsonc
{
  "providers": {
    "antigravity": {
      "type": "antigravity--acp"
    }
  },
  "models": {
    "gemini-3.1-pro": { "provider": "antigravity" }
  }
}
```

模型 id 来自 ACP 会话:`model` 配置项的选项值和 `models.availableModels`。`agy` 决定向客户端
提供哪些模型,因此列表以会话公布的内容为准。会话中途切换模型使用 `session/set_config_option`
(或 `session/set_model`);请求的模型不在会话提供范围内时,保留会话报告的实际模型,而不是错误归属。

## 工具策略

`agy` 默认自动批准自带工具,这会把网关主机交给网关的每个客户端。agy 1.5.17 及之后对自定义
`--agent` 会话按约 4 倍套餐额度计费,因此本 lane 运行 agy 的**默认 agent**,并用多层机制限制自带工具:

- 只放行网关回环 MCP 服务器的 `PreToolUse` hook;
- 网关自有配置中的 `toolPermission: strict` 与 `permissions.allow: ["mcp(*)"]`;
- `session/new` 上的 `_meta.antigravity.disabledTools` 与 `eagerMcpServers`;
- 客户端的权限门(只允许已声明的桥接 MCP 工具)和自带工具帧守卫(一旦出现即停止该轮并返回 HTTP 502)。

所有自带工具的权限请求都会被拒绝,agy 一旦启动自带工具,该轮请求即被停止。

**客户端工具**——API 请求声明的工具——通过 `session/new` 中名为 `llm_rosetta_tools` 的回环 HTTP
MCP 端点提供给 `agy`。`agy` 会预先加载这些工具(`_meta: {"antigravity/alwaysLoad": true}`);
工具调用会挂起当前轮,在下一个携带工具结果的 API 请求到来时继续同一个 agy 会话。

## 额度

`agy acp` 的轮次只携带 token 数,所以 Quota 卡片由厂商 CLI 自己填充。shim 声明了 `quota.local`:

```
agy --gemini_dir <lane_home> usage --output-format json
```

`{lane_home}` 展开为该 lane 的配置目录。该命令与对话轮次使用相同的隔离
`HOME`/`SSH_CONNECTION`/令牌存储环境,因此只读取该 lane 自己的令牌文件。probe 解码同一个
`{"status": "SUCCESS", "command": {"name": "usage", "data": {"groups": [...]}}}` 信封。
如果 `transport_options.home` 指定了自定义目录,请在 provider 条目上用同一路径覆盖
`quota.local.argv`。

## 验证状态

成熟度:**beta**。有基于假 `agy` ACP agent 的测试(轮次流程、模型列表、工具挂起/恢复、
自带工具中止、旧版本拒绝、配置目录文件、权限匹配、准入/队列与计时)。

2027-01-02 在 Linux 上对 `agy` 1.6.2 的实机验证(gateway 0.14.5.dev1,扩展从 wheel 加载):

- `/v1/models` 返回该账号配置的 6 个模型(Gemini Hydrogen / Helium 系列);`agy models`
  公布 8 个。
- `GET /admin/api/config/providers/antigravity/quota` 返回 `status=ok`,包含
  `7 days` 和 `5 hours` 窗口;管理面板的 provider 卡片渲染出两条 quota bar。
- `gemini-4-hydrogen-low` 的非流式与流式请求均成功;流式返回内容、`finish_reason=stop`、
  usage 和 `[DONE]`。
- 工具调用请求通过桥接的 MCP 返回 `tool_calls`(`add(2,3)`),自带工具请求被拒绝。
- 凭据隔离以 `AGY_CLI_FORCE_FILE_TOKEN_STORAGE` 和 lane 本地令牌文件运行 agy,
  未读写宿主机 keyring。
- `/admin/api/capacity` 暴露 `antigravity_acp` 快照,包含 `admitted`/`released` 计数和
  分阶段耗时。
- 加固启动传入 `--disable-telemetry` 与 `--include-default-customizations=false`;
  worker 日志只出现必要的 Google 端点。

## 限制

- `transport_options.harden: false` 会关闭网关自有的加固配置;自定义 `agy` 命令将按原样运行,
  可能重新启用主机工具,风险由操作员承担。
- 超过 agy 128 KiB 上限的单条 prompt 尚未分片;很长的历史会整段发送。
- ACP 轮次不携带采样参数;这些设置会报告为转换丢失警告。
- Google 可能封禁被判定在 Antigravity 之外使用的账号。请自负责任,建议使用小号。
