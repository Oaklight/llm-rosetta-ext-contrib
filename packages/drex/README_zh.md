# <img src="https://cdn.jsdelivr.net/gh/Oaklight/llm-rosetta-ext-contrib@main/packages/drex/assets/drex.svg" alt="Drex logo" height="40"> Drex

[English](README_en.md) | 中文

Drex 来自 [Nace.ai](https://www.nace.ai) —— 基于 [System One](https://docs.nace.ai) API(`systemone` 格式)的决策模型。

## Shim

| Shim | 模型类型 | 端点 |
|------|-----------|----------|
| `drex--systemone` | decisions | `https://console.nace.ai/v1/systemone` |

网关密钥是 `NACE_API_KEY`(前缀为 `nace_sk_`)。

## Logo

标识随包提供于 `assets/drex.svg`(主版本,用于浅色背景),并通过以下地址提供:
`https://cdn.jsdelivr.net/gh/Oaklight/llm-rosetta-ext-contrib@main/packages/drex/assets/drex.svg`。

## 配置

```yaml
providers:
  my-drex:
    type: drex--systemone
    api_key: ${NACE_API_KEY}
models:
  drex-v2:
    provider: my-drex
```
