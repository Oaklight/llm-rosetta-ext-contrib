# <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/volcengine-color.svg" alt="volcengine logo" height="40"> volcengine

[English](README_en.md) | 中文

Volcengine ARK,国内(中国大陆)端点;国际站是 `ark.ap-southeast.bytepluses.com/api/v3`。模型厂商自有 API,使用静态密钥。

| 提供 |
|---|
| `volcengine--chat_completions` |
| `volcengine--embedding` |
| `volcengine--open_responses` |

成熟度:stable。旧发布元数据中的 `since`:2026-11-21(说明部分注明了它对应的日期)。

从 `llm-rosetta-shim-contrib/providers/volcengine` 迁移而来。

## 说明

`since` 是归置决策的日期(#1660 "Placement")。ARK 返回带 `resp_` 前缀的响应 id,因此该前缀在入站时被去除,在出站时重新加上;它是 OpenAI 之外唯一一个 `store_default: true` 正确的 provider(省略 `store` 时得到 `store: true`,`store: false` 则回显 false);它不输出任何 OpenAI 生命周期字段。以上均于 2026-10-12 实机验证(#899)。Embeddings 针对 doubao-embedding-text-240715 实测:列表输入对每个条目返回一个向量,`encoding_format=base64` 得到支持,`dimensions` 被接受但被忽略(向量仍为 2560 维),因此该 shim 不声明任何参数默认值。 服务器工具:`volcengine--open_responses` 声明了 `web_search`,于 2026-12-26 针对 `https://ark.cn-beijing.volces.com/api/v3/responses` 在账号已开通的模型 `deepseek-v4-1-flash-261214`、`deepseek-v4-pro-ga-260813`、`doubao-seed-2-1-pro-260915`、`doubao-seed-2-1-lite-260915` 和 `glm-5-2-260617` 上实测,均返回真实的 `web_search_call`(流式也会发出 `response.web_search_call.*` 事件);`code_interpreter` 与 `image_generation` 返回 400 `unknown tool type`,账号未开通的模型或能力返回 404 `ModelNotOpen` / `InvalidEndpointOrModel.NotFound`。
