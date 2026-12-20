# cloudflare_workers_ai

Cloudflare Workers AI: serverless GPU inference on an OpenAI-compatible endpoint.

| Provides |
|---|
| `cloudflare_workers_ai--chat_completions` |

Maturity: experimental. Live verification: not done (no Cloudflare credentials were available when this extension was written).

## Setup

Two credentials are needed:

- an API token with `Workers AI - Read` and `Workers AI - Edit` (the shim reads `CLOUDFLARE_API_TOKEN`, or the provider's `api_key`);
- the account id, declared as the `account_id` form field.

### Get the API token and account id

Steps from the Workers AI REST API guide (read 2026-12-20):

1. In the Cloudflare dashboard, open the **Workers AI** page: <https://dash.cloudflare.com/?to=/:account/ai/workers-ai>.
2. Select **Use REST API**.
3. Under the token step, select **Create a Workers AI API Token**, review the prefilled permissions, select **Create API Token**, then **Copy API Token**. Save the value; the token stays listed under **My Profile > API Tokens** (per the guide), where it can be managed.
4. Under **Get Account ID**, copy the **Account ID**.

To build the token by hand instead of using the template (My Profile > API Tokens > Create Token > Create Custom Token), grant it `Workers AI - Read` and `Workers AI - Edit` on the account. Name it after its use, for example `llm-rosetta-ext`, so it can be revoked without guessing.

Put the values in the gateway environment, never in a file inside this extension:

```
CLOUDFLARE_API_TOKEN=<the token>
CLOUDFLARE_ACCOUNT_ID=<the account id>
```

The gateway reads `CLOUDFLARE_API_TOKEN` only. `CLOUDFLARE_ACCOUNT_ID` is not read by the gateway; use it to build the provider's `base_url` (below).

To check the pair before configuring the gateway, run this with both variables set (it prints the model list status, not the token):

```bash
curl -s -o /dev/null -w '%{http_code}\n' \
  -H "Authorization: Bearer $CLOUDFLARE_API_TOKEN" \
  "https://api.cloudflare.com/client/v4/accounts/$CLOUDFLARE_ACCOUNT_ID/ai/models/search?per_page=1"
```

`200` means the token and account id match. Any other status means the pair or the token permissions need a second look; the response body carries Cloudflare's error code (see the Workers AI errors page).

The account id is part of the URL, and the gateway does not expand placeholders in `base_url`. The shim ships `https://api.cloudflare.com/client/v4/accounts/ACCOUNT_ID/ai/v1`; set the provider's `base_url` with your real account id.

## What the docs say (read 2026-12-20, not probed live)

- Chat Completions: `POST {base_url}/chat/completions`, Bearer auth, model ids like `@cf/meta/llama-3.1-8b-instruct`. Embeddings exist at `/embeddings`; `/responses` exists for the two GPT-OSS models only and is non-streaming. This extension provides the chat lane only.
- Model discovery: `GET https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/models/search` (paged with `page`/`per_page`, filter `task=Text Generation`). It sits outside `/ai/v1`, so a provider that wants discovery sets `models_path` to that full URL. `llm/transforms.py` keeps entries whose `task.name` is `Text Generation` and returns `name` as the id. The response shape is taken from the API reference, whose example body is empty, so the entry fields are unconfirmed.
- Tool calls: the function-calling docs describe tools per model; support differs by model and is not asserted here.
- Errors: Cloudflare error codes are listed in the Workers AI errors page. `3036` (daily free allocation used, HTTP 429) and `3023` (account blocked, 403) are classed as credential errors; `5035` (model needs the Workers Paid plan, 403) as a request error. Capacity errors (`3040`, 429) are left to the generic 429 handling.
- Quota: the free allocation is 10,000 neurons per day, reset at 00:00 UTC. No endpoint returns the remaining neurons; usage is visible in the dashboard and the GraphQL analytics API. No quota probe is declared, so quota reads as unsupported.

## Tests

Mocked/offline only: registration, declared credential fields, model-list transform, error classification. Streaming and tool-call behavior are not covered; they run in the gateway's shared chat_completions path.
