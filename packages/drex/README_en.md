# <img src="https://cdn.jsdelivr.net/gh/Oaklight/llm-rosetta-ext-contrib@main/packages/drex/assets/drex.svg" alt="Drex logo" height="40"> Drex

English | [中文](README_zh.md)

Drex by [Nace.ai](https://www.nace.ai) — decision models on the [System One](https://docs.nace.ai) API (`systemone` format).

## Shim

| Shim | Model type | Endpoint |
|------|-----------|----------|
| `drex--systemone` | decisions | `https://console.nace.ai/v1/systemone` |

The gateway key is `NACE_API_KEY` (`nace_sk_` prefix).

## Logo

The mark ships in `assets/drex.svg` (primary, for light backgrounds) and is served as
`https://cdn.jsdelivr.net/gh/Oaklight/llm-rosetta-ext-contrib@main/packages/drex/assets/drex.svg`.

## Setup

```yaml
providers:
  my-drex:
    type: drex--systemone
    api_key: ${NACE_API_KEY}
models:
  drex-v2:
    provider: my-drex
```
