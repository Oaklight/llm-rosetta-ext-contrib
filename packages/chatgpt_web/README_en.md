# ChatGPT Web (instant) — `chatgpt_web`

English | [中文](README_zh.md)

`chatgpt_web--open_responses` serves ChatGPT through its **web chat backend**
(`chatgpt.com/backend-api`), not through the OpenAI API and not through the
Codex plan backend.  It exists for one reason: the web/mobile **Instant** mode.

OpenAI's help pages (checked 2027-01-02) say ChatGPT and Codex share one
usage allowance, and *text chats on Instant do not count toward it* — higher
reasoning counts even when ChatGPT switches automatically:

- <https://help.openai.com/en/articles/20001625> (ChatGPT and Codex shared usage)
- <https://help.openai.com/en/articles/20001354> (Choosing a model in ChatGPT)

The sibling `chatgpt` extension signs in with ChatGPT against
`api.openai.com/v1`, and the `codex` extension talks to
`chatgpt.com/backend-api/codex`; Codex activity is metered.  Neither reaches
the web conversation endpoint where Instant lives.

**Maturity: experimental. Live-verified on 2027-01-02** against a signed-in
ChatGPT account: `/backend-api/models` returned 25 slugs and a streaming
completion for `gpt-6-instant` answered `Hi!` over HTTP 200. The wire facts
below come from public open-source web clients (the same requests the
chatgpt.com browser app sends). Quota non-consumption was not verified
programmatically; check `Settings > Usage` around a test chat.

## Risks and limits

- `chatgpt.com/backend-api` is an undocumented, unpublished surface. OpenAI
  can change or gate it at any time; a browser build change can break the
  proof-of-work/Turnstile payloads in `transport/pow.py`.
- The web endpoint sits behind browser checks (Cloudflare, sentinel,
  proof-of-work, Turnstile). This lane uses Python's stdlib TLS stack, **not** a
  Chrome TLS fingerprint, so requests may be refused with an HTML challenge
  where a browser-shaped client succeeds. That failure is reported as a
  non-JSON upstream answer, not worked around.
- Driving the web backend from a gateway is not an endorsed integration. Use
  it within OpenAI's terms, and prefer a secondary account.
- **Text only.** A request that declares tools is refused with HTTP 400; the
  web conversation payload carries no client tool definitions. Attachments and
  images are not uploaded; image/file parts become a placeholder sentence.
- **Stateless by default.** The full history must arrive in `input`; the
  transport sends `history_and_training_disabled: true` unless
  `transport_options.save_history` is `true`, so gateway traffic does not fill
  the account's chat history.
- Instant vs thinking: an explicit `*-instant` model slug always stays
  Instant (a client's reasoning effort does not upgrade it). Any other model
  with reasoning effort `none`/`minimal` maps to the family's `*-instant`
  slug for the GPT-4/5 families in `transport/wire.py`. Model slugs the table
  does not know pass through exactly as configured.

## Install

```bash
pip install "git+https://github.com/Oaklight/llm-rosetta-ext-contrib@main#subdirectory=packages/chatgpt_web"
```

## Credential

The lane authenticates with a signed-in **chatgpt.com browser session**. The
exchange (`auth.py`) turns it into the short-lived web access token at
`GET https://chatgpt.com/api/auth/session` and refreshes it from the stored
cookie when the JWT's `exp` passes.

Supply one of:

- the provider's `api_key` (or `CHATGPT_WEB_SESSION`) holding a Cookie header
  from chatgpt.com (e.g. `__Secure-next-auth.session-token=...`), a browser
  cookie export (JSON), or the bare value of
  `__Secure-next-auth.session-token` / `__Secure-authjs.session-token`;
- a web access token (JWT) directly — used until it expires, with no refresh;
- a credential record installed through the admin panel's **Install a record**
  box (a JSON object with `session_cookie`, see below).

Newer builds chunk a large session cookie into `__Secure-next-auth.session-token.0`,
`.1`, ... cookies (visible in DevTools' cookie table). Paste the full Cookie
header or all chunks; the exchange joins the chunks in numeric order into the
base cookie. A single chunk is not a valid credential.

Install it through **Providers -> the provider -> Credential -> Install a
record** (or `PUT /admin/api/config/providers/<name>/credential`) with a JSON
object, because the provider editor's setup fields are capped at 200
characters and cannot hold a session cookie:

```json
{"session_cookie": "__Secure-next-auth.session-token.0=...; __Secure-next-auth.session-token.1=..."}
```

The box is pre-filled with that template and shows the steps for copying the
cookie (F12 -> Network -> any chatgpt.com request -> copy the Cookie header).
Replace the `...` parts with the copied value; an unedited template is
refused without a network call.

The value may also be the full Cookie header, the concatenated token under
`__Secure-next-auth.session-token=...`, a bare cookie value, or an access
token under `access_token`.  Setting the provider's `api_key` (or
`CHATGPT_WEB_SESSION`) to the same value works too.

The cookie is stored mode `0600` under the provider's state directory; it is
never logged and never sent upstream as a static header.

## Model list

`GET /backend-api/models?iim=false&is_gizmo=false` answers
`{"models": [{slug, title, enabled, is_hidden, ...}]}`. The shim's
`llm/transforms.py` keeps the entries the web picker shows and offers the
`slug` as the model id. Add the instant slug you want (for example
`gpt-5-6-instant`) as a model in the gateway; if the listing does not show
it, name the model entry after the slug directly.

## Request surface

- `POST /backend-api/sentinel/chat-requirements` is called first when
  `transport_options.sentinel` is true (the default); the returned chat token,
  proof-of-work answer and Turnstile token ride the conversation request.
- `POST /backend-api/conversation` carries the Open Responses `instructions`
  and `input` as web `messages` (`author.role` `user`/`assistant`/`system`).
  `reasoning.effort` maps to the web `effort` (`standard`/`extended`) or to an
  instant slug, as described above.
- The web SSE patch stream (`{"p": "/message/content/parts/0", "o":
  "append", "v": ...}`, message envelopes, `[DONE]`) is translated into Open
  Responses events (`response.created`, message item/part, `output_text.delta`,
  `response.completed`; error frames become `error` + `response.failed`).
- Streaming is required (`stream_required: true`); a non-streaming client is
  served by the gateway's stream-to-response reassembly.
- `transport_options`:
  - `save_history` (bool, default `false`) — let ChatGPT store the chat.
  - `sentinel` (bool, default `true`) — skip the sentinel call when `false`.

## Verification

Verified live on 2027-01-02 on a signed-in ChatGPT account (local gateway,
model `gpt-6-instant`):

1. A pasted chatgpt.com Cookie header (chunked `.0`/`.1` session cookie) was
   installed as a credential record; `/api/auth/session` returned the account
   email and a web access token.
2. `GET /backend-api/models` returned 25 web slugs, including `gpt-6-instant`,
   `gpt-6-2-instant`, `gpt-6-thinking` and `gpt-6`.
3. `POST /v1/chat/completions` (`stream: true`, no tools) for `gpt-6-instant`
   returned HTTP 200 and streamed `Hi!` in 2.3 s.
4. Quota non-consumption was **not** verified programmatically: compare
   `Settings > Usage` before and after an Instant text chat by hand.

## Credits and related work

The request/stream shapes and the sentinel PoW/Turnstile routines follow the
public open-source ChatGPT-web clients (e.g. `yetone/magpie` for the shared
allowance reads, and `chat2api`-style web adapters for the conversation
payload). The sibling `chatgpt` extension's README records the same 2026-12-20
live check that its Sign-in-with-ChatGPT token is refused by
`chatgpt.com/backend-api/*`.
