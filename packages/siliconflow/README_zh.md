# <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/siliconcloud-color.svg" alt="siliconflow logo" height="40"> siliconflow

[English](README_en.md) | 中文

SiliconFlow:免费和付费模型共用一个凭据。带类型的目录位于另一个主机上,因此 `models_path` 在各个叶子节点上是绝对 URL。

| 提供 |
|---|
| `siliconflow--chat_completions` |
| `siliconflow--embedding` |
| `siliconflow--rerank` |

成熟度:beta。旧发布元数据中的 `since`:2026-11-13(说明部分注明了它对应的日期)。

从 `llm-rosetta-shim-contrib/providers/siliconflow` 迁移而来。

## 说明

2026-11-13 实测:chat、embeddings(BAAI/bge-m3,OpenAI 格式的 float 列表)和 rerank(BAAI/bge-reranker-v2-m3,Cohere 请求格式,`results[].index/relevance_score`)均返回 200。普通的 /v1/models 不带 type 字段,因此选择器无法区分 chat 模型和图像模型;另一个主机上的 playground 端点为每个条目标注 `type`/`subType`,以及取值为 `normal` 或 `disable` 的 `status`(实测:201 个条目,91 个可用,其中 61 个为 `subType: chat`)。该 shim 持有该 URL,其 transform 只保留可用的 chat 部分。
