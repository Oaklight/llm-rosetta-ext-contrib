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

## CLI version and optional traffic

New external-CLI installs are pinned to **2.1.356** by `plugin.yaml`; the
minimum remains **2.1.299** because the lane still supports that version.
The pin is verified by an isolated real canary on 2026-12-23: School succeeded
with `claude-haiku-5-5`, `claude-sonnet-5-5`, `claude-opus-5-5`,
`claude-sonnet-5-6`, and `claude-opus-5-6`. Personal returned its account's
weekly usage-limit 429 before inference, so this is not evidence of Personal
availability or of a latency improvement.

Changing the manifest does **not** upgrade an existing CLI by itself. To install or upgrade the managed external program explicitly, run:

```bash
llm-rosetta ext install-cli claude
llm-rosetta ext doctor claude
```

The installer replaces its older pinned npm directory and updates the managed entry links. It does not replace a global npm installation or change the current shell's `PATH`; a bare `claude --version` can therefore still report an older global binary. Use `ext doctor` or the explicit managed `<tools>/bin/claude --version` path to verify the managed installation.

Core 0.14.3 and later compare the found version with the pin and offer **Upgrade** for a compatible older installation, so 2.1.299 with minimum 2.1.299 and pin 2.1.356 gets that action. Older core releases offered the command only when the minimum check failed; the explicit command above works on either version. The gateway upgrade UI is implemented separately and is not changed by this extension PR.

Inference child processes default `DISABLE_TELEMETRY=1` and
`DISABLE_AUTOUPDATER=1`. These flags are limited to optional telemetry and
self-update traffic. They do not disable the CLI's OAuth login or quota
`get_usage` probe. Catalogue/model-discovery turns do not receive these new
defaults; they retain the caller's environment and any explicit provider
overrides. Provider `transport_options.env` can override either value on any
turn. The broader `NONESSENTIAL_TRAFFIC` and
`CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC` switches are not forced because
they can also suppress plugin and catalogue traffic. The quota command keeps
its existing environment and login behavior.

## Lane options

`transport_options` is read and validated by the transport; a provider entry
may override any key. The shim documents each option beside its default:

| Option | What it does |
|---|---|
| `argv` | The CLI command (default `claude`). A provider may point at another install. |
| `args` | Extra CLI arguments; the shim loads the lane's own `--setting-sources user`. |
| `env`, `env_unset` | Environment overrides and removals. The shim removes the gateway process's Anthropic billing variables. |
| `upstream` | Send the turn through an organization gateway instead of Anthropic's API. |
| `elastic` | Automatic shared CPU/memory admission (default `true`). Set `false` to restore fixed-cap behavior. |
| `processes` | Optional hard per-provider process cap. `null` (the default) leaves the shared elastic target; a number is always a hard cap. With `elastic: false`, `null` means 1. |
| `max_pending` | Turns that may wait for a process or same-conversation slot on this provider (default 8; `0` refuses immediately). |
| `global_max_pending` | Hard ceiling on waiting turns across every provider on this transport (default 64; `0` disables). |
| `global_processes` | Optional hard process cap across every provider on this transport; the strictest positive value wins (`0`, the default, adds no fixed cap beyond the elastic target). |
| `queue_timeout` | Optional fixed queue wait in seconds. `null` (the default) uses the host deadline, caller cancellation, and disconnect polling instead of an arbitrary 10-second timeout. A saturated lane answers 503 `local_capacity` with `Retry-After`. |
| `fallbacks` | Model ids the API may answer from when the requested model refuses (Anthropic's server-side-fallback beta). Empty by default. |
| `system_prompt` | `system_reminder` (default) keeps the CLI's prompt and prepends the host's system text to the first user turn as a `<system-reminder>`; `default_system` appends it after the CLI's prompt with `--append-system-prompt-file`. No mode replaces the CLI's prompt, and the CLI's stdin cannot replay a system role. |

## Elastic admission and verification

Automatic mode keeps one process budget across all providers on one
`ClaudeCliTransport` instance. It reads the nearest finite cgroup v2 CPU quota
and memory limit, current usage at that same level, PSI pressure, and host
fallbacks. Separate gateway processes and separately constructed transports do
not share this budget; an operator needing a host-wide guarantee must set an
external cgroup limit or another supervisor.

The controller starts at one process and a conservative 256 MiB estimate. It
uses process-tree RSS high-water samples during active turns, decays that
estimate while idle, allows at most one additional process per two-second
sample under queue pressure, halves the target at high pressure, and holds in
the middle band. Lowering the target never kills active requests. Explicit
`processes`, `global_processes`, constructor/environment caps, and
`elastic: false` remain operator overrides.

The bounded queue preserves per-provider FIFO order and round-robins eligible
providers under the shared target. Turns with the same derived conversation ID
serialize per provider; different conversations can run concurrently. This
lane still starts one fresh CLI process per turn with
`--no-session-persistence`; it does not introduce a reusable process pool.
Stable session IDs continue to provide cache affinity.

Upstream 429/503/529 responses and their backoff remain on the gateway's
existing upstream refusal path. They do not reduce the local resource target
or get relabeled as `local_capacity`.

Verification on 2026-12-24:

- 295 package tests passed, covering simulated cgroup v2 trees, AIMD and
  hysteresis, queue fairness, cancellation, deadlines, multiple providers,
  same-session serialization, fixed overrides, and cleanup.
- A loopback mock upstream observed two distinct conversations in flight at
  once. An upstream 429 remained `rate_limit_error` and did not change the
  local target.
- Real CLI 2.1.352 startup probe: two isolated empty-profile processes stayed
  alive for four seconds without input frames or model calls and measured
  117,528 kB and 117,328 kB RSS (mean 114.68 MiB). This is startup RSS, not
  peak inference memory or PSS; shared pages can make RSS overstate unique
  incremental memory.
- `lambda10` was not verified on 2026-12-24: `smctl` was unavailable and no
  SSH alias was configured.

Verification on 2026-12-25 (tempest):

- 296 package tests passed on Python 3.10.22 and 3.14.10; 46 repository tests
  passed on Python 3.10. `ext check`, wheel loading, layout/README checks, and
  an isolated index install of 0.6.5 passed.
- SSH access to `lambda10` succeeded. The real `read_resources()` probe returned
  `affinity+meminfo` (48 CPUs, a 270,084,771,840-byte memory limit, and zero
  CPU/memory pressure). The session cgroup exposed no finite `cpu.max` or
  `memory.max`, so cgroup-quota admission was not exercised there.
- No credentials were created or used, no production configuration was changed,
  and no live model request was made. Live inference and finite-cgroup
  deployment validation remain pending.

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
