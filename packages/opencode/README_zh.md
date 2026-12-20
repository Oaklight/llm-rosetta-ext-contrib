# <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/opencode.svg" alt="opencode: OpenCode Go and Zen logo" height="40"> opencode: OpenCode Go and Zen

[English](README_en.md) | 中文

OpenCode 作为 [llm-rosetta](https://github.com/Oaklight/llm-rosetta) 的 provider,支持三种 chat 格式。

| 提供 | 格式 |
|---|---|
| `opencode--chat_completions` | `chat_completions` |
| `opencode--open_responses` | `open_responses` |
| `opencode--messages` | `messages` |

Go(按月订阅)和 Zen(账户余额)共用一个密钥;默认是 Go 订阅 lane。若要使用 Zen 余额 lane,请将 Base URL 设为 `https://opencode.ai/zen/v1`。Go 额度探测由 `quota.py` 完成。无需密钥的免费池作为独立的包提供(`opencode_zen_free`)。

成熟度:stable(测试、带日期的实机探测和约 99k 条生产请求)。从 `llm-rosetta-shim-contrib/providers/opencode` 迁移而来,后者又来自核心(Oaklight/llm-rosetta#1660 S7);目录树未变,因此每个 shim 都保留原名。

## 安装

```bash
pip install "git+https://github.com/Oaklight/llm-rosetta-ext-contrib@opencode/v0.5.1#subdirectory=packages/opencode"
```

## 实机验证:2026-10-13

2026-10-13 实机探测(`llm/messages`);2026-10-11 至 2026-11-21 期间约 99k 个生产请求(#1660 使用情况证据)。
