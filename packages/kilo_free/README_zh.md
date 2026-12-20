# <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@latest/icons/kilocode.svg" alt="kilo_free logo" height="40"> kilo_free

[English](README_en.md) | 中文

Kilo (Free):一个免密钥的免费层 shim,提供 OpenAI Chat Completions lane。

| 提供 | 默认 base URL | 凭据 |
|:---|:---|:---|
| `kilo_free--chat_completions` | `https://api.kilo.ai/api/gateway` | 无(免密钥) |

成熟度:beta(测试加一次实机验证)。实机验证日期:2026-11-13。标签:`tier:free`。从 `llm-rosetta-shim-contrib/providers/kilo_free` 迁入;shim 名称未变。

## 速率限制

- Kilo:免费池每个 IP 每小时 200 次请求。

## shim 修复的问题

- 模型列表:Kilo 的目录把付费模型和免费模型列在一起;它的 `model_list_transform` 只保留免费部分。免费 lane 不带推理字段重命名:其推理字段尚未探测,未经验证的重命名比没有更糟。

Kilo 两边都提供:付费网关是内置的 `kilo--chat_completions`(始终发送 `KILO_API_KEY`,提供完整目录),免密钥池则是这里的 `kilo_free--chat_completions`。把两份契约分开,付费 leaf 才能要求提供凭据。

## 注意事项

本项目汇集自公开来源,不构成背书。这里的任何内容都不保证零数据留存,条款、模型列表和速率限制均由上游决定,可能随时变更或关闭,恕不另行通知。每个端点都是第三方服务,免费层可能记录提示词:切勿通过它们发送机密或个人数据。完整免责声明见 [`docs/free-tier.md`](../../docs/free-tier.md)。
