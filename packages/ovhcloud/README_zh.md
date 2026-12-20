# <img src="https://cdn.jsdelivr.net/npm/simple-icons@latest/icons/ovh.svg" alt="ovhcloud logo" height="40"> ovhcloud

[English](README_en.md) | 中文

OVHcloud:一个免密钥的免费层 shim,提供 OpenAI Chat Completions lane。

| 提供 | 默认 base URL | 凭据 |
|:---|:---|:---|
| `ovhcloud--chat_completions` | `https://oai.endpoints.kepler.ai.cloud.ovh.net/v1` | 无(免密钥) |

成熟度:beta(测试加一次实机验证)。实机验证日期:2026-11-13。标签:`tier:free`。从 `llm-rosetta-shim-contrib/providers/ovhcloud` 迁入;shim 名称未变。

## 速率限制

- OVHcloud:匿名访问时每个 IP 每个模型每分钟 2 次请求。使用 Public Cloud 项目密钥可提高到每个项目每个模型 400 RPM,并按 token 计费。

## shim 修复的问题

- 推理字段:OVHcloud 把推理文本放在 `message.reasoning` / `delta.reasoning`,而 Chat Completions 转换器读取的是 `reasoning_content`。shim 提供一个重命名转换,没有推理内容时不做任何操作。模型列表:OVHcloud 的列表不带类型字段,整体提供。

## 注意事项

本项目汇集自公开来源,不构成背书。这里的任何内容都不保证零数据留存,条款、模型列表和速率限制均由上游决定,可能随时变更或关闭,恕不另行通知。每个端点都是第三方服务,免费层可能记录提示词:切勿通过它们发送机密或个人数据。完整免责声明见 [`docs/free-tier.md`](../../docs/free-tier.md)。
