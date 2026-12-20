"""Codex plan credential — the lane's own device sign-in, or the Codex CLI's.

Two sources, tried in this order:

1. **The lane's own sign-in.**  The admin panel (or ``login``) runs the same
   device flow the Codex CLI uses (``auth.openai.com`` ``deviceauth/usercode``,
   then ``deviceauth/token``, then ``oauth/token``) with the CLI's public client
   id.  The tokens live with mode ``0600`` in the provider's state directory and
   are refreshed here, so the gateway owns a refresh token of its own and never
   contends with a Codex CLI on the same machine.
2. **The Codex CLI's credential**, ``$CODEX_HOME/auth.json`` (default
   ``~/.codex/auth.json``).  It is read on every request, never written and
   never refreshed: refresh belongs to the CLI, which owns that rotating refresh
   token.  An expired access token is an error that names the fix.

The CLI file carries three shapes in the wild:

* the current one: ``{"tokens": {"access_token", "refresh_token",
  "account_id", "id_token"}, ...}`` — a ChatGPT plan sign-in;
* ``{"OPENAI_API_KEY": "sk-..."}`` — an API-key login: refused, with a
  pointer to the API lane;
* anything else: refused as unreadable.

Secret handling: tokens, the device code and the user code are scrubbed from any
vendor error text, never logged and never returned by ``describe``.  Redirects
are refused so a credential cannot be forwarded to another host.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from llm_rosetta.contracts.auth import (
    AuthContext,
    AuthExchangeError,
    BaseAuthExchange,
    InteractiveSetupRequired,
)

ISSUER = "https://auth.openai.com"
CLIENT_ID = "app_EMoamEEZ73f0CkXaXp7hrann"
USERCODE_URL = f"{ISSUER}/api/accounts/deviceauth/usercode"
DEVICE_TOKEN_URL = f"{ISSUER}/api/accounts/deviceauth/token"
TOKEN_URL = f"{ISSUER}/oauth/token"
VERIFICATION_URI = f"{ISSUER}/codex/device"
REDIRECT_URI = f"{ISSUER}/deviceauth/callback"
USER_AGENT = "codex_cli_rs/0.179.0"

TIMEOUT = 20.0
MAX_BYTES = 1024 * 1024
MIN_INTERVAL = 3.0
DEFAULT_INTERVAL = 5.0
FALLBACK_TTL = 900.0
REFRESH_MARGIN = 120.0
RECORD_NAME = "credential.json"
PENDING_NAME = "pending-login.json"

ENV_HOME = "CODEX_HOME"
AUTH_FILE = "auth.json"
_AUTH_CLAIM = "https://api.openai.com/auth"


def codex_home() -> Path:
    home = os.environ.get(ENV_HOME)
    return Path(home) if home else Path.home() / ".codex"


def auth_path() -> Path:
    return codex_home() / AUTH_FILE


def _jwt_claims(token: str) -> dict[str, Any]:
    """Decode the payload of a JWT without verifying it (local read only)."""
    parts = token.split(".")
    if len(parts) != 3:
        return {}
    payload = parts[1]
    try:
        claims = json.loads(
            base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
        )
    except (ValueError, json.JSONDecodeError):
        return {}
    return claims if isinstance(claims, dict) else {}


def _parse(path: Path) -> dict[str, Any]:
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise InteractiveSetupRequired(
            f"no Codex sign-in at {path}; this lane uses the Codex CLI's own "
            "credential — run `codex login` first"
        ) from None
    except OSError as exc:
        raise AuthExchangeError(
            f"the Codex credential at {path} is not readable: {exc}"
        ) from exc
    try:
        doc = json.loads(raw)
    except ValueError:
        raise AuthExchangeError(
            f"the Codex credential at {path} is not valid JSON"
        ) from None
    if not isinstance(doc, dict):
        raise AuthExchangeError(f"the Codex credential at {path} is not an object")
    return doc


def _tokens(doc: dict[str, Any], path: Path) -> dict[str, Any]:
    tokens = doc.get("tokens")
    if not isinstance(tokens, dict):
        if isinstance(doc.get("OPENAI_API_KEY"), str) and doc["OPENAI_API_KEY"]:
            raise AuthExchangeError(
                "the Codex CLI is signed in with an API key, not a ChatGPT plan; "
                "use the openai--open_responses lane (OPENAI_API_KEY) for API access"
            )
        raise AuthExchangeError(
            f"the Codex credential at {path} carries no tokens; run `codex login`"
        )
    access = tokens.get("access_token")
    if not isinstance(access, str) or not access:
        raise AuthExchangeError(
            f"the Codex credential at {path} carries no access token"
        )
    return tokens


def _access_token(path: Path) -> tuple[str, dict[str, Any]]:
    tokens = _tokens(_parse(path), path)
    access = tokens["access_token"]
    claims = _jwt_claims(access)
    exp = claims.get("exp")
    if isinstance(exp, (int, float)) and float(exp) <= time.time():
        raise InteractiveSetupRequired(
            "the Codex CLI's access token has expired; run any Codex command "
            "(or `codex login`) to renew it"
        )
    return access, tokens


def account_id_from(
    access_token: str, tokens: dict[str, Any] | None = None
) -> str | None:
    """The account id the Codex backend routes on.

    Prefer the id token / access token claim; the file's own ``account_id``
    field is the CLI's own copy and agrees when both exist.
    """
    claims = _jwt_claims(access_token)
    auth = claims.get("https://api.openai.com/auth")
    if isinstance(auth, dict):
        account = auth.get("chatgpt_account_id")
        if isinstance(account, str) and account:
            return account
    if isinstance(tokens, dict):
        account = tokens.get("account_id")
        if isinstance(account, str) and account:
            return account
    return None


# ---------------------------------------------------------------------------
# The lane's own record
# ---------------------------------------------------------------------------


class _Refused(Exception):
    """The vendor answered a non-2xx status."""

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(f"HTTP {status}")
        self.status = status
        self.detail = detail


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse redirects so a credential is never forwarded to another host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _now() -> float:
    return time.time()


def _text(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if number == number and abs(number) != float("inf") else None


def _scrub(text: str, secrets: tuple[str, ...]) -> str:
    for secret in secrets:
        if secret:
            text = text.replace(secret, "[redacted]")
    return text[:300]


def _request(
    url: str,
    *,
    data: Mapping[str, str],
    form: bool = False,
    secrets: tuple[str, ...] = (),
) -> dict[str, Any]:
    """POST *data* (JSON, or form-encoded when *form*) and decode one JSON object."""
    if form:
        body = urllib.parse.urlencode(data).encode("utf-8")
        content_type = "application/x-www-form-urlencoded"
    else:
        body = json.dumps(dict(data)).encode("utf-8")
        content_type = "application/json"
    request = urllib.request.Request(url, data=body, method="POST")
    for key, value in {
        "Accept": "application/json",
        "Content-Type": content_type,
        "User-Agent": USER_AGENT,
    }.items():
        request.add_header(key, value)
    try:
        with _OPENER.open(request, timeout=TIMEOUT) as response:
            raw = response.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as exc:
        detail = _scrub(exc.read(4096).decode("utf-8", "replace"), secrets)
        raise _Refused(exc.code, detail) from exc
    except urllib.error.URLError as exc:
        raise AuthExchangeError(
            f"{url} unreachable: {_scrub(str(exc.reason), secrets)}"
        ) from exc
    if len(raw) > MAX_BYTES:
        raise AuthExchangeError(f"{url} answered more than {MAX_BYTES} bytes")
    try:
        answer = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AuthExchangeError(f"{url} did not answer JSON") from exc
    if not isinstance(answer, dict):
        raise AuthExchangeError(f"{url} did not answer a JSON object")
    return answer


def _slug(value: str) -> str:
    return "".join(c if c.isalnum() or c in "-._" else "_" for c in value) or "profile"


def _state_dir(ctx: AuthContext) -> Path:
    if ctx.state_dir:
        return Path(ctx.state_dir)
    return Path.home() / ".config" / "llm-rosetta" / "codex" / _slug(ctx.provider)


def _record_path(ctx: AuthContext) -> Path:
    return _state_dir(ctx) / RECORD_NAME


def _pending_path(ctx: AuthContext) -> Path:
    return _state_dir(ctx) / PENDING_NAME


def _write_private(path: Path, text: str) -> None:
    """Write *text* atomically with mode ``0600``."""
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


def _load(path: Path) -> dict[str, Any] | None:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise AuthExchangeError(
            f"the credential record at {path} is unreadable"
        ) from exc
    if not isinstance(doc, dict):
        raise AuthExchangeError(f"the credential record at {path} is not an object")
    return doc


def _discard(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def _read_record(ctx: AuthContext) -> dict[str, Any] | None:
    record = _load(_record_path(ctx))
    if record is None:
        return None
    if not _text(record.get("access_token")) or not _text(record.get("refresh_token")):
        raise AuthExchangeError(
            f"the credential record at {_record_path(ctx)} holds no tokens; sign in again"
        )
    return record


def _record_from(
    tokens: Mapping[str, Any], previous: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    """Build the stored record from a token-endpoint answer."""
    access = _text(tokens.get("access_token"))
    if access is None:
        raise AuthExchangeError("the token endpoint returned no access token")
    refresh = _text(tokens.get("refresh_token")) or _text(
        (previous or {}).get("refresh_token")
    )
    if refresh is None:
        raise AuthExchangeError("the token endpoint returned no refresh token")
    id_token = _text(tokens.get("id_token")) or _text((previous or {}).get("id_token"))
    claims = _jwt_claims(access)
    exp = _number(claims.get("exp"))
    if exp is None:
        expires_in = _number(tokens.get("expires_in"))
        exp = _now() + (expires_in if expires_in and expires_in > 0 else 3600.0)
    auth = claims.get(_AUTH_CLAIM)
    auth = auth if isinstance(auth, dict) else {}
    record: dict[str, Any] = {
        "access_token": access,
        "refresh_token": refresh,
        "expires_at": exp,
        "last_refresh": _now(),
    }
    if id_token:
        record["id_token"] = id_token
    id_auth = _jwt_claims(id_token or "").get(_AUTH_CLAIM)
    account = _text(auth.get("chatgpt_account_id")) or _text(
        id_auth.get("chatgpt_account_id") if isinstance(id_auth, dict) else None
    )
    if account:
        record["account_id"] = account
    plan = _text(auth.get("chatgpt_plan_type"))
    if plan:
        record["plan"] = plan
    return record


def _save_record(ctx: AuthContext, record: Mapping[str, Any]) -> None:
    _write_private(
        _record_path(ctx), json.dumps(dict(record), indent=2, sort_keys=True) + "\n"
    )


def _summary(record: Mapping[str, Any]) -> dict[str, Any]:
    """Return the token-free part of a record, safe for the admin panel."""
    summary: dict[str, Any] = {"connected": True, "source": "device sign-in"}
    for key in ("account_id", "plan", "expires_at"):
        if record.get(key) is not None:
            summary[key] = record[key]
    return summary


def _refuse(what: str, exc: _Refused) -> AuthExchangeError:
    detail = f": {exc.detail}" if exc.detail else ""
    return AuthExchangeError(f"{what} ({exc.status}){detail}")


# ---------------------------------------------------------------------------
# Device flow
# ---------------------------------------------------------------------------


def begin_login(ctx: AuthContext) -> dict[str, Any]:
    """Start a device authorization; return what a human needs, never the device id."""
    try:
        answer = _request(USERCODE_URL, data={"client_id": CLIENT_ID})
    except _Refused as exc:
        raise _refuse("the Codex device sign-in could not start", exc) from None
    device_auth_id = _text(answer.get("device_auth_id"))
    user_code = _text(answer.get("user_code")) or _text(answer.get("usercode"))
    if not (device_auth_id and user_code):
        raise AuthExchangeError("the Codex device sign-in did not return a device code")
    raw_interval = answer.get("interval")
    try:
        interval = float(raw_interval)
    except (TypeError, ValueError):
        interval = DEFAULT_INTERVAL
    interval = max(MIN_INTERVAL, interval)
    expires_at = _now() + FALLBACK_TTL
    _write_private(
        _pending_path(ctx),
        json.dumps(
            {
                "device_auth_id": device_auth_id,
                "user_code": user_code,
                "expires_at": expires_at,
                "interval": interval,
            },
            indent=2,
        )
        + "\n",
    )
    return {
        "authorization_url": VERIFICATION_URI,
        "user_code": user_code,
        "expires_at": expires_at,
        "interval": interval,
        "paste_label": (
            f"Open {VERIFICATION_URI}, enter code {user_code}, approve the device, "
            "then click Complete sign-in."
        ),
        "paste_placeholder": user_code,
    }


def _read_pending(ctx: AuthContext) -> dict[str, Any]:
    pending = _load(_pending_path(ctx))
    if pending is None:
        raise AuthExchangeError("no sign-in is in progress; start one first")
    if not (_text(pending.get("device_auth_id")) and _text(pending.get("user_code"))):
        raise AuthExchangeError("the pending sign-in has an invalid shape")
    expires_at = _number(pending.get("expires_at"))
    if expires_at is None or _now() >= expires_at:
        _discard(_pending_path(ctx))
        raise AuthExchangeError("the Codex device sign-in expired; start again")
    return pending


def _poll_once(pending: Mapping[str, Any]) -> dict[str, Any] | None:
    """Return the authorization grant, or ``None`` while the user has not approved."""
    secrets = (str(pending["device_auth_id"]), str(pending["user_code"]))
    try:
        return _request(
            DEVICE_TOKEN_URL,
            data={
                "device_auth_id": str(pending["device_auth_id"]),
                "user_code": str(pending["user_code"]),
            },
            secrets=secrets,
        )
    except _Refused as exc:
        if exc.status in (403, 404):
            return None
        raise _refuse("the Codex device sign-in failed", exc) from None


def _exchange_grant(grant: Mapping[str, Any]) -> dict[str, Any]:
    code = _text(grant.get("authorization_code"))
    verifier = _text(grant.get("code_verifier"))
    if not (code and verifier):
        raise AuthExchangeError(
            "the Codex device sign-in returned no authorization code"
        )
    try:
        return _request(
            TOKEN_URL,
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": REDIRECT_URI,
                "client_id": CLIENT_ID,
                "code_verifier": verifier,
            },
            form=True,
            secrets=(code, verifier),
        )
    except _Refused as exc:
        raise _refuse("the Codex token exchange failed", exc) from None


def _finish(ctx: AuthContext, grant: Mapping[str, Any]) -> dict[str, Any]:
    record = _record_from(_exchange_grant(grant))
    _save_record(ctx, record)
    _discard(_pending_path(ctx))
    return record


def complete_login(ctx: AuthContext, callback_url: str) -> dict[str, Any]:
    """Poll once for the approval begun by :func:`begin_login`.

    The device flow has no callback URL; the stored device id is the whole proof.
    """
    if not isinstance(callback_url, str):
        raise AuthExchangeError("the sign-in has no callback URL to submit")
    grant = _poll_once(_read_pending(ctx))
    if grant is None:
        raise AuthExchangeError("the Codex device sign-in is not approved yet")
    return _summary(_finish(ctx, grant))


def login(ctx: AuthContext) -> dict[str, Any]:
    """Run the device flow here, where the operator is (blocking CLI path)."""
    info = begin_login(ctx)
    print(
        f"Codex sign-in: open {info['authorization_url']} and enter code {info['user_code']}.",
        flush=True,
    )
    while _now() < float(info["expires_at"]):
        time.sleep(float(info["interval"]))
        grant = _poll_once(_read_pending(ctx))
        if grant is not None:
            return _finish(ctx, grant)
    _discard(_pending_path(ctx))
    raise AuthExchangeError("the Codex device sign-in expired; start again")


def _refresh(ctx: AuthContext, record: Mapping[str, Any]) -> dict[str, Any]:
    refresh = str(record["refresh_token"])
    try:
        answer = _request(
            TOKEN_URL,
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh,
                "client_id": CLIENT_ID,
            },
            form=True,
            secrets=(refresh,),
        )
    except _Refused as exc:
        if exc.status in (400, 401):
            raise InteractiveSetupRequired(
                "the Codex sign-in was revoked or its refresh token was used elsewhere; sign in again"
            ) from None
        raise _refuse("the Codex token refresh failed", exc) from None
    updated = _record_from(answer, record)
    _save_record(ctx, updated)
    return updated


def _fresh(record: Mapping[str, Any]) -> bool:
    expires_at = _number(record.get("expires_at"))
    return expires_at is not None and expires_at - REFRESH_MARGIN > _now()


class CodexAuth(BaseAuthExchange):
    """The lane's device sign-in, with the Codex CLI's file as a fallback."""

    kind = "device"
    consumes_key = False

    def needs_interactive_setup(self, ctx: AuthContext) -> bool:
        try:
            if _read_record(ctx) is not None:
                return False
        except AuthExchangeError:
            return True
        try:
            _access_token(auth_path())
        except (InteractiveSetupRequired, AuthExchangeError):
            return True
        return False

    async def credential(self, ctx: AuthContext) -> str:
        record = await asyncio.to_thread(_read_record, ctx)
        if record is None:
            # Read per call: the CLI rotates its file, and reading it is cheap.
            return await asyncio.to_thread(lambda: _access_token(auth_path())[0])
        if _fresh(record):
            return str(record["access_token"])
        record = await asyncio.to_thread(_refresh, ctx, record)
        return str(record["access_token"])

    def next_refresh_at(self, ctx: AuthContext) -> float | None:
        try:
            record = _read_record(ctx)
        except AuthExchangeError:
            return None
        if record is None:
            return None
        expires_at = _number(record.get("expires_at"))
        return expires_at - REFRESH_MARGIN if expires_at is not None else None

    def account_id(self, ctx: AuthContext) -> str | None:
        try:
            record = _read_record(ctx)
        except AuthExchangeError:
            return None
        if record is not None:
            return _text(record.get("account_id"))
        try:
            token, tokens = _access_token(auth_path())
        except (InteractiveSetupRequired, AuthExchangeError):
            return None
        return account_id_from(token, tokens)

    def describe(self, ctx: AuthContext) -> dict[str, Any] | None:
        try:
            record = _read_record(ctx)
        except AuthExchangeError:
            return None
        if record is not None:
            return _summary(record)
        try:
            token, tokens = _access_token(auth_path())
        except (InteractiveSetupRequired, AuthExchangeError):
            return None
        claims = _jwt_claims(token)
        exp = claims.get("exp")
        auth = claims.get(_AUTH_CLAIM)
        plan = auth.get("chatgpt_plan_type") if isinstance(auth, dict) else None
        return {
            "connected": True,
            "source": "Codex CLI auth.json",
            "account_id": account_id_from(token, tokens),
            "plan": plan if isinstance(plan, str) else None,
            "expires_at": float(exp) if isinstance(exp, (int, float)) else None,
        }

    def begin_login(self, ctx: AuthContext) -> dict[str, Any]:
        return begin_login(ctx)

    def complete_login(self, ctx: AuthContext, callback_url: str) -> dict[str, Any]:
        return complete_login(ctx, callback_url)

    def login(self, ctx: AuthContext) -> dict[str, Any]:
        return login(ctx)

    def revoke(self, ctx: AuthContext) -> bool:
        """Forget the lane's own record; the Codex CLI's file is never touched."""
        _discard(_pending_path(ctx))
        _discard(_record_path(ctx))
        return False


EXCHANGE = CodexAuth()
