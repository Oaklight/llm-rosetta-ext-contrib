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

## Lane options

`transport_options` is read and validated by the transport; a provider entry
may override any key. The shim documents each option beside its default:

| Option | What it does |
|---|---|
| `argv` | The CLI command (default `claude`). A provider may point at another install. |
| `args` | Extra CLI arguments; the shim loads the lane's own `--setting-sources user`. |
| `env`, `env_unset` | Environment overrides and removals. The shim removes the gateway process's Anthropic billing variables. |
| `upstream` | Send the turn through an organization gateway instead of Anthropic's API. |
| `processes` | Turns that may run at once (default 1; each costs ~250 MB). |
| `fallbacks` | Model ids the API may answer from when the requested model refuses (Anthropic's server-side-fallback beta). Empty by default. |
| `system_prompt` | `system_reminder` (default) keeps the CLI's prompt and prepends the host's system text to the first user turn as a `<system-reminder>`; `default_system` appends it after the CLI's prompt with `--append-system-prompt-file`. No mode replaces the CLI's prompt, and the CLI's stdin cannot replay a system role. |

**Risk:** Anthropic's terms may not allow driving its CLI from another client.
Account suspension is possible. Use this lane at your own risk, and
preferably with a secondary account.

Maturity: experimental. Moved here from `llm-rosetta-shim-contrib/providers/claude` and `llm-rosetta-plugins-contrib/plugins/claude-cli`.
