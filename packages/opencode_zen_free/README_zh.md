# <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/opencode.svg" alt="opencode_zen_free logo" height="40"> opencode_zen_free

[English](README_en.md) | 中文

OpenCode Zen:一个免密钥的免费层 shim,提供 OpenAI Chat Completions lane。

| 提供 | 默认 base URL | 凭据 |
|:---|:---|:---|
| `opencode_zen_free--chat_completions` | `https://opencode.ai/zen/v1` | 无(免密钥) |

成熟度:beta(测试加一次实机验证)。实机验证日期:2026-10-16。标签:`tier:free`。从 `llm-rosetta-shim-contrib/providers/opencode_zen_free` 迁入;shim 名称未变。

## 速率限制

- OpenCode Zen:该 lane 限定为 OpenCode 客户端的请求形态;见 shim 的 `llm/transforms.py`。

## shim 修复的问题

- 模型列表:OpenCode 的目录把付费模型和免费模型列在一起;它的 `model_list_transform` 只保留免费部分。请求形态:该 lane 会拒绝没有声明名为 `read` 的 tool 的请求;shim 注入一个占位声明,并从响应中移除对它的任何调用。

该 lane 的客户端门控于 2026-10-16 实测(`llm/transforms.py`,#884)。

## 注意事项

本项目汇集自公开来源,不构成背书。这里的任何内容都不保证零数据留存,条款、模型列表和速率限制均由上游决定,可能随时变更或关闭,恕不另行通知。每个端点都是第三方服务,免费层可能记录提示词:切勿通过它们发送机密或个人数据。完整免责声明见 [`docs/free-tier.md`](../../docs/free-tier.md)。
