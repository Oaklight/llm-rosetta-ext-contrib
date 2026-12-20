# <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/qwen-color.svg" alt="qwen logo" height="40"> qwen

[English](README_en.md) | 中文

通过 DashScope 兼容模式使用 Qwen,默认使用中国大陆端点。chat shim 是 `qwen--chat_completions`。模型厂商自有 API,使用静态密钥。

| 提供 |
|---|
| `qwen--chat_completions` |

成熟度:stable。旧发布元数据中的 `since`:2026-11-21(说明部分注明了它对应的日期)。

从 `llm-rosetta-shim-contrib/providers/qwen` 迁移而来。

## 说明

`since` 是归置决策的日期(#1660 "Placement")。共用的中国端点;国际站使用工作空间专属域名:`https://{WorkspaceId}.{region}.maas.aliyuncs.com/compatible-mode/v1`。
