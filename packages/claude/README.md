# claude

Anthropic Claude through the vendor's own CLI. One shim, one transport:

| Provides | What it is |
|---|---|
| `claude--messages` | The official Claude Code CLI as a model client, through a loopback relay (`claude_cli` transport) |

The lane leaves the credential in the CLI's own login store. Sign in on the gateway host with `claude auth login --claudeai`.

The plan windows are read without a model turn: the shim's `quota.local` command sends a `get_usage` control request to the CLI, and `llm/quota.py` decodes its `rate_limits` answer.

## Model list

The admin panel's **Fetch models** asks the lane for the account's catalogue.
The CLI has no listing command, so the transport starts one short turn in
catalogue mode: the CLI signs its request as usual, the relay answers it
locally and reuses its headers for `GET /v1/models`, paging with `after_id`.
No model tokens are spent, and the CLI is stopped as soon as the read settles.
The list follows the signed-in account.

**Risk:** Anthropic's terms may not allow driving its CLI from another client.
Account suspension is possible. Use this lane at your own risk, and
preferably with a secondary account.

Maturity: experimental. Moved here from `llm-rosetta-shim-contrib/providers/claude` and `llm-rosetta-plugins-contrib/plugins/claude-cli`.
