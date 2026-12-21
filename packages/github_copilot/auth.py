"""GitHub Copilot sign-in — a native GitHub device flow and Copilot token exchange.

This is the shim's own credential exchange.  It replaces the standalone
``copilot-api`` proxy with the two vendor exchanges that proxy wrapped:

1. **GitHub OAuth device flow** (``github.com/login/device/code`` then
   ``github.com/login/oauth/access_token``) mints a GitHub OAuth token with the
   public client id ``Iv1.b507a08c87ecfe98`` and the ``read:user`` scope.  The
   token is the account grant; it is never sent to the model plane.
2. **Copilot token exchange** (``GET api.github.com/copilot_internal/v2/token``)
   swaps that GitHub token for a short-lived Copilot bearer token, which is
   what model requests send to ``api.githubcopilot.com``.  The response carries
   ``token``, ``expires_at`` (epoch seconds) and ``refresh_in`` (seconds); the
   record is refreshed before expiry and re-exchanged reactively on a 401.

Two credential paths are supported:

* **Device sign-in** — a human approves the device once; the GitHub token, the
  Copilot token and its expiry are stored with mode ``0600`` under the
  gateway's ``<data_dir>/shim-auth/<provider>`` (or
  ``~/.config/llm-rosetta/github_copilot/<provider>`` when no data dir is
  configured).
* **Existing token** — an operator may supply a GitHub token (with Copilot
  access) as the provider's ``api_key`` or through ``GITHUB_COPILOT_TOKEN``.
  The exchange declares ``consumes_key = True`` so that input is legal; it is
  used to mint a Copilot token and is never written to disk by this module.

The loader executes this file as a **flat module**: standard library plus
``llm_rosetta.contracts.*`` only, no relative or sibling imports, and nothing
touches the network at import time.

Secret handling: tokens, the device code and the Copilot token are scrubbed
from any vendor error text before it is raised, never logged and never
returned in a summary.  Redirects are refused so a credential cannot be
forwarded to another host.  A 401 from the Copilot exchange reports that a new
interactive sign-in is needed; the stored grant is not silently replayed.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from llm_rosetta.contracts.auth import (
    DEFAULT_CREDENTIAL_ROLE,
    AuthContext,
    AuthExchangeError,
    BaseAuthExchange,
    InteractiveSetupRequired,
)

# ---------------------------------------------------------------------------
# Wire protocol constants
# ---------------------------------------------------------------------------

GITHUB_OAUTH_BASE = "https://github.com"
GITHUB_API_BASE = "https://api.github.com"
COPILOT_BASE_URL = "https://api.githubcopilot.com"

DEVICE_CODE_URL = f"{GITHUB_OAUTH_BASE}/login/device/code"
ACCESS_TOKEN_URL = f"{GITHUB_OAUTH_BASE}/login/oauth/access_token"
COPILOT_TOKEN_URL = f"{GITHUB_API_BASE}/copilot_internal/v2/token"
USER_URL = f"{GITHUB_API_BASE}/user"

#: The public OAuth app the editor and ``copilot-api`` use for device sign-in.
GITHUB_CLIENT_ID = "Iv1.b507a08c87ecfe98"
GITHUB_SCOPE = "read:user"
DEVICE_GRANT_TYPE = "urn:ietf:params:oauth:grant-type:device_code"

#: Client fingerprint the Copilot endpoints expect (copilot-api 0.26.7).
COPILOT_VERSION = "0.26.7"
VSCODE_VERSION = "1.104.3"
EDITOR_PLUGIN_VERSION = f"copilot-chat/{COPILOT_VERSION}"
USER_AGENT = f"GitHubCopilotChat/{COPILOT_VERSION}"
GITHUB_API_VERSION = "2025-04-01"

#: The role the allowance reader asks for: the GitHub token, because
#: ``/copilot_internal/user`` rejects the Copilot model token.
GITHUB_ROLE = "github"

#: One HTTP call, and the cap on what is read from it.
TIMEOUT = 20.0
MAX_BYTES = 1024 * 1024

#: Bounds for the device flow.
MIN_INTERVAL = 0.1
MAX_INTERVAL = 60.0
DEFAULT_INTERVAL = 5.0
FALLBACK_TTL = 900.0
SLOW_DOWN_STEP = 5.0

#: Refresh headroom: renew this many seconds before expiry, or after the
#: vendor's ``refresh_in`` minus the same margin.
REFRESH_MARGIN = 60.0
DEFAULT_REFRESH_SECONDS = 1500.0

RECORD_NAME = "credential.json"
PENDING_NAME = "pending-login.json"

#: Device-flow error codes that end the flow (the pending file is discarded).
TERMINAL_DEVICE_ERRORS = frozenset(
    {
        "expired_token",
        "access_denied",
        "device_flow_disabled",
        "unsupported_grant_type",
        "incorrect_client_credentials",
        "incorrect_device_code",
    }
)

#: Wall clock and sleep behind module attributes so tests drive them.
_now = time.time
_sleep = time.sleep


# ---------------------------------------------------------------------------
# HTTP — stdlib, no redirects, capped
# ---------------------------------------------------------------------------


class _Refused(Exception):
    """A non-2xx answer, with its status, scrubbed text and parsed body."""

    def __init__(
        self, status: int, detail: str, payload: Mapping[str, Any] | None = None
    ) -> None:
        super().__init__(f"HTTP {status}")
        self.status = status
        self.detail = detail
        self.payload = dict(payload) if isinstance(payload, Mapping) else None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse 3xx instead of forwarding a credential to another host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        raise AuthExchangeError(
            f"{req.full_url} answered {code} → {newurl}; refusing to follow a redirect"
        )


_OPENER = urllib.request.build_opener(_NoRedirect)


def _scrub(text: str, secrets: tuple[str, ...]) -> str:
    """Remove any known secret value for a message before it is raised."""
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return text


def _vendor_message(text: str) -> str:
    """Return the vendor's own wording from an error body, when present."""
    stripped = text.strip()
    try:
        parsed = json.loads(stripped)
    except ValueError:
        return stripped[:300] or "no detail"
    if isinstance(parsed, dict):
        for key in ("error_description", "message", "detail", "error"):
            value = parsed.get(key)
            if isinstance(value, str) and value:
                return value[:300]
            if isinstance(value, dict) and isinstance(value.get("message"), str):
                return value["message"][:300]
    return stripped[:300] or "no detail"


def _request(
    url: str,
    *,
    data: Mapping[str, Any] | None = None,
    headers: Mapping[str, str] | None = None,
    method: str | None = None,
    secrets: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Call *url* and decode one JSON object from the answer.

    Raises:
        _Refused: The vendor answered a non-2xx status; carries scrubbed text
            and any JSON object it returned.
        AuthExchangeError: The call could not be made, redirected, or did not
            answer a JSON object.
    """
    body = json.dumps(data).encode("utf-8") if data is not None else None
    request = urllib.request.Request(
        url, data=body, method=method or ("POST" if body is not None else "GET")
    )
    for key, value in {
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
        **(headers or {}),
    }.items():
        request.add_header(key, value)
    if body is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with _OPENER.open(request, timeout=TIMEOUT) as response:
            raw = response.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as exc:
        raw_error = exc.read(4096)
        detail = _scrub(raw_error.decode("utf-8", "replace"), secrets)
        payload: dict[str, Any] | None = None
        try:
            parsed = json.loads(detail)
            if isinstance(parsed, dict):
                payload = parsed
        except ValueError:
            payload = None
        raise _Refused(exc.code, detail, payload) from exc
    except urllib.error.URLError as exc:
        reason = _scrub(str(exc.reason), secrets)
        raise AuthExchangeError(f"{url} unreachable: {reason}") from exc
    if len(raw) > MAX_BYTES:
        raise AuthExchangeError(f"{url} answered more than {MAX_BYTES} bytes")
    try:
        answer = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AuthExchangeError(f"{url} did not answer JSON") from exc
    if not isinstance(answer, dict):
        raise AuthExchangeError(
            f"{url} answered {type(answer).__name__}, not an object"
        )
    return answer


def _standard_headers() -> dict[str, str]:
    """Headers for the GitHub OAuth device endpoints."""
    return {"Accept": "application/json", "User-Agent": USER_AGENT}


def _github_headers(token: str) -> dict[str, str]:
    """Headers the GitHub API / Copilot token endpoint expect."""
    return {
        "authorization": f"token {token}",
        "Accept": "application/json",
        "editor-version": f"vscode/{VSCODE_VERSION}",
        "editor-plugin-version": EDITOR_PLUGIN_VERSION,
        "user-agent": USER_AGENT,
        "x-github-api-version": GITHUB_API_VERSION,
        "x-vscode-user-agent-library-version": "electron-fetch",
    }


# ---------------------------------------------------------------------------
# Small conversions
# ---------------------------------------------------------------------------


def _text(value: Any) -> str | None:
    """Return *value* when it is a non-empty string, else ``None``."""
    return value if isinstance(value, str) and value.strip() else None


def _number(value: Any) -> float | None:
    """Return *value* as a finite number (numeric strings accepted), else None."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str) and value.strip():
        try:
            number = float(value.strip())
        except ValueError:
            return None
    else:
        return None
    return number if number == number and abs(number) != float("inf") else None


def _epoch(value: Any) -> float | None:
    """Parse a vendor expiry as epoch seconds (number, milliseconds or ISO)."""
    number = _number(value)
    if number is not None:
        # The API uses epoch seconds; tolerate milliseconds defensively.
        return number / 1000.0 if number > 1e11 else number
    if isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    return None


def _interval(value: Any) -> float:
    """Clamp the vendor's poll interval into a range a loop can honour."""
    number = _number(value)
    if number is None or number <= 0:
        return DEFAULT_INTERVAL
    return float(min(MAX_INTERVAL, max(MIN_INTERVAL, number)))


def _valid_token(value: Any) -> str | None:
    """Return a usable credential string, or ``None`` when malformed."""
    if not isinstance(value, str):
        return None
    token = value.strip()
    if not token or len(token) > 1024 or any(c.isspace() for c in token):
        return None
    return token


# ---------------------------------------------------------------------------
# The record store
# ---------------------------------------------------------------------------


def _slug(value: str) -> str:
    """Return a directory-safe spelling of a provider name."""
    return "".join(c if c.isalnum() or c in "-._" else "_" for c in value) or "profile"


def _state_dir(ctx: AuthContext) -> Path:
    """Return the directory this provider's records live in.

    The gateway supplies one per configured provider under its data dir; when
    it does not, the provider name is still part of the path because two
    providers of one shim are two accounts.
    """
    if ctx.state_dir:
        return Path(ctx.state_dir)
    return (
        Path.home() / ".config" / "llm-rosetta" / "github_copilot" / _slug(ctx.provider)
    )


def _record_path(ctx: AuthContext) -> Path:
    return _state_dir(ctx) / RECORD_NAME


def _pending_path(ctx: AuthContext) -> Path:
    return _state_dir(ctx) / PENDING_NAME


def _write_private(path: Path, text: str) -> None:
    """Write *text* atomically with mode ``0600`` (owner-only)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _user_summary(user: Any) -> dict[str, Any]:
    """Keep the token-free account fields a UI may show."""
    if not isinstance(user, Mapping):
        return {}
    out: dict[str, Any] = {}
    for key in ("login", "id", "name"):
        value = user.get(key)
        if isinstance(value, str) and value.strip():
            out[key] = value.strip()[:200]
        elif key == "id" and isinstance(value, int) and not isinstance(value, bool):
            out[key] = value
    return out


def _record_from(
    github_token: str,
    token_info: Mapping[str, Any],
    user: Mapping[str, Any],
    *,
    token_type: str | None = None,
    scope: str | None = None,
) -> dict[str, Any]:
    """Build the stored record from an exchange answer."""
    record: dict[str, Any] = {
        "github_token": github_token,
        "copilot_token": token_info["copilot_token"],
        "expires_at": token_info["expires_at"],
        "refresh_at": token_info["refresh_at"],
        "user": dict(user),
    }
    if token_type:
        record["token_type"] = token_type
    if scope:
        record["scope"] = scope
    return record


def _read_record(ctx: AuthContext) -> dict[str, Any]:
    """Return the stored record, or raise the reason none can be used."""
    path = _record_path(ctx)
    try:
        with open(path, encoding="utf-8") as handle:
            record = json.load(handle)
    except FileNotFoundError as exc:
        raise InteractiveSetupRequired(
            f"no GitHub Copilot sign-in at {path}; run the device sign-in or supply a GitHub token"
        ) from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise AuthExchangeError(
            f"credential record at {path} is unreadable: {exc}"
        ) from exc
    if not isinstance(record, dict):
        raise AuthExchangeError(f"credential record at {path} is not an object")
    if _valid_token(record.get("github_token")) is None:
        raise AuthExchangeError(
            f"credential record at {path} holds no GitHub token; sign in again"
        )
    return record


def _save_record(ctx: AuthContext, record: Mapping[str, Any]) -> None:
    _write_private(
        _record_path(ctx), json.dumps(dict(record), indent=2, sort_keys=True) + "\n"
    )


def _discard_record(ctx: AuthContext) -> None:
    try:
        _record_path(ctx).unlink()
    except FileNotFoundError:
        pass


def _save_pending(ctx: AuthContext, pending: Mapping[str, Any]) -> None:
    _write_private(
        _pending_path(ctx), json.dumps(dict(pending), indent=2, sort_keys=True) + "\n"
    )


def _discard_pending(ctx: AuthContext) -> None:
    try:
        _pending_path(ctx).unlink()
    except FileNotFoundError:
        pass


def _read_pending(ctx: AuthContext) -> dict[str, Any]:
    """Return the stored device authorization, refusing a stale one."""
    path = _pending_path(ctx)
    try:
        with open(path, encoding="utf-8") as handle:
            pending = json.load(handle)
    except FileNotFoundError as exc:
        raise AuthExchangeError("no sign-in is in progress; start one first") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise AuthExchangeError("the pending sign-in is unreadable") from exc
    if not isinstance(pending, dict):
        raise AuthExchangeError("the pending sign-in has an invalid shape")
    if not _text(pending.get("device_code")) or not _text(pending.get("user_code")):
        raise AuthExchangeError("the pending sign-in has an invalid shape")
    expires_at = _number(pending.get("expires_at"))
    if expires_at is None or _now() >= expires_at:
        _discard_pending(ctx)
        raise AuthExchangeError("the GitHub device sign-in expired; start again")
    return pending


def _summary(record: Mapping[str, Any]) -> dict[str, Any]:
    """Return the token-free part of a record, safe for the admin panel."""
    user = record.get("user")
    profile = _user_summary(user)
    summary: dict[str, Any] = {"connected": True}
    for key in ("login", "id", "name"):
        if key in profile:
            summary[key] = profile[key]
    expires_at = _number(record.get("expires_at"))
    if expires_at is not None:
        summary["expires_at"] = expires_at
    return summary


# ---------------------------------------------------------------------------
# GitHub device flow
# ---------------------------------------------------------------------------


def _start_device(ctx: AuthContext) -> dict[str, Any]:
    """Request a GitHub device code and persist the pending authorization."""
    try:
        payload = _request(
            DEVICE_CODE_URL,
            data={"client_id": GITHUB_CLIENT_ID, "scope": GITHUB_SCOPE},
            headers=_standard_headers(),
        )
    except _Refused as exc:
        raise AuthExchangeError(
            f"the GitHub device sign-in could not start ({exc.status}): "
            f"{_vendor_message(exc.detail)}"
        ) from None
    device_code = _text(payload.get("device_code"))
    user_code = _text(payload.get("user_code"))
    verification_uri = _text(payload.get("verification_uri")) or (
        "https://github.com/login/device"
    )
    if not (device_code and user_code):
        raise AuthExchangeError(
            "the GitHub device sign-in did not return a device code"
        )
    expires_in = _number(payload.get("expires_in"))
    expires_at = _now() + (
        expires_in if expires_in is not None and expires_in > 0 else FALLBACK_TTL
    )
    interval = _interval(payload.get("interval"))
    pending = {
        "device_code": device_code,
        "user_code": user_code,
        "verification_uri": verification_uri,
        "verification_uri_complete": _text(payload.get("verification_uri_complete")),
        "expires_at": expires_at,
        "interval": interval,
        "created_at": _now(),
    }
    _save_pending(ctx, pending)
    return pending


def _device_error_payload(
    payload: Mapping[str, Any] | None,
) -> tuple[str | None, str | None]:
    """Return ``(error_code, description)`` from a device-token answer."""
    if not isinstance(payload, Mapping):
        return None, None
    return _text(payload.get("error")), _text(payload.get("error_description"))


def _poll_device(
    ctx: AuthContext, pending: dict[str, Any]
) -> tuple[str | None, dict[str, Any]]:
    """Poll the GitHub device token endpoint once.

    Returns:
        ``(github_token, pending)``.  The token is ``None`` while approval is
        still pending; ``pending`` carries an updated interval on slow_down.

    Raises:
        AuthExchangeError: The poll was refused, the authorization is terminal,
            or it expired.
    """
    expires_at = _number(pending.get("expires_at"))
    if expires_at is None or _now() >= expires_at:
        _discard_pending(ctx)
        raise AuthExchangeError("the GitHub device sign-in expired; start again")
    device_code = str(pending.get("device_code") or "")
    try:
        answer = _request(
            ACCESS_TOKEN_URL,
            data={
                "client_id": GITHUB_CLIENT_ID,
                "device_code": device_code,
                "grant_type": DEVICE_GRANT_TYPE,
            },
            headers=_standard_headers(),
            secrets=(device_code,),
        )
    except _Refused as exc:
        code, description = _device_error_payload(exc.payload)
        if exc.status == 400 and code in TERMINAL_DEVICE_ERRORS:
            _discard_pending(ctx)
            raise AuthExchangeError(
                f"the GitHub device sign-in {code}: "
                f"{_scrub(description or _vendor_message(exc.detail), (device_code,))}"
            ) from None
        raise AuthExchangeError(
            f"the GitHub device poll failed ({exc.status}): "
            f"{_scrub(description or _vendor_message(exc.detail), (device_code,))}"
        ) from None

    access_token = _valid_token(answer.get("access_token"))
    if access_token is not None:
        return access_token, pending

    error, description = _device_error_payload(answer)
    if error == "slow_down":
        interval = min(
            MAX_INTERVAL, _interval(pending.get("interval")) + SLOW_DOWN_STEP
        )
        pending = {**pending, "interval": interval}
        _save_pending(ctx, pending)
        return None, pending
    if error == "authorization_pending":
        return None, pending
    if error in TERMINAL_DEVICE_ERRORS:
        _discard_pending(ctx)
        raise AuthExchangeError(
            f"the GitHub device sign-in {error}: "
            f"{_scrub(description or 'start again', (device_code,))}"
        )
    if error:
        raise AuthExchangeError(
            f"the GitHub device sign-in failed: "
            f"{_scrub(description or error, (device_code,))}"
        )
    raise AuthExchangeError(
        "the GitHub device poll carried neither a token nor an error"
    )


# ---------------------------------------------------------------------------
# Copilot token exchange
# ---------------------------------------------------------------------------


def _token_times(payload: Mapping[str, Any], now: float) -> tuple[float, float]:
    """Return ``(expires_at, refresh_at)`` from a Copilot token answer.

    ``expires_at`` is the vendor's own expiry when it names one; the refresh
    deadline is ``refresh_in - REFRESH_MARGIN`` when available, otherwise one
    margin before expiry.  The deadline is never later than expiry.
    """
    expires_at = _epoch(payload.get("expires_at"))
    refresh_in = _number(payload.get("refresh_in"))
    candidates: list[float] = []
    if refresh_in is not None and refresh_in > 0:
        candidates.append(now + max(REFRESH_MARGIN, refresh_in - REFRESH_MARGIN))
    if expires_at is not None:
        candidates.append(expires_at - REFRESH_MARGIN)
        if expires_at <= now:
            candidates.append(now)
    if candidates:
        refresh_at = min(candidates)
    else:
        refresh_at = now + DEFAULT_REFRESH_SECONDS
    if expires_at is None:
        if refresh_in is not None and refresh_in > 0:
            expires_at = now + refresh_in
        else:
            expires_at = now + DEFAULT_REFRESH_SECONDS + REFRESH_MARGIN
    return expires_at, refresh_at


def _exchange_copilot_token(github_token: str) -> dict[str, Any]:
    """Swap a GitHub token for a short-lived Copilot bearer token.

    Raises:
        InteractiveSetupRequired: GitHub answered 401 (the stored grant was
            revoked or expired); a human must sign in again.
        AuthExchangeError: The exchange failed for another reason.
    """
    try:
        payload = _request(
            COPILOT_TOKEN_URL,
            headers=_github_headers(github_token),
            secrets=(github_token,),
        )
    except _Refused as exc:
        detail = _scrub(_vendor_message(exc.detail), (github_token,))
        if exc.status == 401:
            raise InteractiveSetupRequired(
                f"GitHub refused the stored token (HTTP 401): {detail}; sign in again"
            ) from None
        raise AuthExchangeError(
            f"GitHub refused the Copilot token exchange (HTTP {exc.status}): {detail}"
        ) from None
    token = _valid_token(payload.get("token"))
    if token is None:
        raise AuthExchangeError(
            "the GitHub Copilot token answer carried no usable token"
        )
    now = _now()
    expires_at, refresh_at = _token_times(payload, now)
    return {
        "copilot_token": token,
        "expires_at": expires_at,
        "refresh_at": refresh_at,
        "token_type": _text(payload.get("token_type")),
    }


def _fetch_user(github_token: str) -> dict[str, Any]:
    """Best-effort GitHub login for display/account identity; never fatal."""
    try:
        payload = _request(
            USER_URL,
            headers=_github_headers(github_token),
            secrets=(github_token,),
        )
    except Exception:  # noqa: BLE001 - sign-in still succeeds without a label
        return {}
    return _user_summary(payload)


def _finish_sign_in(ctx: AuthContext, github_token: str) -> dict[str, Any]:
    """Exchange the new GitHub grant, store the record and clear the pending."""
    try:
        info = _exchange_copilot_token(github_token)
        user = _fetch_user(github_token)
        record = _record_from(github_token, info, user)
        _save_record(ctx, record)
    finally:
        _discard_pending(ctx)
    return record


def _input_key(ctx: AuthContext) -> str:
    """Return the operator-supplied GitHub token, if any."""
    raw = getattr(ctx, "input_key", "") or ""
    return raw.strip() if isinstance(raw, str) else ""


def _fresh(record: Mapping[str, Any], now: float) -> bool:
    """Whether the stored Copilot token is still before its refresh deadline."""
    if _valid_token(record.get("copilot_token")) is None:
        return False
    refresh_at = _number(record.get("refresh_at"))
    if refresh_at is None or now >= refresh_at:
        return False
    expires_at = _number(record.get("expires_at"))
    return expires_at is None or now < expires_at


# ---------------------------------------------------------------------------
# Public flow helpers (also exercised by tests)
# ---------------------------------------------------------------------------


def begin_login(ctx: AuthContext) -> dict[str, Any]:
    """Start a GitHub device authorization and return what a human needs.

    The device code is stored with mode ``0600`` and never returned.  Starting
    again supersedes an unfinished one.
    """
    pending = _start_device(ctx)
    user_code = str(pending["user_code"])
    verification_uri = str(pending["verification_uri"])
    complete_uri = pending.get("verification_uri_complete")
    authorization_url = complete_uri if _text(complete_uri) else verification_uri
    return {
        "authorization_url": authorization_url,
        "display_code": user_code,
        "expires_at": float(pending["expires_at"]),
        "interval": float(pending["interval"]),
        # The admin surface renders these beside the link; the device code
        # itself stays out of every response.
        "paste_label": (
            f"Open {verification_uri}, enter code {user_code}, approve the device, "
            "then click Complete sign-in."
        ),
        "paste_placeholder": user_code,
    }


def complete_login(ctx: AuthContext, callback_url: str) -> dict[str, Any]:
    """Poll once for the device approval started by :func:`begin_login`.

    The GitHub device flow has no callback URL; *callback_url* only has to be
    a string (the panel sends the operator's input).  Its content is not used:
    the stored device code is the whole proof.
    """
    if not isinstance(callback_url, str):
        raise AuthExchangeError("the sign-in has no callback URL to submit")
    pending = _read_pending(ctx)
    token, _ = _poll_device(ctx, pending)
    if token is None:
        raise AuthExchangeError("the GitHub device sign-in is not approved yet")
    record = _finish_sign_in(ctx, token)
    return _summary(record)


def login(ctx: AuthContext) -> dict[str, Any]:
    """Run the device flow here, where the operator is (blocking CLI path).

    Returns:
        The stored record.  It contains credentials; the caller must not log
        it.

    Raises:
        AuthExchangeError: The sign-in failed, was refused, or expired.
    """
    pending = _start_device(ctx)
    print(
        "GitHub Copilot sign-in: open "
        f"{pending['verification_uri']} and enter code "
        f"{pending['user_code']}.",
        flush=True,
    )
    expires_at = float(pending["expires_at"])
    while _now() < expires_at:
        token, pending = _poll_device(ctx, pending)
        if token is not None:
            return _finish_sign_in(ctx, token)
        remaining = max(0.0, expires_at - _now())
        if remaining <= 0:
            break
        _sleep(min(float(pending.get("interval", DEFAULT_INTERVAL)), remaining))
    _discard_pending(ctx)
    raise AuthExchangeError("the GitHub device sign-in expired; start again")


# ---------------------------------------------------------------------------
# The AuthExchange implementation
# ---------------------------------------------------------------------------


def _github_credential(ctx: AuthContext) -> str:
    """Return the GitHub token from the input key or the stored record."""
    key = _input_key(ctx)
    if key:
        return key
    record = _read_record(ctx)
    token = _valid_token(record.get("github_token"))
    if token is None:
        raise AuthExchangeError(
            "the credential record holds no GitHub token; sign in again"
        )
    return token


class GitHubCopilotSignIn(BaseAuthExchange):
    """GitHub device sign-in plus the Copilot token exchange."""

    kind = "device"
    #: An operator-supplied GitHub token is an *input* to the exchange, not a
    #: second credential: the gateway's key slot is handed to us as
    #: ``ctx.input_key`` and is exchanged for a Copilot token.
    consumes_key = True

    def needs_interactive_setup(self, ctx: AuthContext) -> bool:
        """False when a GitHub token was supplied; otherwise true until a record exists."""
        if _input_key(ctx):
            return False
        return not _record_path(ctx).exists()

    async def credential(self, ctx: AuthContext) -> str:
        """Return a usable Copilot bearer token, exchanging or refreshing as needed."""
        key = _input_key(ctx)
        if key:
            info = _exchange_copilot_token(key)
            return str(info["copilot_token"])

        record = _read_record(ctx)
        now = _now()
        if _fresh(record, now):
            return str(record["copilot_token"])

        github_token = _valid_token(record.get("github_token"))
        if github_token is None:
            raise AuthExchangeError(
                "the credential record holds no GitHub token; sign in again"
            )
        info = _exchange_copilot_token(github_token)
        updated = {
            **record,
            "copilot_token": info["copilot_token"],
            "expires_at": info["expires_at"],
            "refresh_at": info["refresh_at"],
        }
        if info.get("token_type"):
            updated["token_type"] = info["token_type"]
        _save_record(ctx, updated)
        return str(updated["copilot_token"])

    async def credential_for(self, ctx: AuthContext, role: str) -> str:
        """Serve the model credential or the GitHub control credential.

        ``"github"`` is the account plane's credential, read by ``quota.py``;
        ``"api_key"`` (or an empty role) is the Copilot model token.
        """
        if role == GITHUB_ROLE:
            return _github_credential(ctx)
        if role in (DEFAULT_CREDENTIAL_ROLE, ""):
            return await self.credential(ctx)
        raise AuthExchangeError(f"this shim serves no {role!r} credential")

    def next_refresh_at(self, ctx: AuthContext) -> float | None:
        """Return the stored Copilot token's refresh deadline (local state only)."""
        if _input_key(ctx):
            return None
        try:
            record = _read_record(ctx)
        except (InteractiveSetupRequired, AuthExchangeError):
            return None
        refresh_at = _number(record.get("refresh_at"))
        return refresh_at if refresh_at is not None else None

    def account_id(self, ctx: AuthContext) -> str | None:
        """Return the GitHub login/id stored at sign-in, never a token.

        An operator-supplied token has no local record to read, so it yields
        ``None`` rather than hashing the credential or touching the network.
        """
        if _input_key(ctx):
            return None
        try:
            record = _read_record(ctx)
        except (InteractiveSetupRequired, AuthExchangeError):
            return None
        profile = _user_summary(record.get("user"))
        login = profile.get("login")
        if isinstance(login, str) and login:
            return login
        user_id = profile.get("id")
        return str(user_id) if user_id is not None else None

    def describe(self, ctx: AuthContext) -> dict[str, Any] | None:
        """Return the stored credential's token-free summary, or ``None``."""
        if _input_key(ctx):
            return {"connected": True, "source": "configured GitHub token"}
        try:
            record = _read_record(ctx)
        except (InteractiveSetupRequired, AuthExchangeError):
            return None
        return _summary(record)

    def install(self, ctx: AuthContext, record: Mapping[str, Any]) -> dict[str, Any]:
        """Adopt a record produced elsewhere (e.g. by ``login``).

        Validates and normalises the known fields; the GitHub token is the one
        required credential.  A Copilot token and its deadlines are kept only
        when they are well-formed, so a partial record is still usable: the
        exchange mints a Copilot token on first use.
        """
        if not isinstance(record, Mapping):
            raise AuthExchangeError("the credential record is not an object")
        github_token = _valid_token(record.get("github_token"))
        if github_token is None:
            raise AuthExchangeError(
                "the credential record carries no GitHub token (github_token)"
            )
        stored: dict[str, Any] = {
            "github_token": github_token,
            "user": _user_summary(record.get("user")),
        }
        copilot_token = _valid_token(record.get("copilot_token"))
        if copilot_token is not None:
            stored["copilot_token"] = copilot_token
        expires_at = _epoch(record.get("expires_at"))
        if expires_at is not None:
            stored["expires_at"] = expires_at
        refresh_at = _epoch(record.get("refresh_at"))
        if refresh_at is not None:
            stored["refresh_at"] = refresh_at
        for key in ("token_type", "scope"):
            value = _text(record.get(key))
            if value is not None:
                stored[key] = value[:200]
        _save_record(ctx, stored)
        return _summary(stored)

    def begin_login(self, ctx: AuthContext) -> dict[str, Any]:
        """Start a GitHub device authorization for the admin panel."""
        return begin_login(ctx)

    def complete_login(self, ctx: AuthContext, callback_url: str) -> dict[str, Any]:
        """Poll once for the device approval the operator gave in a browser."""
        return complete_login(ctx, callback_url)

    def login(self, ctx: AuthContext) -> dict[str, Any]:
        """Run the GitHub device flow here, at the CLI."""
        return login(ctx)

    def revoke(self, ctx: AuthContext) -> bool:
        """Forget the stored grant and any pending sign-in.

        GitHub's OAuth app revocation endpoint requires the app's client
        secret, which a public device-flow client does not hold, and the token
        cannot be revoked by a public client alone.  The record is removed and
        ``False`` is returned: the grant stays valid at GitHub until the user
        revokes it in their GitHub Settings → Applications.
        """
        _discard_pending(ctx)
        _discard_record(ctx)
        return False


EXCHANGE = GitHubCopilotSignIn()
