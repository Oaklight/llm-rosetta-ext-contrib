# <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/zhipu-color.svg" alt="zhipu logo" height="40"> zhipu

[English](README_en.md) | 中文

智谱 AI 的大陆平台(open.bigmodel.cn);`zai` 是国际平台(api.z.ai)。chat shim 是 `zhipu--chat_completions`。模型厂商自有 API,使用静态密钥。

| 提供 |
|---|
| `zhipu--chat_completions` |
| `zhipu--embedding` |
| `zhipu--rerank` |

成熟度:stable。旧发布元数据中的 `since`:2026-11-21(说明部分注明了它对应的日期)。

从 `llm-rosetta-shim-contrib/providers/zhipu` 迁移而来。

## 说明

`since` 是归置决策的日期(#1660 "Placement")。Embeddings 针对 embedding-3 实测:字符串或列表输入对每个条目返回一个向量,`dimensions` 得到支持(2048 -> 512);无需参数默认值。Rerank 针对模型 `rerank` 实测:采用 Cohere 的请求和响应格式,两个可选参数(top_n、max_tokens_per_doc)均得到支持,设置 return_documents 时 `document` 为纯字符串。
