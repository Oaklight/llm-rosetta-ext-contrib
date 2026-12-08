# claude

Anthropic Claude through the vendor's own CLI. One shim, one transport:

| Provides | What it is |
|---|---|
| `claude--messages` | The official Claude Code CLI as a model client, through a loopback relay (`claude_cli` transport) |

The lane leaves the credential in the CLI's own login store. Sign in on the gateway host with `claude auth login --claudeai`.

The plan windows are read without a model turn: the shim's `quota.local` command sends a `get_usage` control request to the CLI, and `llm/quota.py` decodes its `rate_limits` answer.

**Risk:** Anthropic's terms may not allow driving its CLI from another client.
Account suspension is possible. Use this lane at your own risk, and
preferably with a secondary account.

Maturity: experimental. Moved here from `llm-rosetta-shim-contrib/providers/claude` and `llm-rosetta-plugins-contrib/plugins/claude-cli`.

## Status of this copy

- `auth.py` still imports `llm_rosetta_shim_contrib._vendor_cli`, which does not exist in this repo. The helper has to move to core or be vendored here (open item in the repo README).
- `tests/test_transport.py` was renamed from the plugin's tests and has not been run here. It needs a core that ships `llm_rosetta.contracts.transport`.
