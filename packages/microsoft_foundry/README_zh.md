# <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/azureai-color.svg" alt="microsoft_foundry logo" height="40"> microsoft_foundry

[English](README_en.md) | 中文

通过 Chat Completions 访问 Microsoft Foundry(Azure OpenAI v1):一个 llm-rosetta 扩展。

- shim `microsoft_foundry--chat_completions`:没有默认 base URL(主机是你自己的资源),凭据 `AZURE_OPENAI_API_KEY` 通过 `api-key` 请求头发送,模型发现使用 `GET /models`。

## 配置

把提供方 base URL 设置为你资源的 v1 路由:

- `https://<resource>.openai.azure.com/openai/v1`
- `https://<resource>.services.ai.azure.com/openai/v1`(服务两种主机都接受)

v1 路由隐式带版本,因此不发送 `api-version`。`model` 字段是你在 Foundry 中选定的**部署名称**,而不是基础模型 id。部署在该资源中的非 OpenAI 模型(DeepSeek、Grok 等)调用方式相同。

## 本扩展不覆盖的内容

- **Microsoft Entra ID。** v1 路由也接受 `Authorization: Bearer <token>`(scope 为 `https://ai.azure.com/.default`)。这类 token 有效期短,需要 `azure-identity` 或 Azure CLI,因此只声明了密钥认证。仅当网关自身的密钥方案是 bearer 时,才能使用静态 token。
- **配额与用量。** Foundry 在推理平面不提供用量端点。配额通过 Azure 管理 API(ARM)读取,这需要 Azure 订阅凭据,不在范围内。该 shim 不声明配额探测。
- **部署列表。** `GET /openai/v1/models` 在已发布的 v1 OpenAPI 规范中。对于具体某个资源,它返回的是部署还是基础模型,尚未实机检查;依赖模型发现之前,请先在你的资源中验证。
- **Responses API。** 只提供 Chat Completions lane。拒绝 Chat Completions 的部署会返回 400。

## 错误

Microsoft 文档说明:被内容过滤器拒绝的提示词返回 HTTP 400,`error.code` 为 `content_filter`;被过滤的补全以 `finish_reason: content_filter` 结束(流式时在最后一个 chunk 上)。两者都原样透传;shim 不添加错误映射。

## 验证

- 2026-12-20 阅读的来源:Learn 文档 "Azure OpenAI v1 API"、"Endpoints for Foundry Models"、"Content filtering",以及 `OpenAI.v1` OpenAPI 规范(路径 `/chat/completions`、`/models`;安全方案为 `api-key` 请求头和 OAuth2)。
- 模拟测试检查 shim 注册、空的默认 base URL、`api-key` 请求头和发现路径。它们不覆盖线路上的行为:扩展不得导入网关。
- 实机验证:未做(没有可用的 Azure 资源或密钥)。成熟度保持 `experimental`。

## 开发

- `llm-rosetta ext check .` 校验本文件夹(清单、目录树、打包)。
- 文件夹即包:构建会在其中写入 `build/` 和 `*.egg-info`,因此请从干净的副本构建。
- 只导入标准库和 `llm_rosetta.contracts`。
