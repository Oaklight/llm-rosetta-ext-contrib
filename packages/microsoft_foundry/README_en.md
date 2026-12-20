# <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/azureai-color.svg" alt="microsoft_foundry logo" height="40"> microsoft_foundry

English | [中文](README_zh.md)

Microsoft Foundry (Azure OpenAI v1) over Chat Completions: an llm-rosetta extension.

- shim `microsoft_foundry--chat_completions`: no default base URL (the host is your own resource), credential `AZURE_OPENAI_API_KEY` sent in the `api-key` header, model discovery from `GET /models`.

## Configure

Set the provider base URL to your resource's v1 route:

- `https://<resource>.openai.azure.com/openai/v1`
- `https://<resource>.services.ai.azure.com/openai/v1` (the service accepts both hosts)

The v1 route is versioned implicitly, so no `api-version` is sent. The `model` field is the **deployment name** you chose in Foundry, not the base model id. Non-OpenAI models deployed in the resource (DeepSeek, Grok and others) are called the same way.

## What this extension does not cover

- **Microsoft Entra ID.** The v1 route also takes `Authorization: Bearer <token>` (scope `https://ai.azure.com/.default`). Tokens are short-lived and need `azure-identity` or the Azure CLI, so only key auth is declared. A static token can be used only if the gateway's own key scheme is bearer.
- **Quota and usage.** Foundry exposes no usage endpoint on the inference plane. Quota is read through the Azure management API (ARM), which needs an Azure subscription credential and is out of scope. The shim declares no quota probe.
- **Deployment listing.** `GET /openai/v1/models` is in the published v1 OpenAPI spec. Whether it returns deployments or base models for a given resource was not checked live; verify it in your resource before relying on discovery.
- **Responses API.** Only the Chat Completions lane ships. A deployment that rejects Chat Completions answers 400.

## Errors

Documented by Microsoft: a prompt refused by the content filter answers HTTP 400 with `error.code` `content_filter`; a filtered completion ends with `finish_reason: content_filter` (in a stream, on the last chunk). Both pass through unchanged; the shim adds no error mapping.

## Verification

- Sources read 2026-12-20: Learn "Azure OpenAI v1 API", "Endpoints for Foundry Models", "Content filtering", and the `OpenAI.v1` OpenAPI spec (paths `/chat/completions`, `/models`; security schemes `api-key` header and OAuth2).
- Mocked tests check the shim registration, the empty default base URL, the `api-key` header and the discovery path. They do not exercise the wire: an extension may not import the gateway.
- Live verification: not done (no Azure resource or key available). Maturity stays `experimental`.

## Develop

- `llm-rosetta ext check .` validates this folder (manifest, tree, packaging).
- The folder is the package: a build writes `build/` and `*.egg-info` inside it, so build from a clean copy.
- Import only the standard library and `llm_rosetta.contracts`.
