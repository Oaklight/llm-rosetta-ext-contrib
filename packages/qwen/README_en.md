# <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/qwen-color.svg" alt="qwen logo" height="40"> qwen

English | [中文](README_zh.md)

Qwen through DashScope compatible mode, mainland endpoint by default. The chat shim is `qwen--chat_completions`. A model maker's own API with a static key.

| Provides |
|---|
| `qwen--chat_completions` |

Maturity: stable. `since` in the old release metadata: 2026-11-21 (Notes say what it dates).

Moved here from `llm-rosetta-shim-contrib/providers/qwen`.

## Notes

`since` is the placement decision (#1660 "Placement"). Shared China endpoint; international uses workspace-dedicated domains: `https://{WorkspaceId}.{region}.maas.aliyuncs.com/compatible-mode/v1`.
