# modelscope

ModelScope: Alibaba's model hub, served through an OpenAI-compatible inference gateway. Free API-Inference for registered users.

| Provides |
|---|
| `modelscope--chat_completions` |

Maturity: beta. `since` in the old release metadata: 2026-11-13 (Notes say what it dates).

Moved here from `llm-rosetta-shim-contrib/providers/modelscope`.

## Notes

Measured 2026-11-13: `GET /v1/models` answers 200 with 38 entries in the OpenAI shape and no type field, so the whole catalogue is offered. Access needs a real-name verified Alibaba Cloud account bound to the ModelScope account, and the daily quota is dynamic (2,000 requests/day per user, at most 500 per model).

## Quota

API-Inference has no usage endpoint, and the quota contract gives a probe no response headers, so the lane declares an in-band probe (`llm/quota.py`). It is never polled. An HTTP 429 demotes the credential for 60 seconds; any other status is not a quota signal. The panel shows "no usage endpoint" for this lane.

## Verification

- Mocked tests (`tests/`): registration, in-band probe (429 only, resolution reports unsupported, `parse` refuses).
- Live, 2026-12-20, unauthenticated: `GET /v1/models` answered 200 with 43 entries (`object: ""`, `owned_by: system`, no type field, ids shaped `org/Model`, including image models such as `Qwen/Qwen-Image-Edit`). `POST /v1/chat/completions` with an invalid token answered 401 with `{"error": {"message": "Authentication failed, ...", "request_id": ...}}`.
- Live, 2026-12-20, authenticated chat, streaming, tool calls and rate-limit headers: not done. The stored credential was refused with 401. Daily limits quoted above come from the earlier 2026-11-13 measurement and are not re-checked.
