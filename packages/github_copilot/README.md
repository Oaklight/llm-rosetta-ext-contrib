# github_copilot: native GitHub Copilot shim

`github_copilot--chat_completions` serves GitHub Copilot's native model plane over the OpenAI Chat Completions wire format; `github_copilot--embedding`, `github_copilot--systemone` and `github_copilot--openai_decisions` expose the account's embedding and decision-model endpoints on the same exchange. It is an experimental, direct-HTTP llm-rosetta extension: there is no standalone proxy, no Claude/agent runtime, and no dependency on the GitHub Copilot CLI or SDK. The only imports are the Python standard library and `llm_rosetta.contracts.*`.

## Status

Maturity: **experimental**. The wire facts below were reverse-engineered on 2026-12-19 from the community [`ericc-ch/copilot-api`](https://github.com/ericc-ch/copilot-api) source and cross-checked against the published `@github/copilot` 1.0.129 and `@github/copilot-sdk` 1.0.34 packages (the SDK is a JSON-RPC client for the CLI; its schema and prose confirm the `/chat/completions` path and the `/copilot_internal/v2/token` response shape). The official CLI binary itself was not executed. The 63 package tests run entirely against mocked HTTP answers; minimal live device-flow, model-plane, quota and FIM probes were run on 2026-12-19 (below and in [RESEARCH.md](RESEARCH.md)).

## What the extension adds

| File | Role |
|:---|:---|
| `provider.yaml` | Vendor manifest: `https://api.githubcopilot.com`, fixed editor fingerprint headers, `x-request-id`, `GITHUB_COPILOT_TOKEN` input default. |
| `llm/provider.yaml` | The `github_copilot--chat_completions` leaf, `/models` path, and the `github_copilot` quota probe. |
| `embeddings/provider.yaml`, `embeddings/transforms.py` | The `github_copilot--embedding` leaf (`openai` embeddings, `/embeddings`) and a picker filter that keeps only `capabilities.type == "embeddings"`. |
| `decisions/systemone/provider.yaml`, `decisions/systemone/transforms.py` | The `github_copilot--systemone` leaf (`systemone`, `/v1/systemone`) and a picker filter for `/v1/systemone`. |
| `decisions/openai_decisions/provider.yaml`, `decisions/openai_decisions/transforms.py` | The `github_copilot--openai_decisions` leaf (`openai_decisions`, `/v1/decisions`) and a picker filter for `/v1/decisions`. |
| `auth.py` | GitHub device flow, GitHub-token-to-Copilot-token exchange, refresh deadlines, record store, and the second `"github"` credential role for the usage read. |
| `quota.py` | Advisory allowance probe against `https://api.github.com/copilot_internal/user`. |

The chat, embeddings and decision lanes share the vendor base URL, credentials and static headers; core's `chat_completions`, `openai` embedding and decision converters handle the wire bodies and the gateway handles HTTP.

## Authentication and token lifecycle

The exchange supports two paths and never logs a secret.

### 1. Device sign-in (default)

The shim implements the standard GitHub OAuth device flow with the public client id `Iv1.b507a08c87ecfe98` and scope `read:user` (the same constants `copilot-api` uses):

1. `POST https://github.com/login/device/code` with `{client_id, scope}` returns `device_code`, `user_code`, `verification_uri`, `expires_in`, `interval`. The `device_code` is a secret and is only stored in `pending-login.json` (mode `0600`); the admin response returns the verification URL and user code, never the device code.
2. `POST https://github.com/login/oauth/access_token` with `{client_id, device_code, grant_type: "urn:ietf:params:oauth:grant-type:device_code"}` is polled. `authorization_pending` keeps waiting; `slow_down` increases the interval by 5 s (bounded); `expired_token`, `access_denied` and the other terminal errors clear the pending file and fail.
3. The resulting GitHub OAuth token is exchanged at `GET https://api.github.com/copilot_internal/v2/token` for a short-lived Copilot bearer token. That endpoint returns `token`, `expires_at` (epoch seconds) and `refresh_in` (seconds). The GitHub token is sent with `Authorization: token <github>` plus the editor fingerprint headers.
4. `GET https://api.github.com/user` is called once, best-effort, for a display login / account id. A failure there does not fail the sign-in.

The record (`credential.json`, mode `0600`, atomic write) lives under the gateway-supplied `<data_dir>/shim-auth/<provider>` directory, or `~/.config/llm-rosetta/github_copilot/<provider>` when the gateway has no data directory. Two configured providers therefore never share a record. The refresh deadline is `min(expires_at - 60, now + refresh_in - 60)` when the vendor supplies them; `next_refresh_at()` exposes it locally and the gateway's scheduled refresher uses the earlier of that deadline and `connection.token_refresh_interval` (1800 s fallback). A refresh re-runs only the Copilot token exchange; the device flow is not repeated.

### 2. Existing GitHub token

An operator may supply an existing GitHub token with Copilot access as the provider's `api_key` or through `GITHUB_COPILOT_TOKEN`. The exchange sets `consumes_key = True`, which tells the gateway the key is an *input* to the exchange rather than a second static credential. The token is exchanged for a Copilot bearer token on each mint and is never written to disk by this module. Consequently this path has no local account identity (`account_id()` returns `None`), no stored refresh deadline, and `needs_interactive_setup()` is `False`.

### Errors and secret handling

* A `401` from the Copilot token exchange raises `InteractiveSetupRequired`: the stored GitHub grant was revoked/expired and a human must sign in again. A `403` is an `AuthExchangeError` with the scrubbed vendor message (for example no Copilot entitlement).
* All known secrets (device code, GitHub token, Copilot token) are scrubbed from vendor error text before it is raised.
* HTTP redirects are refused, response bodies are capped at 1 MiB, and every call has a 20 s timeout.
* `revoke()` deletes the local record and any pending sign-in and returns `False`. GitHub's public device-flow client has no client secret and cannot call the app's token-revocation endpoint; the grant remains valid at GitHub until the user revokes the application in GitHub Settings.

## Model discovery

`GET https://api.githubcopilot.com/models` with the Copilot bearer token returns the account's listing (`{data: [{id, name, vendor, capabilities: {family, limits, supports, tokenizer, type}, model_picker_enabled, preview, policy, version, ...}]}`). The gateway's admin model-fetch path uses `connection.models_path` directly, so the model roster follows the signed-in plan/organisation instead of a static list. Availability and the exact models differ by plan and can change.

The three new lanes each declare a `model_list_transform` that slices this same catalog: the embedding picker keeps `capabilities.type == "embeddings"`, and each decision picker keeps entries whose `supported_endpoints` names that lane's path (`/v1/decisions` or `/v1/systemone`). The chat lane keeps all entries (matching `copilot-api`'s model route and the earlier behavior). No `model_limits` are declared because no field was verified as authoritative. On the 2026-12-19 live check the endpoint answered HTTP 200 with 47 entries: 41 chat, 3 embeddings, 2 decisions and 1 completion; `model_picker_enabled` was `false` for all 47. The full sanitized catalog table and listing-vs-callable analysis are in [RESEARCH.md](RESEARCH.md).

## Request headers

Static fingerprint headers (from `copilot-api` 0.26.7):

| Header | Value |
|:---|:---|
| `Authorization` | `Bearer <Copilot token>` (from `auth.py`) |
| `copilot-integration-id` | `vscode-chat` |
| `editor-version` | `vscode/1.104.3` |
| `editor-plugin-version` | `copilot-chat/0.26.7` |
| `user-agent` | `GitHubCopilotChat/0.26.7` |
| `openai-intent` | `conversation-panel` |
| `x-github-api-version` | `2025-04-01` |
| `x-vscode-user-agent-library-version` | `electron-fetch` |
| `x-request-id` | fresh value per upstream request (gateway `request_header`) |

**Caveat — two per-request headers are not implemented in this MVP.** `copilot-api` sets `X-Initiator` to `agent` when the request history contains an `assistant` or `tool` message and to `user` otherwise, and sets `Copilot-Vision-Request: true` when any message part is an `image_url`. Neither depends on a static connection value: the Rosetta shim contract exposes only body transforms, not request-header transforms. A faithful implementation would need an extension transport sidecar that reimplements the HTTP client; that was left out to keep the shim minimal and stdlib-only. The consequences are unverified: requests may be attributed differently for usage/rate accounting, and vision requests may be refused or behave differently without the vision header. Do not rely on image input until this is measured and, if needed, implemented.

## Streaming, tool calls, and request surface

The Copilot model plane accepts the standard OpenAI Chat Completions body (`messages`, `tools`, `tool_choice`, `stream`, etc.) and answers plain JSON or `text/event-stream` with `data: {...}` chunks ending in `[DONE]`. The core `chat_completions` converter and gateway transport handle both; the package adds no body transforms and tests a `messages -> chat_completions` request with tool definitions and a streamed `tool_calls` delta sequence. Tool result replay (`role: "tool"`, `tool_call_id`) is likewise the standard Chat Completions shape.

The embedding lane sends `POST /embeddings` and relies on core's `openai` embedding converter, which normalizes a string `input` to a list (the live endpoint refused a string input with HTTP 400 `text/plain` and accepted an array) and fills the missing top-level `object`/`model` fields in the response envelope. The OpenAI Decisions lane sends `POST /v1/decisions` with the `openai_decisions` format; the System One lane sends `POST /v1/systemone` with the `systemone` format. Both decision responses are probabilistic typed answers, not chat completions; streaming and tool-call behavior on decision/embedding endpoints was not probed.

FIM/inline completion (`copilot-proxy.githubusercontent.com/v1/engines/{engine}/completions`, legacy `choices[].text` SSE) is **not** exposed as a chat lane: it is a code-completion endpoint with no messages, tools, model, usage or tool-call fields, and routing generic chat through it would be lossy and misclassify traffic. The sanitized endpoint/format findings and local lossiness prototype are recorded in [RESEARCH.md](RESEARCH.md).

## Allowance / quota probe

`GET https://api.github.com/copilot_internal/user` is authenticated with the GitHub token (`Authorization: token <github>`), not the Copilot token; the Copilot token is refused there. `quota.py` therefore declares `credential_role = "github"`. The gateway asks `auth.py` for that role and marks the reading **advisory**: it is displayed on the panel and never demotes a model credential. The probe maps `quota_snapshots.chat`, `quota_snapshots.completions` and `quota_snapshots.premium_interactions` to `QuotaWindow`s, derives used share from `percent_remaining` (or `entitlement`/`remaining` as a fallback), treats `unlimited` as not exhausted, attaches `quota_reset_date` when it parses, and reports `copilot_plan` (falling back to `access_type_sku`) as the plan. A zero-entitlement bucket that is not unlimited (observed live for `premium_interactions` on `free_limited_copilot`) is reported as `status: "not_included"` with `used_percent: None` and stays blocking/exhausted, rather than as 100% used. The probe is polled every 300 s. In-band classification is limited to HTTP 429 and 403 bodies whose wording explicitly says rate limit / too many requests; authorization 403s are not demoted.

The 2026-12-19 live snapshot reported `copilot_plan: individual`, `access_type_sku: free_limited_copilot`, reset `2027-01-01`, and exactly three buckets: chat 200/200, completions 2000/1999, premium_interactions 0/0 not unlimited. **No separate embeddings or decisions quota bucket exists in this snapshot**; 200 responses from those probes do not prove they are free or unlimited. Details are in [RESEARCH.md](RESEARCH.md).

## Errors

The extension does not proxy model traffic itself. Model-plane errors (for example 400 on an unsupported model, 401, 403, 429, 5xx) are returned by the gateway from the upstream response; upstream error bodies are not transformed. The 401 path triggers the gateway's reactive credential refresh, which re-exchanges the stored GitHub token; if GitHub refuses that with 401 the exchange reports that interactive sign-in is required. The usage read has its own `describe_error()` wording for 401/403/other statuses.

## Terms, privacy, and account risks

* This is **not** a supported GitHub API. It reproduces wire behavior observed in a third-party reverse-engineered project (`copilot-api`) and in the official CLI's network surface. GitHub can change endpoints, headers, token lifetimes or the model schema at any time.
* Use only with your own GitHub Copilot subscription and within GitHub's [Acceptable Use Policies](https://docs.github.com/site-policy/acceptable-use-policies/github-acceptable-use-policies) and [GitHub Copilot terms](https://docs.github.com/site-policy/github-terms/github-terms-for-additional-products-and-features#github-copilot). `copilot-api`'s own README warns that excessive automated or scripted use (including rapid or bulk requests) may trigger GitHub abuse detection, a Security warning, or temporary suspension of Copilot access.
* This shim does **not** implement rate-limit evasion, retry amplification or bulk traffic. Keep request rates normal and human-paced.
* FIM/inline completion is deliberately **not** routed through this shim's chat or other lanes. Treating inline code completion as generic chat, or using a completion entitlement to bypass chat/model limits, is outside the supported use described here and was not implemented. The FIM endpoint/format was inspected only to document the boundary.
* The quota snapshot has no embeddings or decisions bucket; do not infer free or unlimited use from a 200 response or from bucket absence. Embeddings and decisions use the same Copilot account token and are subject to GitHub's billing/terms.
* Prompts sent through the lane go to GitHub Copilot under GitHub's terms and privacy policy; this repository adds no logging of prompt bodies or tokens, but the gateway's own request logging behavior is separate.
* No tokens, device codes or account records exist in this repository or in tests; tests use fake values and a fake HTTP transport.

## Configuration

The shim defaults to the individual Copilot host `https://api.githubcopilot.com`. A business or enterprise plan may need the matching host (`https://api.business.githubcopilot.com` or `https://api.enterprise.githubcopilot.com`) set as the provider's `base_url`; `copilot-api` selects this from an account-type flag, which this extension does not infer. The model-plane URL template is `{base_url}` plus the lane's `default_path`: `/chat/completions` for chat, `/embeddings` for embeddings, `/v1/decisions` for OpenAI Decisions and `/v1/systemone` for System One; the listing is `connection.models_path`.

```jsonc
{
  "providers": {
    "copilot": {
      "type": "github_copilot--chat_completions"
      // optional existing-token path: "api_key": "<github token>" (or set GITHUB_COPILOT_TOKEN)
      // optional business/enterprise host: "base_url": "https://api.business.githubcopilot.com"
    },
    "copilot_embeddings": {
      "type": "github_copilot--embedding"
      // same auth options; each configured provider has its own credential record
    },
    "copilot_decisions": {
      "type": "github_copilot--systemone"
      // or "github_copilot--openai_decisions" for /v1/decisions
    }
  },
  "models": {
    "gpt-4.1": { "provider": "copilot" },
    "text-embedding-3-small": { "provider": "copilot_embeddings" },
    "microsoft-decision-1-1": { "provider": "copilot_decisions" }
  }
}
```

With no token supplied, sign in once from the gateway admin panel's browser/device sign-in: the panel shows the GitHub verification URL and the user code, the operator approves the device at GitHub, then clicks **Complete sign-in** (the device flow has no redirect callback, so a single poll happens on that click; click again if GitHub has not registered the approval yet). Alternatively run the exchange's blocking `login()` flow on a machine with a browser (for example via `llm-rosetta-gateway credential <provider> --out …`) and install the record. The device code lasts 900 s by default; starting sign-in again supersedes an unfinished attempt.

## Verified live: 2026-12-19

Maturity remains **experimental**; this is one minimal smoke check on a single individual account, not broad plan coverage. The device flow was approved in a local Chromium session and completed through the extension's own `complete_login`; the resulting credential record was stored with mode `0600` under `~/.config/llm-rosetta/github_copilot/github-copilot-live/` and no token was printed or logged.

All requests used the shim's provider manifest headers, the exchanged Copilot bearer token, and the native Python client; the chat, stream and tool requests also passed through `ConversionPipeline("messages", "chat_completions", target_shim="github_copilot--chat_completions")` after loading the package with `load_providers_from_dir`.

| Check | Result |
|:---|:---|
| `GET /models` | HTTP 200, `object: list`, 47 model entries. IDs observed (public identifiers, no account data): `albatross`, `claude-fable-5.1`, `claude-fable-5.2`, `claude-haiku-5.5`, `claude-opus-5.5`, `claude-opus-5`, `claude-sonnet-5.5`, `claude-sonnet-5`, `copilot-search-a`, `copilot-search-b`, `eagle-bald`, `gpt-5.4-nano`, `gpt-5.6-luna`, `gpt-5.6-sol`, `gpt-6.1-sol`, `gpt-6-astra`, `gpt-6-luna-decisions`, `gpt-6-luna`, `gpt-6-sol`, `hawk-goshawk`, `hawk-redtail`, `kimi-k3.1-pro`, `kimi-k3-base`, `mai-code-2-flash`, `mai-code-2.1`, `mai-code-2`, `microsoft-decision-1-1`, `gpt-4o-mini-2024-07-18`, `gpt-4o-2024-11-20`, `gpt-4o-2024-08-06`, `text-embedding-3-small`, `text-embedding-3-small-inference`, `claude-haiku-4.5`, `gpt-4.1-2025-04-14`, `gpt-5.6-luna-free-auto`, `gpt-41-copilot`, `gpt-3.5-turbo-0613`, `gpt-4`, `gpt-4-0613`, `gpt-4-0125-preview`, `gpt-4o-2024-05-13`, `gpt-4-o-preview`, `gpt-4.1`, `gpt-3.5-turbo`, `gpt-4o-mini`, `gpt-4o`, `text-embedding-ada-002`. |
| Non-stream chat | HTTP 200 `application/json`; requested `gpt-4o-mini`, answered `gpt-4o-mini-2024-07-18`; `finish_reason: stop`; content `pong`; usage `prompt 15 / completion 1 / total 16`. Rosetta converted it to a Messages response (`type: message`, `stop_reason: end_turn`, text `pong`, input 15 / output 1). |
| SSE stream chat | HTTP 200 `text/event-stream`; 7 `data:` lines ending in `[DONE]`, 5 choice chunks; `finish_reason: stop`; text `one two three`; usage `prompt 16 / completion 3 / total 19`. Rosetta's stream processor emitted 8 Messages events including `message_start`, content deltas, `message_delta` and `message_stop`. |
| Tool call | Forced `get_weather` via a Messages `tool_choice` converted to `{"type": "function", "function": {"name": "get_weather"}}`; HTTP 200; one function call `{"city": "Paris"}` with an id; usage `prompt 71 / completion 5 / total 76`. The vendor returned `finish_reason: "stop"` with the tool call present; Rosetta converted it to `stop_reason: tool_use` with one `tool_use` block whose input was `{"city": "Paris"}`. |
| Quota snapshot | `GET https://api.github.com/copilot_internal/user` with the GitHub token: HTTP 200; `copilot_plan: individual`, `access_type_sku: free_limited_copilot`, `quota_reset_date: 2027-01-01`; buckets chat 200/200 (100%), completions 2000/1999 (99.9%), premium_interactions 0/0 (`unlimited: false`). No embeddings or decisions buckets. The improved parser reports premium_interactions as `not_included`, used `None`, exhausted `true`. |
| Embeddings probe | String `input` for `text-embedding-3-small`: HTTP 400 `text/plain` `Bad Request`. Array `input: ["hello world"]` with `dimensions: 64` for `text-embedding-3-small` and `text-embedding-3-small-inference`: HTTP 200, keys `data`/`usage`, one 64-dim vector, usage `prompt 2 / total 2`. |
| Decisions probes | `POST /v1/decisions` with `gpt-6-luna-decisions`: HTTP 200, response model `gpt-6-luna`, predicate/choice answers, usage `input 264 / total 264`. `POST /v1/systemone` with `microsoft-decision-1-1`: HTTP 200, response model `microsoft-decision-1.1`, `noul` 0.995864 and choice dept `billing` 0.75349, usage `input 80 / output 2`. |
| FIM probe (not exposed) | `POST copilot-proxy.githubusercontent.com/v1/engines/gpt-41-copilot/completions` with `OpenAI-Intent: copilot-ghost`: HTTP 200 `text/event-stream`, 5 `data:` lines ending `[DONE]`, 4 chunks, text `a - b`; no model, usage or tool calls. Kept out of the chat lane; see [RESEARCH.md](RESEARCH.md). |

Observed caveats from this run:

- The device sign-in's best-effort `GET /user` left the stored `user` map empty, so `describe()` had no login label and `account_id()` stayed `None` for this record. Sign-in, token exchange and inference were unaffected; this was not investigated further during the minimal run.
- The Copilot token response gave a roughly 24-hour token lifetime in this run; `token_refresh_interval: 1800` and `next_refresh_at()` still renew well before expiry.
- The tool-call response's `finish_reason` was `stop` rather than `tool_calls` while `tool_calls` was present; downstream code should inspect `tool_calls`/converted `tool_use` blocks rather than rely on that finish reason alone.
- The two dynamic request headers (`X-Initiator`, `Copilot-Vision-Request`) remain unimplemented as described above; this smoke run used text-only requests and did not test vision.

## Verified tests

`python -m pytest packages/github_copilot -q`: 63 passed. Coverage includes mocked device start/poll/slow_down/expiry/denial, secret scrubbing, token exchange and refresh timing, the `consumes_key` path without disk writes, record permissions and per-provider isolation, install validation, quota parsing (including the live-shaped zero-entitlement `not_included` bucket) and advisory role wiring, shim registration/headers for all four lanes, model-list filters, embedding and decision converter round-trips with live-shaped bodies, a tool-definition request conversion, and a streamed tool-call delta sequence. The separate live smoke results are recorded above; the package tests themselves make no network calls.

## Development

- `llm-rosetta ext check packages/github_copilot` validates the folder, manifest, shim tree and wheel.
- `python scripts/check_layout.py` validates repository layout.
- `python -m pytest packages/github_copilot -q` runs the mocked tests.
