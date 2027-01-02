"""The agy 1.6.x lane profile and command line.

The lane drives the official Antigravity CLI (``agy`` 1.6.x) over ACP.  The
CLI is an upstream model endpoint, not a host tool runner: the request's own
tools are bridged over a loopback MCP server, and the CLI's built-in tools
must never run on the gateway host.

agy 1.5.17 and later bill a custom ``--agent`` conversation at roughly four
times the plan's quota, so the lane runs agy's default agent.  Built-in tools
are fenced by three layers instead:

* a gateway-owned ``--gemini-dir`` profile whose ``settings.json`` sets
  ``toolPermission: strict`` and ``permissions.allow: ["mcp(*)"]``;
* a ``PreToolUse`` hook that allows only the gateway's MCP server;
* ACP ``_meta.antigravity.disabledTools`` plus the client-side permission
  gate and built-in-tool guard in :mod:`.transport`.

The profile also carries an ``AGENTS.md`` in the lane's workspace telling the
model to answer in text and use only the declared MCP tools.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import sys
from pathlib import Path
from typing import Any, Mapping

#: The oldest agy release this lane supports.
MIN_AGY_VERSION = (1, 6, 0)
MIN_AGY_TEXT = "1.6.0"

#: The default executable and subcommand.  The shim's install-cli links the
#: unified CLI binary ``antigravity`` as ``agy``.
DEFAULT_ARGV: tuple[str, ...] = ("agy", "acp")

#: The name the gateway gives its loopback MCP endpoint.
MCP_SERVER_NAME = "llm_rosetta_tools"

#: agy's built-in tool names, passed to ``_meta.antigravity.disabledTools``.
#: Measured by the community ACP bridges; agy 1.6.x treats the list as a
#: deny hint, and the permission gate and built-in-tool guard stay the
#: fail-closed backstop.
NATIVE_TOOLS: tuple[str, ...] = (
    "view_file",
    "view_file_outline",
    "view_code_item",
    "multimodal_view_file",
    "list_dir",
    "list_directory",
    "find_by_name",
    "grep_search",
    "code_search",
    "codebase_search",
    "write_to_file",
    "write_file",
    "edit_file",
    "replace_file_content",
    "multi_edit",
    "delete_directory",
    "run_command",
    "read_terminal",
    "read_url_content",
    "read_url",
    "search_web",
    "read_browser_page",
    "fetch_media",
    "generate_image",
    "execute_notebook",
    "invoke_subagent",
    "manage_subagents",
    "manage_task",
    "run_workflow",
    "skill_search",
    "trajectory_search",
    "list_resources",
    "read_resource",
    "read_file",
    "send_message",
    "schedule",
    "define_subagent",
    "swarm",
    "ask_question",
    "browser_get_dom",
    "browser_get_network_request",
    "browser_list_network_requests",
    "capture_browser_console_logs",
    "capture_browser_screenshot",
    "list_browser_pages",
    "command_status",
    "search_in_file",
    "view_content_chunk",
    "read_board",
    "manage_inbox",
    "notify_user",
    "list_permissions",
    "list_plugin_accounts",
    "search_marketplace",
    "swarm_wait",
)

#: Built-in slash commands agy expands anywhere in a prompt (measured on
#: 1.6.4).  A zero-width space after the slash keeps the model understanding
#: the text while stopping the server-side expansion.
BUILTIN_SLASH_COMMANDS: frozenset[str] = frozenset(
    {
        "goal",
        "compact",
        "schedule",
        "browser",
        "plan",
        "grill-me",
        "teamwork",
        "learn",
        "boost",
        "agy-customizations",
        "antigravity-guide",
        "run-workflow",
        "swarm",
        "usage",
    }
)

#: agy starts its MCP tool server once per process and waits up to 15 s for
#: it; eager loading keeps every declared tool in the model's function list.
MCP_MAX_OUTPUT_BYTES = 256 * 1024

_SETTINGS_PATH = ("antigravity-cli", "settings.json")
_HOOKS_PATH = ("config", "hooks.json")
_HOOK_SCRIPT_PATH = ("config", "hooks", "allow_client_tools.py")
_WORKSPACE_DIR = "workspace"

_PERMISSION_FLAG = "--dangerously-skip-permissions=false"
_TELEMETRY_FLAG = "--disable-telemetry"
_DEFAULT_CUSTOMIZATIONS_FLAG = "--include-default-customizations=false"
#: A non-empty SSH_CONNECTION makes agy keep its sign-in in the profile's
#: token file instead of the host-wide keyring (measured on agy 1.6.2).
_ISOLATED_SSH_CONNECTION = "127.0.0.1 0 127.0.0.1 0"
_GEMINI_FLAGS = ("--gemini-dir", "--gemini_dir")
_AGENT_FLAGS = ("--agent",)
_AGY_NAMES = ("agy", "agy.real", "agy.exe", "antigravity", "antigravity.exe")

_MCP_READERS = ("list_resources", "read_resource", "list_prompts", "get_prompt")
_DENY_REASON = "agent tools are disabled by the gateway"

_HOOK_SCRIPT_TEMPLATE = '''"""Allow the gateway's bridged MCP tools; deny every host tool."""

import json
import sys

SERVER = __SERVER__
PREFIX = "mcp_" + SERVER + "_"
READERS = __READERS__
DENY = __DENY__


def main() -> None:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        print(json.dumps({"decision": "deny", "reason": "unreadable hook input"}))
        return
    tool = payload.get("toolCall") or {}
    name = tool.get("name") or ""
    args = tool.get("args") or {}
    if name.startswith(PREFIX) and len(name) > len(PREFIX):
        print(json.dumps({"decision": "allow"}))
        return
    server = args.get("ServerName") or args.get("serverName") or ""
    declared = args.get("ToolName") or args.get("toolName") or ""
    if name == "call_mcp_tool" and server == SERVER and declared:
        print(json.dumps({"decision": "allow"}))
        return
    if name in READERS and server == SERVER:
        print(json.dumps({"decision": "allow"}))
        return
    print(json.dumps({"decision": "deny", "reason": DENY}))


if __name__ == "__main__":
    main()
'''

_AGENTS_MD = f"""# Gateway model lane

You are answering an API request.  Answer in text.

The client declares its tools through the MCP server named
`{MCP_SERVER_NAME}`; use only those tools when the request calls for one.
Your built-in file, shell, web, task and browser tools are disabled by host
policy: attempting one aborts the turn.
"""


class OptionsError(ValueError):
    """A ``transport_options`` value the antigravity lane cannot use."""


def _without_flags(argv: list[str], names: tuple[str, ...]) -> list[str]:
    """Drop ``--flag value`` and ``--flag=value`` forms from *argv*."""
    out: list[str] = []
    skip = False
    for arg in argv:
        if skip:
            skip = False
            continue
        if arg in names:
            skip = True
            continue
        if any(arg.startswith(name + "=") for name in names):
            continue
        out.append(arg)
    return out


def _expand_placeholders(value: str, home: str) -> str:
    """Expand ``{lane_home}`` and its aliases in an environment value."""
    for token in ("{lane_home}", "{lane_state_dir}", "{acp_home}", "{acp_state_dir}"):
        value = value.replace(token, home)
    return value


def flag_values(argv: list[str], names: tuple[str, ...]) -> list[str]:
    """Every value of the ``--flag value`` / ``--flag=value`` forms in *argv*."""
    values: list[str] = []
    index = 0
    while index < len(argv):
        arg = argv[index]
        for name in names:
            if arg == name:
                values.append(argv[index + 1] if index + 1 < len(argv) else "")
                index += 2
                break
            if arg.startswith(name + "="):
                values.append(arg.split("=", 1)[1])
                index += 1
                break
        else:
            index += 1
    return values


def is_agy(argv: list[str] | tuple[str, ...]) -> bool:
    """Whether *argv* names the Antigravity CLI."""
    return bool(argv) and Path(argv[0]).name in _AGY_NAMES


def parse_argv(value: Any, name: str) -> tuple[str, ...]:
    """Validate one command vector from the shim or provider entry."""
    if (
        not isinstance(value, (list, tuple))
        or not value
        or not all(isinstance(part, str) and part for part in value)
    ):
        raise OptionsError(f"{name} must be a non-empty list of strings, got {value!r}")
    return tuple(value)


def _home_of(provider_info: Any, options: Mapping[str, Any]) -> str:
    home = options.get("home")
    if home is None:
        home = getattr(provider_info, "acp_state_dir", None)
    if not isinstance(home, str) or not home.strip():
        raise OptionsError(
            "the antigravity lane needs a profile directory; set transport_options.home "
            "to '{lane_home}' or configure lane.home"
        )
    return os.path.abspath(os.path.expanduser(home))


def _optional_positive_int(value: Any, name: str) -> int | None:
    """A positive integer option, or ``None`` when it is unset."""
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise OptionsError(f"{name} must be a positive integer or null, got {value!r}")
    return value


def _non_negative_int(value: Any, name: str) -> int:
    """A non-negative integer option."""
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise OptionsError(f"{name} must be a non-negative integer, got {value!r}")
    return value


def parse_options(provider_info: Any) -> dict[str, Any]:
    """Return the validated lane options, with the profile path resolved.

    Keys:
        argv: The Antigravity CLI command (default ``agy acp``).
        args: Extra arguments appended before the lane's own flags.
        home: The persistent profile (``--gemini-dir``) and workspace.
        harden: Whether to enforce the gateway-owned profile and flags.
        env: Extra environment variables for the agent process.
        cwd: Workspace directory; defaults to ``<home>/workspace``.
        elastic: Whether local CPU/memory signals set a shared turn target.
        processes: Optional hard per-provider turn cap; ``None`` leaves the
            shared elastic target.
        max_pending: Turns that may wait for a slot on this provider.
        global_max_pending: Turns that may wait across the whole transport.
        global_processes: Optional hard transport-wide turn cap (0 = none).
        queue_timeout: Optional fixed queue wait in seconds; ``None`` uses the
            host deadline, cancellation and disconnect polling.
    """
    raw = getattr(provider_info, "transport_options", None) or {}
    if not isinstance(raw, Mapping):
        raise OptionsError(f"transport_options must be an object, got {raw!r}")
    known = {
        "argv",
        "args",
        "home",
        "harden",
        "env",
        "cwd",
        "elastic",
        "processes",
        "max_pending",
        "global_max_pending",
        "global_processes",
        "queue_timeout",
    }
    unknown = sorted(set(raw) - known)
    if unknown:
        raise OptionsError(
            f"unknown antigravity transport option(s): {', '.join(unknown)}"
        )
    declared = raw.get("argv")
    if declared is None:
        declared = getattr(provider_info, "acp_argv", None)
    argv = parse_argv(declared, "argv") if declared is not None else DEFAULT_ARGV
    if is_agy(argv) and "acp" not in argv:
        argv = (*argv, "acp")
    args = parse_argv(raw.get("args"), "args") if raw.get("args") else ()
    home = _home_of(provider_info, raw)
    harden = raw.get("harden", True)
    if not isinstance(harden, bool):
        raise OptionsError(f"harden must be true or false, got {harden!r}")
    env_raw = raw.get("env") or {}
    if not isinstance(env_raw, Mapping) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in env_raw.items()
    ):
        raise OptionsError("env must map strings to strings")
    # The shim's acp_env and the provider entry's acp_env are layered by the
    # gateway; the lane's own transport_options.env rides on top.
    env = dict(getattr(provider_info, "acp_env", None) or {})
    env.update({str(k): str(v) for k, v in env_raw.items()})
    env = {key: _expand_placeholders(value, home) for key, value in env.items()}
    elastic = raw.get("elastic", True)
    if not isinstance(elastic, bool):
        raise OptionsError(f"elastic must be a boolean, got {elastic!r}")
    processes = _optional_positive_int(raw.get("processes"), "processes")
    max_pending = _non_negative_int(raw.get("max_pending", 8), "max_pending")
    global_max_pending = _non_negative_int(
        raw.get("global_max_pending", 64), "global_max_pending"
    )
    global_processes = _non_negative_int(
        raw.get("global_processes", 0), "global_processes"
    )
    queue_timeout = raw.get("queue_timeout")
    if queue_timeout is not None:
        if (
            not isinstance(queue_timeout, (int, float))
            or isinstance(queue_timeout, bool)
            or queue_timeout <= 0
        ):
            raise OptionsError(
                f"queue_timeout must be a number > 0 or null, got {queue_timeout!r}"
            )
        queue_timeout = float(queue_timeout)
    cwd_raw = raw.get("cwd")
    if cwd_raw is None:
        cwd = os.path.join(home, _WORKSPACE_DIR)
    elif isinstance(cwd_raw, str) and cwd_raw.strip():
        cwd = os.path.abspath(os.path.expanduser(cwd_raw))
    else:
        raise OptionsError(f"cwd must be a non-empty path, got {cwd_raw!r}")
    return {
        "argv": argv,
        "args": args,
        "home": home,
        "harden": harden,
        "env": env,
        "cwd": cwd,
        "elastic": elastic,
        "processes": processes,
        "max_pending": max_pending,
        "global_max_pending": global_max_pending,
        "global_processes": global_processes,
        "queue_timeout": queue_timeout,
    }


def harden_argv(
    argv: tuple[str, ...], args: tuple[str, ...], home: str, *, harden: bool = True
) -> list[str]:
    """The full command line that starts agy for this lane.

    With hardening on, the command runs agy's default agent (no ``--agent``),
    asks before every tool, keeps one session per process and uses the
    gateway-owned profile directory.
    """
    out = [*argv, *args]
    if not harden:
        return out
    out = _without_flags(out, ("--dangerously-skip-permissions",))
    out = _without_flags(out, _AGENT_FLAGS)
    out.append(_PERMISSION_FLAG)
    if "--process-per-session" not in out:
        out.append("--process-per-session")
    if _TELEMETRY_FLAG not in out and "--disable_telemetry" not in out:
        out.append(_TELEMETRY_FLAG)
    if "--include-default-customizations" not in out and not any(
        arg.startswith("--include-default-customizations=") for arg in out
    ):
        out.append(_DEFAULT_CUSTOMIZATIONS_FLAG)
    out = _without_flags(out, _GEMINI_FLAGS)
    out += ["--gemini-dir", home]
    return out


def isolation_env(home: str, env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Apply the lane's credential isolation to a child environment.

    Each lane gets its own HOME, XDG roots and ``--gemini-dir``, and a
    non-empty ``SSH_CONNECTION`` makes agy store the Google sign-in in that
    profile's token file instead of the host-wide keyring.  Two lanes of the
    same installation therefore never share an account, and signing out one
    lane leaves the other intact.  ``AGY_CLI_FORCE_FILE_TOKEN_STORAGE`` is
    the macOS equivalent (the login Keychain would otherwise be shared).
    """
    out = dict(env or {})
    root = os.path.abspath(os.path.expanduser(home))
    out["HOME"] = root
    out["GEMINI_HOME"] = os.path.join(root, ".gemini")
    out["XDG_CONFIG_HOME"] = os.path.join(root, ".config")
    out["XDG_STATE_HOME"] = os.path.join(root, ".local", "state")
    out["XDG_DATA_HOME"] = os.path.join(root, ".local", "share")
    out["XDG_CACHE_HOME"] = os.path.join(root, ".cache")
    out["SSH_CONNECTION"] = _ISOLATED_SSH_CONNECTION
    out["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] = "1"
    out["AGY_CLI_DISABLE_AUTO_UPDATE"] = "true"
    if os.name == "nt":
        out["USERPROFILE"] = root
        drive, tail = os.path.splitdrive(root)
        if (
            len(drive) == 2
            and drive[1] == ":"
            and drive[0].isascii()
            and drive[0].isalpha()
        ):
            out["HOMEDRIVE"] = drive
            out["HOMEPATH"] = tail or "\\"
    return out


def parse_version(text: Any) -> tuple[int, int, int] | None:
    """Parse ``agy --version`` / ``agentInfo.version`` into a tuple."""
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", str(text or ""))
    if not match:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def version_problem(reported: Any) -> str | None:
    """Return why *reported* is too old for this lane, or ``None``."""
    parsed = parse_version(reported)
    if parsed is None:
        return None
    if parsed < MIN_AGY_VERSION:
        return (
            f"agy {reported} is older than {MIN_AGY_TEXT}, the oldest release this "
            "lane supports. Run `agy update` or `agy --version` to check."
        )
    return None


def neutralise_slash_commands(text: str, extra: frozenset[str] = frozenset()) -> str:
    """Stop agy expanding built-in slash commands in prompt text.

    URLs, paths and punctuation-bounded slash tokens are left untouched: only
    a token that is a known agy command after whitespace or at the start is
    neutralised with a zero-width space after the slash.
    """
    commands = BUILTIN_SLASH_COMMANDS | extra
    if "/" not in text:
        return text

    def repl(match: re.Match[str]) -> str:
        prefix, command = match.group(1), match.group(2)
        if command not in commands:
            return match.group(0)
        return f"{prefix}/\u200b{command}"

    return re.sub(r"(^|\s)/([A-Za-z0-9_-]+)", repl, text)


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(text, encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:  # pragma: no cover - filesystems without chmod
        pass
    os.replace(tmp, path)


def _settings_text(existing: str | None) -> str:
    document: dict[str, Any] = {}
    if existing is not None:
        try:
            loaded = json.loads(existing)
            if isinstance(loaded, dict):
                document = loaded
        except ValueError:
            document = {}
    document["toolPermission"] = "strict"
    permissions = document.get("permissions")
    if not isinstance(permissions, dict):
        permissions = {}
    allow = permissions.get("allow")
    if not isinstance(allow, list):
        allow = []
    if "mcp(*)" not in allow:
        allow.append("mcp(*)")
    permissions["allow"] = allow
    document["permissions"] = permissions
    return json.dumps(document, indent=2, sort_keys=True) + "\n"


def _hook_script_text() -> str:
    return (
        _HOOK_SCRIPT_TEMPLATE.replace("__SERVER__", repr(MCP_SERVER_NAME))
        .replace("__READERS__", repr(_MCP_READERS))
        .replace("__DENY__", repr(_DENY_REASON))
    )


def _hooks_document(command: str) -> dict[str, Any]:
    return {
        "gateway-client-tools": {
            "PreToolUse": [
                {
                    "matcher": "*",
                    "hooks": [{"type": "command", "command": command, "timeout": 10}],
                }
            ]
        }
    }


def ensure_profile(home: str, workspace: str) -> None:
    """Write (or re-assert) the hardened profile and workspace files.

    Idempotent: files are rewritten only when their content differs.
    """
    root = Path(home)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(root, 0o700)
    except OSError:  # pragma: no cover
        pass

    settings = root.joinpath(*_SETTINGS_PATH)
    existing = _read(settings)
    want_settings = _settings_text(existing)
    if existing != want_settings:
        _write_atomic(settings, want_settings)

    hook_script = root.joinpath(*_HOOK_SCRIPT_PATH)
    hook_command = f"{shlex.quote(sys.executable)} {shlex.quote(str(hook_script))}"
    for parts, want in (
        (_HOOK_SCRIPT_PATH, _hook_script_text()),
        (_HOOKS_PATH, json.dumps(_hooks_document(hook_command), indent=2) + "\n"),
    ):
        path = root.joinpath(*parts)
        if _read(path) != want:
            _write_atomic(path, want)

    work = Path(workspace)
    work.mkdir(parents=True, exist_ok=True, mode=0o700)
    agents = work / "AGENTS.md"
    if _read(agents) != _AGENTS_MD:
        _write_atomic(agents, _AGENTS_MD)


def session_meta(tool_server: bool) -> dict[str, Any]:
    """The ``_meta`` attached to ``session/new`` and ``session/resume``."""
    antigravity: dict[str, Any] = {
        "disabledTools": list(NATIVE_TOOLS),
        "mcpMaxOutputBytes": MCP_MAX_OUTPUT_BYTES,
    }
    if tool_server:
        antigravity["eagerMcpServers"] = [MCP_SERVER_NAME]
    return {"antigravity": antigravity}
