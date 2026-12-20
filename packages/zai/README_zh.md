# <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/zai.svg" alt="zai logo" height="40"> zai

[English](README_en.md) | 中文

Z.ai:智谱 AI 的国际平台(api.z.ai);`zhipu` 是大陆平台。一个凭据适用于所有 lane;各模型类型的路径不同,因此 `base_url` 保留在各个叶子节点上。模型厂商自有 API,使用静态密钥。

| 提供 |
|---|
| `zai--chat_completions` |
| `zai--embedding` |
| `zai--messages` |
| `zai--rerank` |

成熟度:stable。旧发布元数据中的 `since`:2026-11-21(说明部分注明了它对应的日期)。

从 `llm-rosetta-shim-contrib/providers/zai` 迁移而来。

## 说明

`since` 是归置决策的日期(#1660 "Placement")。2026-11-13 实测:GET /models 列出目录,glm-4.6v-flash 的应答带有 `reasoning_content`,免费的 `glm-4.7-flash` lane 在服务过载时可能返回 429。Messages lane 使用 `x-api-key` 或 `Authorization: Bearer` 均返回 200,返回带 `signature` 的 `thinking` 块,并接受 `thinking` 和 `output_config.effort`。Embeddings 针对 embedding-3 实测(OpenAI 请求格式,float 列表)。Rerank 针对模型 `rerank` 实测(Cohere 请求格式,`results[].index/relevance_score`,没有 `document` 字段)。
