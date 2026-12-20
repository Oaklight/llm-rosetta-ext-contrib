# <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@latest/icons/groq.svg" alt="groq logo" height="40"> groq

[English](README_en.md) | 中文

Groq:基于 OpenAI 兼容端点的 LPU 推理。

| 提供 |
|---|
| `groq--chat_completions` |

成熟度:beta。旧发布元数据中的 `since`:2026-11-13(说明部分注明了它对应的日期)。

从 `llm-rosetta-shim-contrib/providers/groq` 迁移而来。

## 说明

2026-11-13 实测:不带密钥时 `GET /openai/v1/models` 返回 401,说明该端点存在且按文档要求鉴权;chat 本身尚未探测(llm/transforms.py)。免费计划为 chat 模型提供 30 RPM、1,000 RPD、8,000 TPM 和 200,000 TPD;具体限额按组织而定,需从账户限额页面读取。
