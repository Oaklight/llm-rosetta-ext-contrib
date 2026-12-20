# <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/antigravity-color.svg" alt="antigravity: Google Antigravity over ACP logo" height="40"> antigravity: Google Antigravity over ACP

[English](README_en.md) | 中文

Antigravity 作为 [llm-rosetta](https://github.com/Oaklight/llm-rosetta) 的 provider,
通过厂商自带的 `agy` CLI 以 ACP 方式接入。

该 lane 不调用 Google 的 Code Assist API。它启动 `agy acp` 并与之使用 Agent Client Protocol 通信,
因此 Google 登录、访问令牌和项目都保留在 `agy` 中。这是使用该套餐时刻意选择的最直接的方式:
Google 会暂停在 Antigravity 自家客户端之外调用 Code Assist 的账号,而驱动厂商的 CLI 能让请求保持在 Google 预期的客户端之内。
该风险并未消除。

## 安装

```bash
pip install "git+https://github.com/Oaklight/llm-rosetta-ext-contrib@antigravity/v0.5.7#subdirectory=packages/antigravity"
```

## 要求

- Python >= 3.10
- `llm-rosetta >= 0.14.0.dev40`(首个允许 exchange 由厂商管理、为 ACP lane 提供持久 home,并读取
  `acp.argv` 与三态 `acp.harden` 的核心版本;参见 Oaklight/llm-rosetta#1681、
  #1683 和 #1684)
- 网关主机上需有 `agy`(profile 的测量结果来自 `agy` 1.5.13;
  实机 tool round trip 来自 1.5.14)

## 登录

在网关主机的终端中运行一次 `agy` 并完成 Google 登录,或使用管理面板的 **Sign in** 按钮。
两者驱动的是同一个 `agy acp --login`,且网关会传入 `--gemini-dir <acp_home>`,
因此登录结果会落在该 lane 的持久 profile 中。面板会显示 URL,并把粘贴的验证码写回。

`acp_home` 是该 lane 的持久 home:默认为 `<data_dir>/acp/<provider-name>`。在桌面主机上,`agy` 把令牌存入系统 keyring
(`service=gemini`,`username=antigravity`);面板从中读取账号地址和令牌过期时间,但绝不返回令牌本身。

在没有 keyring 的无头主机上,`agy` 会退回到 `--gemini-dir` 下的令牌文件。该文件保留在持久 home 中,
因此把 `server.data_dir` 挂载到卷上,即可在重启或镜像升级后复用登录。已发布的镜像把 `/config` 声明为卷,
并将数据存放在 `/config/data`,所以在 `/config` 上挂卷就足够了。在这种模式下,面板无法读取令牌存储;
它会在 CLI 报告成功后,在 `<acp_home>/.llm-rosetta-login.json` 中记录一个不含机密的标记,并把该 lane 显示为已连接。
网关从不持有 Google 令牌。在这样的主机上,`Connected` 的含义是“CLI 最近一次报告登录成功”,而不是令牌仍然有效。

**Sign out** 会移除无头标记,并在桌面主机上移除 `agy` 的 keyring 条目。它不会在上游撤销 Google 授权。
移除标记会让该 lane 回到设置状态,因此下一次渲染会再次提供登录。

### 切换或共享 profile

`acp.home` 用于选择另一个 home;绝对路径按原样使用,`~` 会被展开,相对路径则取自数据目录之下。
同一个设置同时驱动 agent 的 `--gemini-dir` 和面板的登录,因此两者不会不一致:

```jsonc
{
  "providers": {
    "antigravity": {
      "type": "antigravity--acp",
      "acp": { "home": "/srv/llm-rosetta/gemini-work" }
    }
  }
}
```

桌面 keyring 对整个安装只有一个条目,因此基于 keyring 的主机会在各 provider 条目之间共享同一个 Google 账号。
无头主机则每个 home 保留一份登录。

### 切换已安装的版本

agent 命令指定的是 **install**;`acp.home` 指定的是 **profile**。要运行另一个 `agy` 构建,
把 `acp.argv` 指向它,并保持 home 不变:

```jsonc
{
  "providers": {
    "antigravity": {
      "type": "antigravity--acp",
      "acp": {
        "home": "saved/antigravity-work",
        "argv": ["/opt/agy-1.7/bin/agy", "acp"]
      }
    }
  }
}
```

较早的顶层 `acp_argv` 仍作为别名保留。加固默认按可执行文件名决定:可执行文件为 `agy` 的命令会保留
`--gemini-dir`、无工具 agent、全部拒绝的 hook 和 session gate,
因此切换到另一个 `agy` 构建既不会重新启用主机工具,也不会丢失登录。重命名后的下载文件(`agy-1.7`)或包装脚本无法按名称识别;
设置 `acp.harden: true` 可对其强制应用该 profile(包装脚本必须把 `agy` 的参数原样透传),
或设置 `acp.harden: false` 让它按原样运行。未加固的 `agy` 命令必须指明 `--gemini-dir`,
这样 agent 和登录仍共用同一个 profile。

如果命令把整个调用藏在 shell 字符串里,例如 `["bash", "-lc", "… agy acp"]`,登录就没有可保留的字面 `acp` 参数,
因此面板会拒绝驱动它,而不是去猜测命令。请使用 `["<agy>", "acp"]`,或在该 profile 中运行 CLI 自带的登录。

在已发布的容器内,请把 install 放在挂载的数据目录下,例如 `/config/data/acp/antigravity/install/agy`,并让
`argv` 指向它。镜像在升级时会替换自己的文件系统;`/config` 才是卷,因此下一个镜像会启动同一个二进制文件并找到同一份登录。

管理面板的登录运行的是同一个 install,并且当命令已经指明 `--gemini-dir` 时,会写入该目录。
此时请不要设置 `acp.home`,或把它设为同一路径:两个不同的目录会被拒绝,而不是在 agent 和它的登录之间分裂。
`acp.argv` 需要能读取它的核心;本扩展的核心下限已包含该变更。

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

## 工具策略

`agy` 默认自行批准其工具,这会把网关主机交给网关的每个客户端。
因此该 transport 会在网关自有的 profile(`--gemini-dir <acp_home>`)中启动 `agy`,并在每一轮之前重新声明:

- 一个没有工具的自定义 agent;
- 一个只允许网关 loopback MCP 服务器的 `PreToolUse` hook;
- `toolPermission: strict` 以及 `permissions.allow: ["mcp(*)"]`;
- `--process-per-session`。

每一个内置工具的权限请求都会被拒绝,而 `agy` 启动内置工具的那一轮会以 HTTP 502 终止。

**客户端工具**,即由 API 请求声明的工具,则不同。它们会作为名为 `llm_rosetta_tools` 的 loopback HTTP MCP 端点,
在 `session/new` 中提供给 `agy`。`agy` 1.5.14 按其直接的 MCP 名称
(`mcp_llm_rosetta_tools_<tool>`)调用;1.5.13 使用的是 `call_mcp_tool` 元工具。
网关把调用交给 API 客户端,并在下一个 API 请求携带结果时回复挂起的 MCP 请求。

该桥接在核心中针对一个假的 ACP agent 做了测试,并已对 `agy` 1.5.14 做了实机验证:请求中的 `echo` 工具到达了 agent,
agent 的调用使该轮挂起,客户端的结果使其恢复,agent 随后用该结果作答。1.5.14 版本直接命名 MCP 工具
(`mcp_llm_rosetta_tools_echo`);1.5.13 则经由 `call_mcp_tool` 路由。
网关的 hook 仅对自己的服务器允许这两种形态,其余一概不允许,因此 `tools` 默认开启。不得接收客户端工具的模型,
可以显式声明其他 capabilities:

```jsonc
{
  "models": {
    "gemini-3.1-pro": {
      "provider": "antigravity",
      "capabilities": ["text", "vision", "reasoning"]
    }
  }
}
```

## 配额

`agy acp` 的各轮只携带 token 计数,因此 Quota 卡片由厂商 CLI 自身填充。该 shim 声明了 `quota.local`,
网关会使用该 lane 的 profile 运行同一个 CLI:

```
agy -p "/usage" --output-format json
```

`{acp_argv0}` 会展开为该 lane 声明的 `acp.argv[0]`,因此读取会跟随该 lane 所用的 install。
print 模式不接受 `--gemini-dir`;profile 改为通过 `ANTIGRAVITY_APP_DATA_DIR={acp_home}` 传入,
所以条目覆盖必须保留该变量(或不指定 `env` 而继承它)。如果 `argv[0]` 是包装脚本,
参数 `-p /usage --output-format json` 会交给该包装脚本,它必须把这些参数原样转发给
`agy`。

## 实机验证:2026-11-23

成熟度:`beta`(测试加一次实机验证)。strict profile 的各项措施是针对 `agy` 1.5.13 测量的;1.5.14 上一次实机 `agy acp` tool round trip 已有记录(tool call 发出、客户端结果返回、agent 回复)。它从未在生产网关上配置过。来自 `vendors.toml` 的发布说明:0.5.4 增加了管理面板登录按钮背后由厂商管理的认证 exchange;0.5.5 读取已配置命令中现有的 `--gemini-dir`,使登录跟随运维人员选定的 install,并与核心的三态 `acp.harden`(按名称 / 强制 / 关闭)保持一致;0.5.6 在无法读取 keyring 时向 agent 询问其登录状态,并把登录会话设置的 session-bus 变量传给 secret-tool,使卡片在服务管理器下也能显示 Google 账号。

## 限制

- `acp.harden: false` 会为自定义 `agy` 命令关闭网关自有的 profile;
  此时命令按原样运行,可能重新启用主机工具,风险由运维人员自行承担。
- ACP 的各轮不携带采样参数;这些设置会作为被丢弃的转换警告报告。
- Google 可能暂停在 Antigravity 自家客户端之外使用的账号。使用该 lane 风险自负,
  并且最好使用备用账号。
