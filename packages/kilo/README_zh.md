# <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@latest/icons/kilocode.svg" alt="kilo logo" height="40"> kilo

[English](README_en.md) | 中文

Kilo 的付费网关。无需密钥的免费池是另一个 shim,即 `kilo_free--chat_completions`,因此该 lane 始终需要鉴权:使用该 lane 但没有密钥的 provider 会被拒绝,而不会在未鉴权的情况下被静默发往上游。

| 提供 |
|---|
| `kilo--chat_completions` |

成熟度:beta。旧发布元数据中的 `since`:2026-11-21(说明部分注明了它对应的日期)。

从 `llm-rosetta-shim-contrib/providers/kilo` 迁移而来。

## 说明

代码树中没有带日期的实机验证记录;2026-10-11 至 2026-11-21 期间有生产请求(#1660 使用情况证据)。
