# <img src="https://cdn.jsdelivr.net/gh/Oaklight/llm-rosetta-ext-contrib@main/packages/llm7/assets/llm7.png" alt="llm7 logo" height="40"> llm7

[English](README_en.md) | 中文

LLM7.io:一个免密钥的免费层 shim,提供 OpenAI Chat Completions lane。

| 提供 | 默认 base URL | 凭据 |
|:---|:---|:---|
| `llm7--chat_completions` | `https://api.llm7.io/v1` | 无(免密钥) |

成熟度:beta(测试加一次实机验证)。实机验证日期:2026-11-13。标签:`tier:free`。从 `llm-rosetta-shim-contrib/providers/llm7` 迁入;shim 名称未变。

## 速率限制

- LLM7:匿名访问可使用 `turbo` 模型。从 `token.llm7.io` 获取免费 token 后,速率上限提高到 1 RPS / 60 RPM / 每小时 250 次请求 / 每 24 小时 100,000 个 token,可使用的模型不变。

## shim 修复的问题

- 推理字段:LLM7 把推理文本放在 `message.reasoning` / `delta.reasoning`,而 Chat Completions 转换器读取的是 `reasoning_content`。shim 提供一个重命名转换,没有推理内容时不做任何操作。模型列表:LLM7 的目录带类型和分层,因此它的 transform 只保留 `turbo` 层中 `model_type: chat` 的模型。

## 注意事项

本项目汇集自公开来源,不构成背书。这里的任何内容都不保证零数据留存,条款、模型列表和速率限制均由上游决定,可能随时变更或关闭,恕不另行通知。每个端点都是第三方服务,免费层可能记录提示词:切勿通过它们发送机密或个人数据。完整免责声明见 [`docs/free-tier.md`](../../docs/free-tier.md)。
