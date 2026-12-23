# <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/claude-color.svg" alt="claude logo" height="40"> claude

English | [中文](README_zh.md)

Anthropic Claude through the vendor's own CLI. One shim, one transport, and three CLI commands:

| Provides | What it is |
|---|---|
| `claude--messages` | The official Claude Code CLI as a model client, through a loopback relay (`claude_cli` transport) |
| `init`, `config`, `login` | `llm-rosetta claude` commands that edit and inspect the gateway config and start the vendor sign-in |

The lane leaves the credential in the CLI's own login store. Sign in from the admin panel's **Sign in** button, with `llm-rosetta claude login`, or directly on the gateway host with `claude auth login --claudeai` using the lane's `CLAUDE_CONFIG_DIR` (by default `<data>/lanes/claude/claude`).

## Commands

```bash
llm-rosetta claude init [--provider claude]    # add the claude--messages provider
llm-rosetta claude config [--json]            # show only the Claude part of the config
llm-rosetta claude login [--provider claude]  # start the vendor sign-in flow
```

`init` leaves an existing provider entry untouched, so its `transport_options` and other settings survive a re-run. `config --json` prints only the filtered Claude providers, models and references; the non-JSON form is a short summary. `login` drives the CLI's own sign-in through the gateway's `credential --json` command and prints the token-free account summary, never a credential record.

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
| `max_pending` | Turns that may wait for a process slot on this provider (default 8; `0` refuses immediately). |
| `global_max_pending` | Hard ceiling on waiting turns across every provider on this transport (default 64; `0` disables). |
| `global_processes` | Hard process cap across every provider on this transport; the strictest positive value wins (`0`, the default, leaves only the per-provider cap). |
| `queue_timeout` | Seconds a turn may wait for a slot (default 10), always clipped to the request's remaining budget. A saturated lane answers 503 with `Retry-After`, not an upstream error. |
| `fallbacks` | Model ids the API may answer from when the requested model refuses (Anthropic's server-side-fallback beta). Empty by default. |
| `system_prompt` | `system_reminder` (default) keeps the CLI's prompt and prepends the host's system text to the first user turn as a `<system-reminder>`; `default_system` appends it after the CLI's prompt with `--append-system-prompt-file`. No mode replaces the CLI's prompt, and the CLI's stdin cannot replay a system role. |

## What the CLI is not allowed to add

The transport runs the CLI under a fixed environment: memory, CLAUDE.md, file
mentions, native compaction and titles are off, as are the bundled and policy
skills; the CLI's own refusal fallback is off, so a refusal reaches the client
with its stop details instead of being answered by a hidden model. The
fallback map covers the cyber, bio and frontier_llm flags only — it does not
answer `reasoning_extraction`. A replayed assistant turn loses its thinking
block in the CLI; the relay puts the host's signed block back, so reasoning is
replayed as a thinking block, never as text. A non-streaming answer takes its
content from the turn's stream events when the CLI's whole assistant message
omits the thinking block.

**Risk:** Anthropic's terms may not allow driving its CLI from another client.
Account suspension is possible. Use this lane at your own risk, and
preferably with a secondary account.

Maturity: experimental. Moved here from `llm-rosetta-shim-contrib/providers/claude` and `llm-rosetta-plugins-contrib/plugins/claude-cli`.
