# <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/nvidia-color.svg" alt="nvidia logo" height="40"> nvidia

[English](README_en.md) | 中文

NVIDIA NIM:build.nvidia.com 上托管的开放权重模型,使用开发者计划密钥签名。所有端点共用一个凭据。

| 提供 |
|---|
| `nvidia--chat_completions` |

成熟度:beta。旧发布元数据中的 `since`:2026-11-13(说明部分注明了它对应的日期)。

从 `llm-rosetta-shim-contrib/providers/nvidia` 迁移而来。

## 说明

2026-11-13 实测:`GET /v1/models` 返回 200,以 OpenAI 格式列出 83 个条目,没有 type 字段,因此整个目录都会提供。托管端点用于原型开发和测试;生产使用需要 NVIDIA AI Enterprise 许可证(NIM FAQ)。
