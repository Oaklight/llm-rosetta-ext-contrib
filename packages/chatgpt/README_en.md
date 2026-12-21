# <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/openai.svg" alt="chatgpt: ChatGPT plan lane logo" height="40"> chatgpt: ChatGPT plan lane

English | [中文](README_zh.md)

`chatgpt--open_responses` serves the ChatGPT plan allowance
(Go/Plus/Pro), not Platform API billing. It speaks the same Open Responses
wire format as `openai--open_responses`; the credential, the model list and
the accepted request surface differ.

Full user documentation:
<https://llm-rosetta.readthedocs.io/en/latest/guide/providers/openai_chatgpt/>

Maturity: beta (tests plus one live record). Moved here from `llm-rosetta-shim-contrib/providers/openai_chatgpt`.

## Install

```bash
pip install "git+https://github.com/Oaklight/llm-rosetta-ext-contrib@main#subdirectory=packages/chatgpt"
```

## Verified live: 2026-11-21

No dated live record is in the tree; the date is the reading of 125 production requests 2026-10-11..2026-11-21 (#1660 usage evidence). `auth.py` is an OAuth exchange (`auth.kind == "oauth"`); `quota.py` carries the `chatgpt_twin` twin probe (advisory, Codex-credentialed) and the in-band `openai_codex` classifier the leaf names.

Quota probe live check (2026-12-20, read-only GETs, one signed-in account on a production gateway; token values never logged): the plan's OAuth access token (audience `https://api.openai.com/v1`, scopes `chatgpt.tokens.use.direct email offline_access openid profile resource.invoke`, about 15 minutes of life) authenticates against `GET https://api.openai.com/v1/models` (200), but no usage endpoint accepts it:

| Request | Result |
| --- | --- |
| `chatgpt.com/backend-api/wham/usage` (with and without Codex headers) | 401 `no_matching_rule` / `rejected_by_access_enforcement` |
| `chatgpt.com/backend-api/codex/usage`, `/me`, `/accounts/check/v4-2023-04-27` | 401, same code |
| `api.openai.com/v1/usage`, `/v1/me`, `/v1/organization/usage/completions` | 401 `no_matching_rule` |
| `api.openai.com/v1/dashboard/billing/usage` | 401 `invalid_api_key` (the endpoint wants an API key) |
| `api.openai.com/v1/wham/usage`, `/v1/codex/usage` | 404 |

The access token carries no `chatgpt_account_id` (the `https://api.openai.com/auth` claim holds only `encrypted_auth_metadata` and `per_user_salt`; the ID token holds only `per_user_salt`), so `OpenAICodexProbe.headers()` returns no `chatgpt-account-id` header for this token.

### The Codex twin: how the allowance is read (2026-12-20)

The SIWC token cannot read plan quota. What can is the Codex app's own sign-in to the same ChatGPT account — the approach magpie uses. This extension therefore ships a second probe, `chatgpt_twin`, which:

1. reads the Codex sign-in from `$CODEX_HOME/auth.json`, or from `$CODEX_HOME/credential.json` when that holds the sibling `codex` extension's own (auto-refreshed) credential record — point `CODEX_HOME` at that provider's state directory to use it; default `~/.codex/auth.json`. Read-only: never refreshed or written here;
2. confirms the pair is the same ChatGPT account by asking `GET chatgpt.com/backend-api/wham/usage/chatpass/apps` (with the Codex token and `chatgpt-account-id`) whether this sign-in's client id is listed — exactly once, or no reading is made;
3. only then reads `GET chatgpt.com/backend-api/wham/usage` and parses the windows exactly as `OpenAICodexProbe` does.

The probe's role is `codex`, so the reading is **advisory**: shown, never used to demote a model credential. It fails closed — no Codex sign-in, an expired one, no matching app-list entry, or more than one — and says so instead of showing another account's numbers. It is not verified live: no host available for this change had a Codex sign-in, so the request sequence is covered by mocked tests only. To enable live readings on a host, sign in with the Codex app once (`codex login`), or sign in the sibling `codex` extension on the gateway and set `CODEX_HOME` to its provider state directory so this probe reads the record that extension keeps fresh; the next quota poll picks it up. The lane keeps `chatgpt_twin` in `quota.probe`; the in-band classifier (`429` / `subscription_sharing_usage_limit_exceeded`) is unchanged. Not tried: reading rate-limit response headers from an inference request (it would spend plan usage).

## Credential

- No `api_key_env`: the credential is minted by `auth.py` beside this file.
- Sign in from **Providers → Auth → Start browser sign-in** in the admin
  panel (the gateway returns an authorization URL; the operator pastes the
  callback URL back), or produce a record with
  `llm-rosetta-gateway credential <provider> --out record.json` and install it.
- Starting the browser sign-in again while connected is a re-login: the new
  challenge supersedes a pending one and a completed callback replaces the
  record.
- Access tokens live 3600 s. `connection.token_refresh_interval` is 2880 s so
  the scheduled refresher renews twelve minutes early; a reactive 401 refresh
  covers the rest. Refresh is asynchronous (`asyncio`; blocking HTTP runs on a
  worker thread, commands use an async subprocess).

## Model list

The route answers `{models: [{slug, visibility, …}]}` and the shim keeps the
entries marked `visibility: "list"`. That is the signed-in account's
entitlement, not the Platform API catalogue: expect fewer models than
`openai--open_responses`, and a different set per plan or app grant. Fetch the
list again after a plan change.

## Request surface

`store: false` is forced; `previous_response_id` and the fields listed in
`llm/transforms.py` are stripped. A `system`/`developer` item anywhere in
`input` is refused by the route (`400 System messages are not allowed`), so the
shim also runs the IR hoist transform: leading items become `instructions`,
late ones user turns. Streaming is required — a non-streaming Responses client
is refused with `400` naming `stream=true`. Only the `web_search` hosted tool is
declared. The plan allowance is in-band only: the probe classifies refusals and
is never polled.
