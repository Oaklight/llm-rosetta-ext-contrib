# digitalocean

DigitalOcean Serverless Inference: one OpenAI-compatible Chat Completions lane over DigitalOcean-hosted and third-party foundation models.

| Provides | Default base URL | Credential |
|:---|:---|:---|
| `digitalocean--chat_completions` | `https://inference.do-ai.run/v1` | `MODEL_ACCESS_KEY` |

Maturity: experimental. Live verification: not done (no credential was available; the unauthenticated `GET /v1/models` answers `401 {"id": "Unauthorized", ...}` on 2026-12-19, which confirms only that the host and path exist).

## Facts read from the official docs (2026-12-19)

- Base URL `https://inference.do-ai.run`; `GET /v1/models` lists models, `POST /v1/chat/completions` serves chat with SSE streaming and tool calls. The same host also serves `/v1/responses`, `/v1/messages`, `/v1/embeddings`, images, audio and video; this extension declares only the Chat Completions lane.
- Auth is `Authorization: Bearer <key>`. Create a model access key in the Control Panel (the API cannot create one) and supply it as `MODEL_ACCESS_KEY`. A personal access token also works only if it has full access; the docs advise against it for applications.
- Model ids are plain strings from `/v1/models` (for example `llama3.3-70b-instruct`); read the live list rather than a fixed roster.
- Reasoning is requested with `reasoning_effort` and returned on `reasoning_content`, which the Chat Completions converter already reads, so no rename is needed.
- Errors are `{"id": "<status slug>", "message": "...", "request_id": "..."}` with 401, 429 and 500 documented; responses carry `ratelimit-limit`, `ratelimit-remaining` and `ratelimit-reset` headers.

## Quota

Unsupported. The serverless inference API has no usage or balance endpoint for a model access key; spend is shown in the Control Panel and capped per key there. Rate-limit headers on each response are the only in-band signal.

## Develop

- `llm-rosetta ext check .` validates this folder (manifest, tree, packaging).
- Import only the standard library and `llm_rosetta.contracts`.
