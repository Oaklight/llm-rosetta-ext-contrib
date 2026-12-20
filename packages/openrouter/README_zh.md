# <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/openrouter-color.svg" alt="openrouter logo" height="40"> openrouter

[English](README_en.md) | 中文

OpenRouter 的各个 lane 共用一个凭据。`openrouter--messages` 在 `https://openrouter.ai/api` 上应答,而其他 lane 带有 `/api/v1`,因此 `base_url` 保留在各个叶子节点上。

| 提供 |
|---|
| `openrouter--chat_completions` |
| `openrouter--messages` |
| `openrouter--open_responses` |
| `openrouter--rerank` |

成熟度:stable。旧发布元数据中的 `since`:2026-11-19(说明部分注明了它对应的日期)。

从 `llm-rosetta-shim-contrib/providers/openrouter` 迁移而来。

## 说明

2026-11-19 实机实测(llm/open_responses)。2026-10-12 实机确认(#899):OpenRouter 以 HTTP 400 拒绝 `store: true`,返回不带 `resp_` 前缀的 `gen-...` id,并且不输出任何 OpenAI 生命周期/回显字段;按设计不声明任何 profile traits。Rerank 针对 rerank-v3.5(由 Cohere 经 OpenRouter 提供)实测:采用 Cohere 的请求和响应格式,接受 top_n 和 max_tokens_per_doc;return_documents 被忽略(文档总是会返回),因此该 shim 不声明任何参数默认值。
