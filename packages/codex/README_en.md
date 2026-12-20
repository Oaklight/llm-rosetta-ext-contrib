# <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/codex.svg" alt="Codex (ChatGPT plan) — `codex--open_responses` logo" height="40"> Codex (ChatGPT plan) — `codex--open_responses`

English | [中文](README_zh.md)

Serves the ChatGPT plan's Codex backend through llm-rosetta, on the same route,
credential and headers the official Codex CLI uses. This is what OpenAI calls
"Sign in with ChatGPT" for the Codex agent: the same backend that powers the
Codex app, reached with your own Codex sign-in.

Maturity: experimental. No claim in this file is verified against a live
account; every claim here is either wire facts taken from the Codex CLI's own
client and public docs, or marked unverified. Do not file a bug as "it doesn't
work" until you have run the checks under "Verification" below.

## What it is — and is not

This is **not** the SIWC (`openai_chatgpt`) lane. That lane signs in as a
ChatGPT _app_ (`chatgpt.tokens.use.direct`), which OpenAI refuses to let read
quota and offers only the `/v1` API. This lane is the **Codex route**: it
reuses the credential the Codex CLI keeps on disk and talks to
`https://chatgpt.com/backend-api/codex`, the same surface the Codex app uses.
Everything below follows from that split.

It is also **not** a way around the plan: requests consume the same windows,
credits and rate limits as the Codex app, and it will be rejected exactly when
the Codex app would be.

## Route

| Choice | What it is |
| --- | --- |
| **A (this lane)** | Direct HTTPS to `chatgpt.com/backend-api/codex` with the Codex CLI's token, `chatgpt-account-id` header and Codex client identity headers. zstd request compression (what recent Codex builds send) is **not** used; plain JSON is accepted. |
| B (not used) | Spawning `codex app-server` and speaking JSON-RPC to it. More faithful, much heavier; not implemented here. |

Request details:

- `POST {base}/responses` — Open Responses wire format, SSE streaming
  (`stream_required: true`), `store: false`, system messages hoisted.
- Headers: `Authorization: Bearer <codex access token>`, `chatgpt-account-id`
  (decoded from the token's `https://api.openai.com/auth` claim), plus the
  static identity headers `originator: codex_cli_rs`, `User-Agent:
  codex_cli_rs/0.179.0`, `version`, `OpenAI-Beta: responses=experimental`.
- Models come from `GET /models?client_version=0.179.0` on the same host; the
  list is whatever your plan and that client version expose.

## Credential handling

- **Panel sign-in (preferred).** The admin panel runs the Codex device flow
  (`auth.openai.com`, the Codex CLI's public client id): it shows a code and
  `https://auth.openai.com/codex/device`; approve there, then click *Complete
  sign-in*. The gateway stores its own tokens (mode `0600`, per provider) and
  refreshes them itself, so it never competes with a Codex CLI for the rotating
  refresh token. `revoke` forgets that record.
- **Fallback: the Codex CLI's file**, `$CODEX_HOME/auth.json` (default
  `~/.codex/auth.json`), used only while the lane has no sign-in of its own.
  It is **read-only**: never written, never refreshed (the CLI owns that
  refresh token). An expired token there raises a setup error.
- An `OPENAI_API_KEY`-shaped Codex sign-in is refused with a pointer to the
  API lane, because this lane exists for the ChatGPT plan.
- No credential ever leaves the machine except as the `Authorization` header
  to `chatgpt.com`.

## Quota

`quota.probe: codex` reads `GET https://chatgpt.com/backend-api/wham/usage`
with the same token and `chatgpt-account-id` header. Windows, resets, plan
and credits are parsed the same way as the `openai_chatgpt` unpacker. The
reading is **not** verified yet (no Codex credential was available to this
change's author at evaluation time); see "Verification".

## Limits and honesty

- `codex/backend` is an undocumented, unpublished surface. OpenAI can change
  or gate it at any time, including by client version.
- The client-version constant here (`0.179.0`) dates the request profile; when
  it is old, the models list may shrink (the backend gates newer models on a
  recent client). Bump it when a live check shows stale models.
- With neither a panel sign-in nor `~/.codex/auth.json`, the lane is unavailable: the gateway
  reports "sign-in required" and nothing is sent.
- This is not an endorsed integration. Use it like you would any other use of
  your ChatGPT plan, within OpenAI's terms.

## Verification

Not verified live as of this change. To verify on a machine with a Codex
sign-in:

1. Sign in from the admin panel (or `codex login`).
2. Configure this lane in the gateway and send one streaming request.
3. Check `/v1/models` (or the admin panel) lists your plan's models.
4. Check the quota panel shows the same windows as `codex` itself.

Record the date and outcome here when you do.

## Credits and related work

Route A is what magpie (yetone/magpie), opencode, Hermes and openclaw do;
magpie and Hermes document the `/wham/usage` and `/wham/usage/chatpass/apps`
reads. The SIWC twin logic (reading the same quota through a matched Codex
sign-in) lives in the sibling `openai_chatgpt` extension's `quota.py`.
