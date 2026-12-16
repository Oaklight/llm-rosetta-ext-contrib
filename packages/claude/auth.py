"""Sign in to Claude through the Claude Code CLI.

The ``claude--messages`` lane is keyless and runs the official Claude Code
CLI directly.  Claude Code authenticates from its own store: ``~/.claude`` by
default, or ``$CLAUDE_CONFIG_DIR`` when the provider sets one.  A Pro/Max
subscription is written there by ``claude auth login --claudeai``;
``--console`` signs in for API billing instead.

So this exchange is **vendor-managed**: it declares ``vendor_managed = True``,
which keeps the lane keyless and tells the gateway never to mint or seed a
token.  What it implements is the admin sign-in surface — start the CLI,
return the URL it prints, write the pasted code back, then report the CLI's
own ``auth status``.  The gateway sees no token and stores no record.

The executable is the one the lane runs.  ``transport_options.argv`` names it;
``CLAUDE_CODE_EXECUTABLE`` (in ``acp_env`` or ``transport_options.env``)
overrides it for operators who run a different build; otherwise ``claude`` on
the gateway's ``PATH`` is the last resort.  Without any of them the panel
reports which install to add.
"""

from __future__ import annotations

import json
import shutil
import sys
import threading
import time
from pathlib import Path
from typing import Any

from llm_rosetta.contracts.auth import (
    AuthContext,
    AuthExchangeError,
    BaseAuthExchange,
)

from llm_rosetta.contracts.cli_login import (
    CliLoginError,
    begin_cli_login,
    cancel_cli_login,
    complete_cli_login,
    run_capture,
    subprocess_env,
)

#: The CLI's own status is cheap but spawning it twice for one panel render is
#: still wasteful; a short cache keeps the two calls consistent as well.
STATUS_TTL = 2.0
_STATUS_LOCK = threading.Lock()
_STATUS_CACHE: dict[str, tuple[float, dict[str, Any] | None]] = {}

#: Variables the gateway's own environment may carry that outrank the stored
#: Claude Code login.  ``ANTHROPIC_API_KEY`` switches the CLI to API billing,
#: ``ANTHROPIC_BASE_URL`` points it at another host, and the model names change
#: what it asks for; a cloud selector (``CLAUDE_CODE_USE_BEDROCK`` and its
#: siblings) moves the request to another provider entirely.  Any of them
#: would make the panel's sign-in report a different account from the one the
#: agent uses.  The shim's ``transport_options.env_unset`` and the quota
#: command's ``unset`` line declare the same names.
CLAUDE_ENV_UNSET: tuple[str, ...] = (
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_MODEL",
    "ANTHROPIC_SMALL_FAST_MODEL",
    "ANTHROPIC_DEFAULT_OPUS_MODEL",
    "ANTHROPIC_DEFAULT_SONNET_MODEL",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL",
    "ANTHROPIC_CUSTOM_HEADERS",
    "CLAUDE_CODE_USE_BEDROCK",
    "CLAUDE_CODE_USE_VERTEX",
    "CLAUDE_CODE_USE_FOUNDRY",
    "CLAUDE_CODE_USE_ANTHROPIC_AWS",
    "CLAUDE_CODE_USE_ANTHROPIC_GOOGLE_CLOUD",
    "CLAUDE_CODE_USE_MANTLE",
    "CLAUDE_CODE_USE_GATEWAY",
)


def _transport_options(ctx: AuthContext) -> dict[str, Any]:
    """The lane's effective ``transport_options``, or an empty mapping."""
    raw = (ctx.config or {}).get("transport_options")
    return raw if isinstance(raw, dict) else {}


def _acp_env(ctx: AuthContext) -> dict[str, str]:
    """The lane's environment: ``acp_env``, then ``transport_options.env``.

    This shim declares its variables in ``transport_options.env``, which wins;
    the merged map also serves a provider that sets ``acp_env``.
    """
    merged: dict[str, str] = {}
    for raw in ((ctx.config or {}).get("acp_env"), _transport_options(ctx).get("env")):
        if isinstance(raw, dict):
            merged.update({str(k): str(v) for k, v in raw.items()})
    return merged


def _cli_env(ctx: AuthContext) -> dict[str, str]:
    """The sign-in CLI's environment, matching what the lane's turns receive."""
    return subprocess_env(_acp_env(ctx), CLAUDE_ENV_UNSET)


def _executable(ctx: AuthContext) -> str:
    """The Claude Code binary to drive, or a clear operator-facing error.

    ``transport_options.argv`` names the binary the lane runs;
    ``CLAUDE_CODE_EXECUTABLE`` overrides it.  The sign-in must drive that
    binary, or the panel writes a profile the lane never reads.
    """
    custom = _acp_env(ctx).get("CLAUDE_CODE_EXECUTABLE")
    if custom:
        return custom
    declared = _declared_command(ctx)
    if declared:
        return declared
    found = shutil.which("claude")
    if found:
        return found
    raise AuthExchangeError(
        "no Claude Code CLI is available for the admin sign-in: `claude` is "
        "not on the gateway's PATH.  Install Claude Code, or set "
        "CLAUDE_CODE_EXECUTABLE in this provider's transport_options.env"
    )


def _declared_command(ctx: AuthContext) -> str:
    """The lane's command from ``transport_options.argv``, or ``""``.

    The admin sign-in must drive the binary the lane runs, not whichever
    ``claude`` happens to be on the gateway's ``PATH``.
    """
    raw = _transport_options(ctx).get("argv")
    if isinstance(raw, (list, tuple)) and raw and isinstance(raw[0], str):
        return raw[0]
    return ""


def _status_key(ctx: AuthContext) -> str:
    env = _acp_env(ctx)
    return "\x00".join(
        (
            ctx.provider,
            env.get("CLAUDE_CODE_EXECUTABLE", ""),
            _declared_command(ctx),
            env.get("CLAUDE_CONFIG_DIR", ""),
        )
    )


def _status(ctx: AuthContext, *, refresh: bool = False) -> dict[str, Any] | None:
    """``claude auth status --json``, or ``None`` when it cannot be read.

    Never raises: a missing CLI or an unreadable store is an answer the panel
    can render as "needs setup", not a reason to fail the provider.
    """
    key = _status_key(ctx)
    now = time.time()
    if not refresh:
        with _STATUS_LOCK:
            hit = _STATUS_CACHE.get(key)
        if hit is not None and now - hit[0] < STATUS_TTL:
            return hit[1]
    result: dict[str, Any] | None = None
    try:
        executable = _executable(ctx)
    except AuthExchangeError:
        executable = ""
    if executable:
        captured = run_capture(
            [executable, "auth", "status", "--json"],
            env=_cli_env(ctx),
        )
        if captured is not None:
            code, stdout, _ = captured
            if code == 0:
                try:
                    parsed = json.loads(stdout)
                except ValueError:
                    parsed = None
                if isinstance(parsed, dict):
                    result = parsed
    with _STATUS_LOCK:
        _STATUS_CACHE[key] = (now, result)
    return result


def _signed_in(data: dict[str, Any] | None) -> bool:
    return bool(data and data.get("loggedIn"))


def _summary(ctx: AuthContext, data: dict[str, Any]) -> dict[str, Any]:
    """What the panel may show: account, method and profile, never a token."""
    method = str(data.get("authMethod") or "")
    email = data.get("email")
    email = email if isinstance(email, str) and email else ""
    if method == "claude.ai":
        subject = (
            f"{email} (Claude subscription)"
            if email
            else "Claude subscription (claude.ai)"
        )
    elif method in ("api_key", "api_key_helper"):
        subject = (
            f"{email} (Anthropic API billing, {method})"
            if email
            else f"Anthropic API billing ({method})"
        )
    else:
        subject = (
            f"{email} (Claude Code)"
            if email
            else f"Claude Code ({method or 'signed in'})"
        )
    summary: dict[str, Any] = {
        "connected": True,
        "subject": subject,
        "auth_method": method,
    }
    if email:
        # The account an operator recognizes.  It is not a credential; the
        # CLI reports it for exactly this purpose.
        summary["email"] = email
    provider = data.get("apiProvider")
    if isinstance(provider, str) and provider:
        summary["api_provider"] = provider
    config_dir = data.get("configDirectory") or _acp_env(ctx).get("CLAUDE_CONFIG_DIR")
    if isinstance(config_dir, str) and config_dir:
        summary["config_directory"] = config_dir
    return summary


def _ask_for_code(pending: dict[str, Any]) -> str:
    """Show the authorization page and read the pasted code from the terminal.

    The gateway's ``credential --json`` command captures our stdout and stderr,
    so a prompt written there would never reach the operator.  Write to the
    controlling terminal when there is one, and fall back to stdin for a pipe
    or a test.
    """
    url = pending.get("authorization_url")
    label = pending.get("paste_label") or (
        "Paste the code the Claude page shows, or the full callback URL"
    )
    lines: list[str] = []
    if isinstance(url, str) and url:
        lines.append(f"Open this URL to sign in:\n{url}")
    lines.append(str(label))
    prompt = "\n".join(lines) + "\nCode: "
    try:
        tty = open("/dev/tty", "r+", encoding="utf-8", buffering=1)
    except OSError:
        print(prompt, end="", file=sys.stderr, flush=True)
        try:
            return input().strip()
        except EOFError:
            return ""
    with tty:
        tty.write(prompt)
        tty.flush()
        return tty.readline().strip()


class ClaudeCliExchange(BaseAuthExchange):
    """Drive Claude Code's own subscription sign-in from the admin panel."""

    kind = "vendor-cli"
    consumes_key = False
    vendor_managed = True

    def needs_interactive_setup(self, ctx: AuthContext) -> bool:
        """Whether the CLI reports no signed-in account."""
        return not _signed_in(_status(ctx))

    async def credential(self, ctx: AuthContext) -> str:
        """Refuse: the gateway never holds this lane's credential."""
        raise AuthExchangeError(
            "the Claude CLI owns this credential; the gateway never mints it"
        )

    def account_id(self, ctx: AuthContext) -> str | None:
        """The signed-in address, so two entries name different accounts.

        The CLI's status is the only source: the gateway holds no token and
        the adapter's store is opaque.  A missing address stays ``None``
        rather than guessing from the profile path.
        """
        data = _status(ctx) or {}
        email = data.get("email")
        return email if isinstance(email, str) and email else None

    def describe(self, ctx: AuthContext) -> dict[str, Any] | None:
        """Report who is signed in, from the CLI's own status."""
        data = _status(ctx)
        if not _signed_in(data):
            return None
        return _summary(ctx, data or {})

    def login(self, ctx: AuthContext) -> dict[str, Any]:
        """Drive the vendor CLI's sign-in from the terminal, start to finish.

        The gateway's ``credential`` command calls this method for a
        ``vendor_managed`` exchange.  It runs the same browser flow the admin
        panel uses and returns the token-free summary; this lane keeps its
        token in the CLI's own profile, not in a credential record.
        """
        pending = self.begin_login(ctx)
        code = _ask_for_code(pending)
        if not code:
            cancel_cli_login(ctx.provider)
            raise AuthExchangeError("a code or callback URL is required")
        return self.complete_login(ctx, code)

    def begin_login(self, ctx: AuthContext) -> dict[str, Any]:
        """Run ``claude auth login --claudeai`` and return its URL.

        The CLI is given a browser recorder, so it does not open a tab beside
        the one the admin panel shows: the panel's page is the only one the
        operator sees, and its paste box is the only way the flow finishes.
        The recorder also learns the CLI's loopback port, so a pasted callback
        URL can be replayed here instead of typed into the CLI.
        """
        executable = _executable(ctx)
        try:
            return begin_cli_login(
                ctx.provider,
                [executable, "auth", "login", "--claudeai"],
                env=_cli_env(ctx),
                paste_label=(
                    "Paste the code the Claude page shows, or the full callback URL"
                ),
                paste_placeholder="the code shown after signing in",
                browser=True,
            )
        except CliLoginError as exc:
            raise AuthExchangeError(str(exc)) from exc

    def complete_login(self, ctx: AuthContext, callback_url: str) -> dict[str, Any]:
        """Feed the pasted code to the waiting CLI and verify the result."""
        try:
            complete_cli_login(ctx.provider, callback_url)
        except CliLoginError as exc:
            raise AuthExchangeError(str(exc)) from exc
        data = _status(ctx, refresh=True)
        if not _signed_in(data):
            raise AuthExchangeError(
                "the Claude CLI exited but does not report a signed-in account; "
                "run `claude auth status --json` on the gateway host"
            )
        return _summary(ctx, data or {})

    def next_refresh_at(self, ctx: AuthContext) -> float | None:
        """When the stored Claude OAuth token expires (seconds since epoch)."""
        # The CLI is vendor-managed — the panel never mints a token, so the
        # refresh deadline must be read from the CLI's own status or store.
        # `claude auth status --json` does not carry expiry, so fall back to
        # the credentials file the CLI writes beside that status.
        data = _status(ctx)
        raw = (data or {}).get("expiresAt")
        if raw is None:
            # Credentials file: CLAUDE_CONFIG_DIR/.credentials.json or ~/.claude/.credentials.json
            cfg = _acp_env(ctx).get("CLAUDE_CONFIG_DIR") or str(Path.home() / ".claude")
            try:
                cred = json.loads(
                    Path(cfg, ".credentials.json").read_text(encoding="utf-8")
                )
            except (OSError, TypeError, ValueError):
                return None
            oauth = cred.get("claudeAiOauth") if isinstance(cred, dict) else None
            if isinstance(oauth, dict):
                raw = oauth.get("expiresAt")
        if raw is None or isinstance(raw, bool):
            return None
        try:
            at = float(raw)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return None
        # Claude Code writes milliseconds; accept plain seconds too.
        if at > 1e12:
            at /= 1000.0
        if not (0 < at < 4102444800):
            return None
        return at

    def revoke(self, ctx: AuthContext) -> bool:
        """Sign the CLI out locally; the vendor offers no revoke endpoint here."""
        executable = _executable(ctx)
        captured = run_capture(
            [executable, "auth", "logout"],
            env=_cli_env(ctx),
        )
        if captured is None:
            raise AuthExchangeError("the Claude CLI could not be run to sign out")
        code, stdout, stderr = captured
        if code != 0:
            detail = (stderr or stdout).strip()[:400]
            raise AuthExchangeError(
                f"the Claude CLI refused to sign out (exit {code}): {detail}"
            )
        with _STATUS_LOCK:
            _STATUS_CACHE.pop(_status_key(ctx), None)
        return False


EXCHANGE = ClaudeCliExchange()
