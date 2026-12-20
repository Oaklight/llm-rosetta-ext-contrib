# <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/zhipu-color.svg" alt="zhipu logo" height="40"> zhipu

English | [中文](README_zh.md)

Zhipu AI's mainland platform (open.bigmodel.cn); `zai` is the international one (api.z.ai). The chat shim is `zhipu--chat_completions`. A model maker's own API with a static key.

| Provides |
|---|
| `zhipu--chat_completions` |
| `zhipu--embedding` |
| `zhipu--rerank` |

Maturity: stable. `since` in the old release metadata: 2026-11-21 (Notes say what it dates).

Moved here from `llm-rosetta-shim-contrib/providers/zhipu`.

## Notes

`since` is the placement decision (#1660 "Placement"). Embeddings measured against embedding-3: a string or list input answers one vector per item and `dimensions` is honoured (2048 -> 512); no parameter default is needed. Rerank measured against model `rerank`: the Cohere request and response shape, both optional parameters (top_n, max_tokens_per_doc) honoured, `document` a plain string when return_documents is set.
