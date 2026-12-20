# modelscope

ModelScope: Alibaba's model hub, served through an OpenAI-compatible inference gateway. Free API-Inference for registered users.

| Provides |
|---|
| `modelscope--chat_completions` |

Maturity: experimental. The lane is wired and unit-tested, but live inference has not been verified on this account (see Verification).

Moved here from `llm-rosetta-shim-contrib/providers/modelscope`.

## Verification (live, 2026-12-20)

All calls used the account's stored `MODELSCOPE_API_KEY` against `https://api-inference.modelscope.cn/v1`.

- `GET /v1/models` — 200, also without credentials: 43 entries, `object: ""`, `owned_by: "system"`, no type field, ids shaped `org/Model`. Two entries are image-editing models (`Qwen/Qwen-Image-Edit`, `MusePublic/Qwen-Image-Edit`); the chat picker drops them (`llm/transforms.py`).
- `POST /v1/chat/completions` — every model tried answered `403 {"error": {"message": "For account security, please complete your profile via email verification. ..."}}`. This account has not completed ModelScope's email verification, so **chat, streaming, tools, reasoning output and any other inference behaviour are unverified**. The same refusal appears for models that exist and for models that otherwise answer `400`.
- Models that do not map to a serving provider answer `400 {"error": {"message": "Model id : <id> , has no provider supported"}}` (e.g. `deepseek-ai/DeepSeek-V4.1-Flash`, `Qwen/Qwen3.5-27B`, `moonshotai/Kimi-K3.1-Pro`, `stepfun-ai/Step-3.5-Flash`, `ZhipuAI/GLM-5.2`). The chat error envelope is `{"error": {"message": ..., "request_id": ...}}`; the `/embeddings` 400 used `{"errors": {"message": ...}}` instead.
- `POST /v1/embeddings` — endpoint exists (not 404), but no embedding model appears in the catalogue; `"Invalid model id"` for both a non-catalogue id and a chat catalogue id. Embeddings: **not usable** as measured.
- `POST /v1/responses` — routed (not 404), answers `400 ... has no provider supported` for the models tried.
- `POST /v1/rerank` — 404 page not found.
- `GET /usage`, `/dashboard/billing/usage`, `/account/usage`, `/quota`, `/billing` — all 404. No usage endpoint exists.
- Anthropic-compatible host — ModelScope documents an Anthropic-compatible API at `https://api-inference.modelscope.cn` (`POST /v1/messages`); the path is routed (not 404) and answers the same account-verification 403 as the OpenAI route. Not wired as a lane; unverified beyond reachability.
- Image generation: `POST /v1/images/generations` answers the same 403 account-verification refusal. The async task API is unverifiable without a verified account.

No response carried a rate-limit header — not the 200 on `/v1/models`, not the 400s, not the 403s. The 2000/day, 500/model daily limits quoted before come from a 2026-11-13 measurement and could not be re-measured: no 429 was observed and no `x-ratelimit-*`-style header exists on any response seen. Treat those numbers as unverified.

## Notes

Access needs a ModelScope account with email verification completed (and the older docs tie inference to a real-name-verified Alibaba Cloud account). The 403 above is the account-level gate, not a per-model refusal: the same body came back for every model exercised.

The quota contract (`llm/quota.py`) passes a probe the status and body of an error, never response headers, so this lane cannot read per-minute counters even if the vendor sends them. The `in_band` probe is kept only to classify a 429 (`cooldown_seconds: 60`); no 429 was observed live. Reading rate-limit headers would need a core change (header access in the quota contract) — tracked as a follow-up, not worked around here.

`error_class_rules`: a 403 body matching `email verification|account security` is classified `credential` (demotes the account so another can serve); other 4xx pass through unchanged.

## Not provided, and why

- **Embeddings lane** — no embedding model in the catalogue and `/embeddings` rejects every id tried (2026-12-20). Nothing to serve; adding the lane would be empty scaffolding.
- **Decisions lane** — ModelScope API-Inference has no decision-style API; nothing to wrap.
- **Image lane** — inference refused on this account; not verified, not added.
- **Anthropic-compatible lane** — documented by the vendor and routed, but unverifiable without a verified account; not added.

## Verification checklist

- Mocked tests (`tests/`): registration, in-band quota probe (429 classification, resolution reports unsupported), model-list transform (image models dropped, ids unchanged), 403 error classification.
- Live, 2026-12-20, authenticated: `GET /v1/models` 200; all inference endpoints refused 403 (account verification). Chat, streaming, tools, reasoning: **not verified**.
- Live, unauthenticated, 2026-12-20: `GET /v1/models` 200.

The daily quota and per-model cap figures are **not** re-verified; do not quote them as current.
