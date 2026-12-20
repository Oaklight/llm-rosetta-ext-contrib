# <img src="https://cdn.jsdelivr.net/gh/Oaklight/llm-rosetta-ext-contrib@main/packages/opendesign/assets/opendesign.svg" alt="opendesign: Open Design Cloud logo" height="40"> opendesign: Open Design Cloud

[English](README_en.md) | 中文

Open Design Cloud 作为 [llm-rosetta](https://github.com/Oaklight/llm-rosetta) 的 provider。该厂商最初以 `llm-rosetta-shim-opendesign` 发布,随后位于 `llm-rosetta-shim-contrib`,现在作为扩展位于此处。

Open Design Cloud 在单一的 HTTPS 网关上提供其模型。该厂商暴露的三种聊天格式都与该网关通信;只有认证 header 和线路 body 不同。

## 安装

```bash
pip install "git+https://github.com/Oaklight/llm-rosetta-ext-contrib@opendesign/v0.3.2#subdirectory=packages/opendesign"
```

## 要求

- Python >= 3.10
- `llm-rosetta >= 0.14.0.dev40`(`plugin.yaml` 记录了 `requires: {surface: 1, ir: 1}`)

## 配置 provider

```jsonc
{
  "providers": {
    "opendesign": {
      "type": "opendesign--chat_completions"
    }
  },
  "models": {
    "deepseek-v4.1-flash": { "provider": "opendesign" }
  }
}
```

厂商 manifest 提供 base URL 和模型列表 URL,provider 条目可以覆盖它们。条目中刻意没有 `api_key`:
该 shim 自带凭据 exchange(`auth.py`),而网关会拒绝在它不使用的 exchange 旁出现静态 key。
因此该 provider 起初需要登录。

## 登录

Open Design 把一个账号拆分到两个平面:

- **模型平面**使用运行时 key(`sk-amr-…`)处理模型流量;
- **控制平面**使用控制 key(`vela_ctrl_…`)处理账号和 Coding Plan 的读取。

Web UI 从不显示控制 key。获得它的唯一方式是设备授权流程,本包在
`auth.py` 中实现了该流程:

1. 网关发起设备授权,并显示一个激活 URL 和
   一个简短的用户码。
2. 人工打开该 URL,登录并批准该设备。
3. 下一次轮询会一次返回两个 key。记录以模式
   `0600` 写入网关的 `<data_dir>/shim-auth/<provider>`(或者,当
   网关没有数据目录时,写入 `~/.config/llm-rosetta/opendesign/`)。
4. `credential()` 提供运行时 key。控制 key 存放在它旁边,
   供额度读取器使用。

在有浏览器的机器上,于本地运行登录,并把记录交给网关:

```bash
llm-rosetta-gateway credential opendesign --out /tmp/opendesign-record.json
# then: admin panel → Providers → opendesign → Credential, or
#       PUT /admin/api/config/providers/opendesign/credential
```

管理面板自带的登录按钮在服务端运行同一流程:它发起设备授权,
每次 "complete" 调用轮询一次,直到获得批准。

这些 key 不会过期,厂商也不签发刷新令牌,因此没有轮换。`revoke()` 会移除记录并返回 `False`:厂商
没有记录任何撤销端点,所以这些 key 在 Open Design
轮换它们之前一直有效。

## Shim

| Shim | 格式 | 端点 | 凭据 header |
|:---|:---|:---|:---|
| `opendesign--chat_completions` | `chat_completions` | `/v1/chat/completions` | `Authorization: Bearer sk-amr-…` |
| `opendesign--open_responses` | `open_responses` | `/v1/responses` | `Authorization: Bearer sk-amr-…` |
| `opendesign--messages` | `messages` | `/v1/messages` | `x-api-key: sk-amr-…` + `anthropic-version: 2023-06-01` |

Base URL:`https://amr-link.open-design.ai/v1`。
模型列表:`https://amr-link.open-design.ai/v1/models`。

运行时 API key(`sk-amr-…`)是每个模型请求的凭据。
Open Design 在全部三种 API 上提供每个模型,因此请选择客户端所使用的格式;shim 会按该端点预期的方式为请求签名。

## 配额

Coding Plan 的额度在**控制平面**上读取,使用同一次登录存放在运行时 key 旁边的控制 key(`vela_ctrl_…`)。
`quota.py` 实现了该 probe,并声明了
`credential_role = "control"`:网关向 `auth.py` 请求该凭据,
并把读数标记为**仅供参考**,即显示在面板上,可为该 lane 的份额加权,
但绝不作为降级、排除或恢复时间的依据,因为这些都与控制 key 无关。

读取需要三个请求:`workspaces/current`、该工作区的
`billing/preflight`,然后是用于获取档位的 `billing/summary`,因此该 probe 使用
契约的多步 `fetch`,而不是默认的单次 GET:

- 两个窗口,`durationSeconds` 分别为 18000(5 小时)和 604800(7 天);
- `used_percent` 限制在 100 以内:7 天窗口可能报告已用量超过
  其限额,而 `remainingCredits` 已经是 `"0"`;
- `resets_at` 为 ISO 8601 格式,会员档位作为套餐名称。

没有控制 key 时,网关会报告该 provider 的配额不受支持,
且不发出任何计费请求:不会回退到运行时 key,控制平面对它会返回 401。

每个叶子都声明同样的块(额度属于账号,而不属于某个 lane):

```yaml
quota:
  probe: opendesign
  url: https://amr-api.open-design.ai
```

**核心需要什么。** `credential_role` 和 `fetch` 自 0.14.0.dev35 起属于 `llm_rosetta.contracts.quota`,低于本扩展声明的 0.14.0 下限;该 probe 直接导入它们。`quota:` 块仍在每个叶子上声明,而不是在 manifest 中;它可以在以后的版本中上移到 manifest,账号级别的事实本就属于那里。

## 实机验证:2026-11-14

成熟度:`stable`(测试加一次带日期的实机验证)。

端点、header 划分、模型列表路径、设备流程以及三个控制平面读取,
已于 2026-11-14 针对一个真实的 Open Design 账号进行了验证:

- 使用运行时 key 的 `GET /v1/models` 返回 200(14 个模型);
- 运行时 key 访问控制平面返回 401,控制 key 访问
  模型平面返回 401(`invalid_api_key`):两者不可
  互换;
- `workspaces/current`、该工作区的 `billing/preflight` 和
  `billing/summary` 返回 200,并与 probe 归一化的结构一致,
  其中包括一个 7 天窗口,其 `usedCredits`(150218)超过了其
  `limitCredits`(150000),而 `remainingCredits` 已经是 `"0"`。

有一个实测的坑在两个模块中都做了处理:控制平面位于
一个 CDN 之后,该 CDN 会直接拒绝 urllib 的默认 user agent(Cloudflare 错误
1010),因此每个请求都发送 `User-Agent: open-design-cli/<cliVersion>`。

本仓库中不存储任何凭据;测试套件对 HTTP
层做了伪造,覆盖注册、随包 manifest、设备流程状态
机以及配额归一化。

## 开发

参见仓库的 README。本扩展的测试位于 `tests/`。
