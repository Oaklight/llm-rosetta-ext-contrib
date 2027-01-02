# <img src="https://cdn.jsdelivr.net/npm/@lobehub/icons-static-svg@1.104.0/icons/antigravity-color.svg" alt="antigravity: Google Antigravity over ACP logo" height="40"> antigravity: Google Antigravity over ACP

English | [中文](README_zh.md)

Antigravity as a provider for
[llm-rosetta](https://github.com/Oaklight/llm-rosetta), through the vendor's
own `agy` CLI (1.6.x) over ACP.

The extension ships its own `antigravity_acp` transport instead of using the
gateway's built-in `acp` lane. It starts `agy acp --process-per-session` and
speaks the Agent Client Protocol to it, so the Google sign-in, the access
token and the project stay with `agy`. This is deliberately the least
indirect way to use the plan: Google suspends accounts it sees calling Code
Assist outside Antigravity's own client, and driving the vendor's CLI keeps
the request inside the client Google expects. That risk is not removed.

## Install

```bash
pip install "git+https://github.com/Oaklight/llm-rosetta-ext-contrib@main#subdirectory=packages/antigravity"
```

## Requirements

- Python >= 3.10
- `llm-rosetta >= 0.14.0.dev42` (core's extension transport and contract surface)
- `agy` **1.6.0 or newer** on the gateway host. The official installer is
  `curl -fsSL https://antigravity.google/cli/install.sh | bash`; an older
  release is refused at handshake with a message naming `agy update`.

## Sign in

Run `agy` once in a terminal on the gateway host and complete the Google
sign-in, or use the admin panel's **Sign in** button. Both drive
`agy acp --login` with the lane's profile (`--gemini-dir <acp_home>`), so the
login lands in the lane's persistent profile. The panel shows the URL and
writes the pasted code back.

`acp_home` is the lane's persistent profile: `<data_dir>/lanes/<provider>` by
default. Each lane is credential-isolated: the transport, the admin sign-in
and the quota command start `agy` with `HOME`, `XDG_CONFIG_HOME`,
`XDG_STATE_HOME`, `XDG_DATA_HOME`, `XDG_CACHE_HOME` and `GEMINI_HOME` under
that home, plus `SSH_CONNECTION` and `AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1`,
so `agy` stores the Google sign-in in the lane's own token file
(`<home>/antigravity-cli/antigravity-oauth-token[-unified]`) instead of the
host-wide keyring. Two provider entries on one machine therefore hold two
independent accounts, and the host `agy` login is neither read nor modified.
The panel reads the account address and token expiry from that file and never
returns the token itself.

The token file stays in the persistent profile, so mounting `server.data_dir`
on a volume reuses the login after a restart or image upgrade. The panel also
records a non-secret marker `<acp_home>/.llm-rosetta-login.json` when the CLI
reports success but no token file is readable yet.

**Sign out** removes the lane's token files and marker. It leaves the host
keyring and every other lane untouched, and it does not revoke the Google
grant upstream.

### Switch or share a profile

Set `transport_options.home` on the provider entry to an absolute path; the
transport's `--gemini-dir`, workspace, admin sign-in and quota command use
that directory. The default expands the gateway's `{lane_home}`:

```jsonc
{
  "providers": {
    "antigravity": {
      "type": "antigravity--acp",
      "transport_options": { "home": "/srv/llm-rosetta/agy-work" }
    }
  }
}
```

To switch accounts, add a second provider entry with another `home`, and sign
in there from the admin panel. Because every lane keeps its token in its own
home, the two accounts never collide. `transport_options.harden: false`
disables the gateway-owned profile and with it the isolation; only use it with
an explicit `--gemini-dir` and your own environment.

To run another `agy` build, point `transport_options.argv` at it; the profile
stays in `home`:

```jsonc
{
  "providers": {
    "antigravity": {
      "type": "antigravity--acp",
      "transport_options": {
        "home": "/srv/llm-rosetta/agy-work",
        "argv": ["/opt/agy-1.6/bin/agy", "acp"]
      }
    }
  }
}
```

`transport_options.harden` (default `true`) adds
`--dangerously-skip-permissions=false`, `--process-per-session`,
`--disable-telemetry`, `--include-default-customizations=false` and
`--gemini-dir <home>`, removes any operator `--agent`, and writes the
hardened profile. `--disable-telemetry` stops agy's Clearcut event reporting,
and `--include-default-customizations=false` skips loading agy's bundled
customizations; auth, model listing and quota still talk to Google as
required. The transport also sets `AGY_CLI_DISABLE_AUTO_UPDATE=true` so a
pinned CLI does not overwrite itself or run background update checks.

### Admission, timing and optional traffic

Each transport instance shares one resource-aware admission controller across
its providers. While a turn waits it is bounded by a per-provider FIFO queue
and a transport-wide cap; requests with the same conversation prefix serialize
per provider. Saturated lanes answer `503 local_capacity` with `Retry-After`.
The elastic target samples cgroup v2 CPU/memory and PSI and grows or shrinks
only future grants; existing turns are never killed. Options (all optional
under `transport_options`):

| Option | Default | What it does |
|---|---|---|
| `elastic` | `true` | Let local CPU/memory pressure set the shared turn target |
| `processes` | `null` | Hard per-provider concurrent turn cap; `null` uses the elastic target |
| `max_pending` | `8` | Turns that may wait for a slot on this provider (`0` refuses) |
| `global_max_pending` | `64` | Waiting turns across the whole transport (`0` disables) |
| `global_processes` | `0` | Hard transport-wide concurrent turn cap (`0` = none) |
| `queue_timeout` | `null` | Fixed queue wait in seconds; `null` uses the host deadline and disconnect check |

Every turn reports bounded stage timings (`queue_ms`, `spawn_ms`,
`session_new_ms`, `model_switch_ms`, `first_event_ms`, `total_ms`) in the
request profile (`antigravity_acp_timing`) and the transport exposes
`capacity_snapshot()` for `/admin/api/capacity` and `/health`. Hardened turns
also default `AGY_CLI_MODEL_API_MAX_RETRIES=0` so one host request cannot turn
into a silent retry storm while holding a session worker and an admission
slot; set the env var explicitly to override.


## Configure a provider

```jsonc
{
  "providers": {
    "antigravity": {
      "type": "antigravity--acp"
    }
  },
  "models": {
    "gemini-3.1-pro": { "provider": "antigravity" }
  }
}
```

Model ids come from the ACP session: the `model` config option's values and
`models.availableModels`. `agy` decides which models it offers a client, so
the list follows what the session advertises. Switching models mid-session
uses `session/set_config_option` (or `session/set_model`); a request naming a
model the session does not offer keeps the model the session reports rather
than misattributing the answer.

## Tool policy

`agy` approves its own tools by default, which would hand the gateway host to
every client of the gateway. agy 1.5.17 and later bill a custom `--agent`
conversation at roughly four times the plan's quota, so the lane runs agy's
**default agent** and fences its built-in tools instead:

- a `PreToolUse` hook that permits only the gateway's loopback MCP server;
- `toolPermission: strict` with `permissions.allow: ["mcp(*)"]` in the
  gateway-owned profile;
- `_meta.antigravity.disabledTools` plus `eagerMcpServers` on `session/new`;
- the client's permission gate (only declared bridged MCP tools are allowed)
  and a built-in-tool frame guard that stops the turn with HTTP 502.

Every built-in tool permission request is refused, and a turn in which `agy`
starts a built-in tool is stopped.

**Client tools** — tools declared by the API request — are served to `agy`
from a loopback HTTP MCP endpoint named `llm_rosetta_tools` in `session/new`.
`agy` lists them eagerly (`_meta: {"antigravity/alwaysLoad": true}`); a call
suspends the turn and is answered when the next API request carries the tool
result, continuing the same agy session.

## Allowance

`agy acp` turns carry only token counts, so the Quota card is filled by the
vendor CLI itself. The shim declares `quota.local`:

```
agy --gemini_dir <lane_home> usage --output-format json
```

`{lane_home}` expands to the lane's profile directory. The command runs with
the same isolated `HOME`/`SSH_CONNECTION`/token-storage environment as the
turn, so it reads that lane's token file only. The probe decodes the
same `{"status": "SUCCESS", "command": {"name": "usage", "data": {"groups":
[...]}}}` envelope. If `transport_options.home` names a custom profile,
override `quota.local.argv` on the provider entry with the same path.

## Verification status

Maturity: **beta**. Covered by tests against a fake `agy` ACP agent (turn
flow, model listing, tool suspend/resume, built-in tool abort, old-version
refusal, profile files, permission matching, admission/queue and timing).

Live verification on 2027-01-02 against `agy` 1.6.2 on Linux (gateway
0.14.5.dev1, extension loaded from its wheel):

- `/v1/models` returned the account's 6 configured models (Gemini Hydrogen /
  Helium families); `agy models` advertised 8.
- `GET /admin/api/config/providers/antigravity/quota` returned `status=ok`
  with the `7 days` and `5 hours` windows; the admin provider card rendered
  both quota bars.
- Non-streaming and streaming `gemini-4-hydrogen-low` requests completed;
  streaming emitted content, `finish_reason=stop`, usage and `[DONE]`.
- A tool-calling request returned a bridged MCP `tool_calls` result
  (`add(2,3)`), and a built-in-tool request was refused.
- Credential isolation ran agy with `AGY_CLI_FORCE_FILE_TOKEN_STORAGE` and a
  lane-local token file; the host keyring was not read or modified.
- `/admin/api/capacity` exposed the `antigravity_acp` snapshot with
  `admitted`/`released` counters and stage timings.
- Hardened spawns passed `--disable-telemetry` and
  `--include-default-customizations=false`; the worker log showed only the
  required Google endpoints.

## Limitations

- `transport_options.harden: false` turns the gateway-owned profile off for a
  custom `agy` command; the command then runs as written and can re-enable
  host tools, at the operator's own risk.
- A single prompt above agy's 128 KiB limit is not split yet; very long
  histories are sent whole.
- ACP turns carry no sampling parameters; those settings are reported as
  dropped conversion warnings.
- Google may suspend an account used outside Antigravity's own client. Use this
  lane at your own risk, and preferably with a secondary account.
