"""ChatGPT web credential — the chatgpt.com session, exchanged for a web token.

The ChatGPT web backend (``chatgpt.com/backend-api``) accepts the short-lived
web access token a signed-in browser holds.  That token is minted by
``GET /api/auth/session`` from a session cookie; the cookie is the thing the
operator has after signing in to chatgpt.com.

The exchange accepts either form:

* a **session cookie** (the ``Cookie`` header, a browser cookie export, or the
  bare value of ``__Secure-next-auth.session-token`` /
  ``__Secure-authjs.session-token``).  It is exchanged at ``/api/auth/session``
  for an access token and kept in the provider's credential record; the access
  token is re-minted from the cookie when it expires.
* an **access token** (a JWT).  It is used as given until its ``exp`` passes;
  with no cookie there is nothing to refresh it from, so expiry asks for a
  new credential.

The operator supplies the value as the provider's ``api_key`` (or through the
``CHATGPT_WEB_SESSION`` environment variable); ``consumes_key = True`` tells
the gateway that the value is the exchange's input, not a second credential.
It is never sent upstream as a static header and never logged.

The record lives under :attr:`AuthContext.state_dir` (the gateway supplies one
per provider), mode ``0600``; a record created by another machine can be
installed through the admin panel with the same ``install`` entry point.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

from llm_rosetta.contracts.auth import (
    AuthContext,
    AuthExchangeError,
    BaseAuthExchange,
    InteractiveSetupRequired,
)

CHATGPT_ORIGIN = "https://chatgpt.com"
SESSION_URL = f"{CHATGPT_ORIGIN}/api/auth/session"
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36"
)
SESSION_COOKIE_NAMES = (
    "__Secure-next-auth.session-token",
    "__Secure-authjs.session-token",
)
#: NextAuth splits a session cookie larger than ~4 KB into numbered cookies
#: (``<name>.0``, ``<name>.1``, ...); the server joins their values in order.
_CHUNK_NAME = re.compile(r"^(?P<base>.+)\.(?P<index>\d+)$")
RECORD_NAME = "credential.json"
REFRESH_MARGIN = 120.0
TIMEOUT = 20.0
MAX_BYTES = 1024 * 1024
_AUTH_CLAIM = "https://api.openai.com/auth"


# ---------------------------------------------------------------------------
# Small readers
# ---------------------------------------------------------------------------


def _jwt_claims(token: str) -> dict[str, Any]:
    """Decode a JWT payload without verifying it (local read only)."""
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


def _jwt_exp(token: str) -> float | None:
    exp = _jwt_claims(token).get("exp")
    if isinstance(exp, bool) or not isinstance(exp, (int, float)):
        return None
    return float(exp)


def _iso_epoch(value: Any) -> float | None:
    if not isinstance(value, str) or not value:
        return None
    text = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.timestamp()


def _account_from_cookie(header: str) -> str | None:
    for part in header.split(";"):
        name, sep, value = part.strip().partition("=")
        if sep and name == "_account" and value:
            return value
    return None


def _account_from_token(token: str) -> str | None:
    auth = _jwt_claims(token).get(_AUTH_CLAIM)
    if isinstance(auth, dict):
        account = auth.get("chatgpt_account_id")
        if isinstance(account, str) and account:
            return account
    return None


def _parse_cookie_pairs(header: str) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for part in header.split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        name, _, value = part.partition("=")
        name = name.strip()
        if name:
            pairs.append((name, value.strip()))
    return pairs


def _combine_cookie_chunks(pairs: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Join NextAuth chunk cookies (``name.0``, ``name.1``, ...) into ``name``.

    The web app chunks a large session cookie; the server reassembles the
    chunks in numeric order.  A single chunk is not a valid credential, so a
    header or export holding the chunks is folded into the base cookie.
    """
    names = {name for name, _ in pairs}
    chunks: dict[str, dict[int, str]] = {}
    first_pos: dict[str, int] = {}
    for index, (name, value) in enumerate(pairs):
        match = _CHUNK_NAME.match(name)
        if match is None:
            continue
        base = match.group("base")
        if base in names or base not in SESSION_COOKIE_NAMES:
            continue
        chunks.setdefault(base, {})[int(match.group("index"))] = value
        first_pos.setdefault(base, index)
    if not chunks:
        return pairs
    out: list[tuple[str, str]] = []
    for index, (name, value) in enumerate(pairs):
        match = _CHUNK_NAME.match(name)
        base = match.group("base") if match is not None else ""
        if base in chunks:
            if first_pos.get(base) == index:
                ordered = chunks[base]
                out.append((base, "".join(ordered[key] for key in sorted(ordered))))
            continue
        out.append((name, value))
    return out


def _normalize_cookie_header(header: str) -> str:
    pairs = _combine_cookie_chunks(_parse_cookie_pairs(header))
    if not pairs:
        return header.strip()
    return "; ".join(f"{name}={value}" for name, value in pairs)


def _normalize_source(value: str) -> tuple[str, str]:
    """Classify an operator-supplied value into ``(kind, value)``.

    ``kind`` is ``"cookie"`` or ``"access_token"``; an empty value yields
    ``("", "")``.
    """
    text = (value or "").strip()
    if not text:
        return "", ""
    # A browser cookie export: [{"name": ..., "value": ...}, ...].
    if text.startswith("["):
        try:
            items = json.loads(text)
        except ValueError:
            items = None
        if isinstance(items, list) and all(
            isinstance(item, dict) and isinstance(item.get("name"), str)
            for item in items
        ):
            header = "; ".join(
                f"{item['name']}={item.get('value', '')}" for item in items
            )
            header = _normalize_cookie_header(header)
            return ("cookie", header) if header else ("", "")
    # A JWT-shaped access token.
    if text.startswith("eyJ") and text.count(".") == 2:
        return "access_token", text
    # A Cookie header, or a single name=value pair (possibly chunked).
    if "=" in text or ";" in text:
        return "cookie", _normalize_cookie_header(text)
    # A bare session-cookie value: send it under both cookie names, so the
    # site answers whichever name its build reads (the vendor renamed the
    # NextAuth cookie to Auth.js' spelling).
    header = "; ".join(f"{name}={text}" for name in SESSION_COOKIE_NAMES)
    return "cookie", header


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse redirects so a cookie is never forwarded to another host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


class _Refused(Exception):
    """The session endpoint answered a non-2xx status or no token."""

    def __init__(self, status: int, detail: str = "") -> None:
        super().__init__(f"HTTP {status}")
        self.status = status
        self.detail = detail


def _fetch_session(cookie_header: str) -> dict[str, Any]:
    """Exchange a session cookie for the web access token.

    Returns the parsed ``/api/auth/session`` document.  The cookie and token
    never appear in an error message.
    """
    request = urllib.request.Request(
        SESSION_URL,
        headers={
            "accept": "application/json",
            "cookie": cookie_header,
            "referer": CHATGPT_ORIGIN + "/",
            "origin": CHATGPT_ORIGIN,
            "user-agent": USER_AGENT,
        },
        method="GET",
    )
    try:
        response = _OPENER.open(request, timeout=TIMEOUT)
    except urllib.error.HTTPError as exc:
        raise _Refused(exc.code) from None
    except (urllib.error.URLError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        raise AuthExchangeError(
            f"chatgpt.com session endpoint is unreachable: {reason}"
        ) from None
    try:
        raw = response.read(MAX_BYTES + 1)
    finally:
        response.close()
    if len(raw) > MAX_BYTES:
        raise AuthExchangeError("chatgpt.com session answer is too large")
    try:
        doc = json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        raise AuthExchangeError(
            "chatgpt.com session endpoint answered non-JSON; the cookie may be "
            "expired or a Cloudflare challenge was served"
        ) from None
    if not isinstance(doc, dict):
        raise AuthExchangeError("chatgpt.com session answer is not an object")
    return doc


def _record_from_session(
    cookie_header: str, source_value: str, doc: dict[str, Any]
) -> dict[str, Any]:
    token = doc.get("accessToken")
    if not isinstance(token, str) or not token:
        raise InteractiveSetupRequired(
            "chatgpt.com /api/auth/session returned no accessToken; sign in "
            "to chatgpt.com in a browser and copy a fresh session cookie "
            "(if DevTools shows .0/.1 chunks, paste the full Cookie header "
            "or all chunks)"
        )
    expires_at = _jwt_exp(token)
    if expires_at is None:
        expires_at = _iso_epoch(doc.get("expires"))
    now = time.time()
    if expires_at is not None and expires_at <= now:
        raise InteractiveSetupRequired(
            "chatgpt.com returned an expired accessToken; sign in again and "
            "copy a fresh session cookie"
        )
    user = doc.get("user") if isinstance(doc.get("user"), dict) else {}
    account_id = (
        _account_from_cookie(cookie_header)
        or _account_from_token(token)
        or (user.get("id") if isinstance(user.get("id"), str) else None)
    )
    return {
        "source": "cookie",
        "session_cookie": cookie_header,
        "source_hash": hashlib.sha256(source_value.encode("utf-8")).hexdigest(),
        "access_token": token,
        "expires_at": expires_at,
        "account_id": account_id,
        "user": {
            "id": user.get("id"),
            "email": user.get("email"),
            "name": user.get("name"),
        },
        "saved_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
    }


def _record_from_token(token: str, source_value: str) -> dict[str, Any]:
    expires_at = _jwt_exp(token)
    now = time.time()
    if expires_at is not None and expires_at <= now:
        raise InteractiveSetupRequired(
            "the ChatGPT web access token has expired; supply a chatgpt.com "
            "session cookie instead (access tokens cannot be refreshed)"
        )
    claims = _jwt_claims(token)
    user = claims.get("https://api.openai.com/profile")
    email = None
    if isinstance(user, dict) and isinstance(user.get("email"), str):
        email = user["email"]
    if not email and isinstance(claims.get("email"), str):
        email = claims["email"]
    return {
        "source": "access_token",
        "source_hash": hashlib.sha256(source_value.encode("utf-8")).hexdigest(),
        "access_token": token,
        "expires_at": expires_at,
        "account_id": _account_from_token(token)
        or (claims.get("sub") if isinstance(claims.get("sub"), str) else None),
        "user": {"id": claims.get("sub"), "email": email, "name": None},
        "saved_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
    }


# ---------------------------------------------------------------------------
# The record
# ---------------------------------------------------------------------------


def _state_dir(ctx: AuthContext) -> Path:
    if ctx.state_dir:
        return Path(ctx.state_dir)
    slug = (
        "".join(c if c.isalnum() or c in "-._" else "_" for c in ctx.provider)
        or "profile"
    )
    return Path.home() / ".config" / "llm-rosetta" / "chatgpt_web" / slug


def _record_path(ctx: AuthContext) -> Path:
    return _state_dir(ctx) / RECORD_NAME


def _prepare_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)


def _write_private(path: Path, text: str) -> None:
    _prepare_dir(path.parent)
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


@contextmanager
def _record_lock(ctx: AuthContext) -> Iterator[None]:
    import fcntl

    _prepare_dir(_state_dir(ctx))
    lock_path = _state_dir(ctx) / ".lock"
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def _read_record(ctx: AuthContext) -> dict[str, Any]:
    path = _record_path(ctx)
    try:
        with open(path, encoding="utf-8") as handle:
            record = json.load(handle)
    except FileNotFoundError:
        raise InteractiveSetupRequired(
            "no ChatGPT web credential record at "
            f"{path}; supply a chatgpt.com session cookie as the provider's "
            "api_key (or CHATGPT_WEB_SESSION) or install a record"
        ) from None
    except (OSError, json.JSONDecodeError) as exc:
        raise AuthExchangeError(
            f"ChatGPT web credential record at {path} is unreadable: {exc}"
        ) from exc
    if not isinstance(record, dict) or not record.get("access_token"):
        raise AuthExchangeError(
            f"ChatGPT web credential record at {path} holds no access token"
        )
    return record


def _save_record(ctx: AuthContext, record: dict[str, Any]) -> None:
    _write_private(
        _record_path(ctx), json.dumps(record, indent=2, sort_keys=True) + "\n"
    )


def _fresh(record: dict[str, Any], now: float) -> bool:
    expires_at = record.get("expires_at")
    if isinstance(expires_at, bool) or not isinstance(expires_at, (int, float)):
        return True
    return now + REFRESH_MARGIN < float(expires_at)


def _input_key(ctx: AuthContext) -> str:
    return (ctx.input_key or "").strip()


def _summary(record: dict[str, Any]) -> dict[str, Any]:
    user = record.get("user") if isinstance(record.get("user"), dict) else {}
    return {
        "connected": True,
        "source": "session cookie"
        if record.get("source") == "cookie"
        else "access token",
        "email": user.get("email"),
        "name": user.get("name"),
        "expires_at": record.get("expires_at"),
        "saved_at": record.get("saved_at"),
    }


def _credential(ctx: AuthContext) -> str:
    """Return a usable web access token, minting or refreshing as needed."""
    key = _input_key(ctx)
    with _record_lock(ctx):
        try:
            record = _read_record(ctx)
        except (InteractiveSetupRequired, AuthExchangeError):
            record = None
        now = time.time()

        if key:
            kind, source = _normalize_source(key)
            if not kind:
                raise InteractiveSetupRequired(
                    "the configured ChatGPT web credential is empty"
                )
            digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
            if (
                record is not None
                and record.get("source_hash") == digest
                and _fresh(record, now)
            ):
                return str(record["access_token"])
            if kind == "access_token":
                updated = _record_from_token(source, key)
                _save_record(ctx, updated)
                return str(updated["access_token"])
            try:
                doc = _fetch_session(source)
            except _Refused as exc:
                raise AuthExchangeError(
                    f"chatgpt.com rejected the session cookie (HTTP {exc.status}); "
                    "sign in again and copy a fresh cookie"
                ) from None
            updated = _record_from_session(source, key, doc)
            _save_record(ctx, updated)
            return str(updated["access_token"])

        if record is None:
            raise InteractiveSetupRequired(
                "no ChatGPT web credential; supply a chatgpt.com session cookie "
                "as the provider's api_key (or CHATGPT_WEB_SESSION)"
            )
        if _fresh(record, now):
            return str(record["access_token"])
        if record.get("source") == "cookie" and record.get("session_cookie"):
            cookie = str(record["session_cookie"])
            try:
                doc = _fetch_session(cookie)
            except _Refused as exc:
                raise InteractiveSetupRequired(
                    f"chatgpt.com rejected the stored session cookie (HTTP "
                    f"{exc.status}); sign in again and supply a fresh cookie"
                ) from None
            updated = _record_from_session(cookie, cookie, doc)
            if isinstance(record.get("source_hash"), str):
                # Keep the hash of the operator's original input so a supplied
                # key still matches after a cookie-driven refresh.
                updated["source_hash"] = record["source_hash"]
            _save_record(ctx, updated)
            return str(updated["access_token"])
        raise InteractiveSetupRequired(
            "the stored ChatGPT web access token has expired and no session "
            "cookie is kept to refresh it; supply a chatgpt.com session cookie"
        )


#: The skeleton the admin panel pre-fills in its Install-a-record box.  The
#: operator replaces the ``...`` parts with what they copied from the browser.
_RECORD_TEMPLATE = (
    "{\n"
    '  "session_cookie": "__Secure-next-auth.session-token.0=...; '
    '__Secure-next-auth.session-token.1=..."\n'
    "}"
)

#: How the operator produces that record, shown beside the box in the panel.
_RECORD_HELP = {
    "en": (
        "How to get the cookie:\n"
        "1. In a browser signed in to chatgpt.com, press F12 and open the "
        "Network tab.\n"
        "2. Reload the page, then open any chatgpt.com request (for example "
        "session or a conversation).\n"
        "3. Under Request Headers copy the whole Cookie header value. "
        "Alternatively open Application > Storage > Cookies > https://chatgpt.com "
        "and copy the session token. A large session cookie is split into "
        "__Secure-next-auth.session-token.0, .1, ... — paste the full Cookie "
        "header (or join the chunks in order); a single chunk is not enough.\n"
        "4. Replace the template value below with what you copied, then click "
        "Install record. The cookie is exchanged for a web access token at "
        "/api/auth/session and stored under the provider's data directory."
    ),
    "zh": (
        "如何获取 cookie：\n"
        "1. 在已登录 chatgpt.com 的浏览器中按 F12，打开 Network（网络）面板。\n"
        "2. 刷新页面，点开任意一个 chatgpt.com 请求（例如 session 或某个对话）。\n"
        "3. 在 Request Headers 中复制完整 Cookie 头的值；也可以打开 "
        "Application（应用）> Storage > Cookies > https://chatgpt.com，复制 session token。"
        "较大的会话 cookie 会被拆成 __Secure-next-auth.session-token.0、.1 等分片——"
        "请粘贴完整 Cookie 头（或按顺序拼好所有分片），只贴一个分片不行。\n"
        "4. 把下方模板里的值替换为刚复制的内容，然后点击 Install record。"
        "cookie 用于向 /api/auth/session 换取网页访问令牌，并保存在该 provider 的数据目录。"
    ),
}


class ChatGPTWebAuth(BaseAuthExchange):
    """The ChatGPT web lane's credential exchange."""

    kind = "web_session"
    #: The session cookie (or access token) is an *input* to the exchange,
    #: not a second static credential; the gateway hands it over as
    #: ``ctx.input_key``.
    consumes_key = True

    def needs_interactive_setup(self, ctx: AuthContext) -> bool:
        if _input_key(ctx):
            return False
        return not _record_path(ctx).exists()

    def setup_state_is_authoritative(self, ctx: AuthContext) -> bool:
        return True

    async def credential(self, ctx: AuthContext) -> str:
        return await asyncio.to_thread(_credential, ctx)

    def next_refresh_at(self, ctx: AuthContext) -> float | None:
        key = _input_key(ctx)
        try:
            record = _read_record(ctx)
        except (InteractiveSetupRequired, AuthExchangeError):
            return None
        if (
            key
            and record.get("source_hash")
            != hashlib.sha256(key.encode("utf-8")).hexdigest()
        ):
            return None
        expires_at = record.get("expires_at")
        if isinstance(expires_at, bool) or not isinstance(expires_at, (int, float)):
            return None
        return max(0.0, float(expires_at) - REFRESH_MARGIN)

    def account_id(self, ctx: AuthContext) -> str | None:
        try:
            record = _read_record(ctx)
        except (InteractiveSetupRequired, AuthExchangeError):
            return None
        key = _input_key(ctx)
        if (
            key
            and record.get("source_hash")
            != hashlib.sha256(key.encode("utf-8")).hexdigest()
        ):
            return None
        account = record.get("account_id")
        return account if isinstance(account, str) and account else None

    def describe(self, ctx: AuthContext) -> dict[str, Any] | None:
        key = _input_key(ctx)
        try:
            record = _read_record(ctx)
        except (InteractiveSetupRequired, AuthExchangeError):
            record = None
        if record is not None:
            if (
                not key
                or record.get("source_hash")
                == hashlib.sha256(key.encode("utf-8")).hexdigest()
            ):
                return _summary(record)
        if key:
            return {"connected": True, "source": "configured session cookie"}
        return None

    def record_template(self) -> str:
        """Return the JSON skeleton the panel pre-fills for :meth:`install`."""
        return _RECORD_TEMPLATE

    def record_help(self) -> dict[str, str]:
        """Return instructions for copying the chatgpt.com cookie in a browser."""
        return dict(_RECORD_HELP)

    def install(self, ctx: AuthContext, record: Any) -> dict[str, Any]:
        """Adopt a credential produced elsewhere (a pasted cookie or token)."""
        if not isinstance(record, Mapping):
            raise AuthExchangeError("a credential record must be an object")
        raw = None
        for key in ("session_cookie", "cookie", "session_token", "api_key"):
            value = record.get(key)
            if isinstance(value, str) and value.strip():
                raw = value
                break
        if raw is not None and "..." in raw:
            raise AuthExchangeError(
                "replace the template's ... placeholder with the chatgpt.com cookie"
            )
        if raw is None:
            token = record.get("access_token")
            if isinstance(token, str) and token.strip():
                kind, source = _normalize_source(token)
                if kind != "access_token":
                    raw = token
                else:
                    stored = _record_from_token(source, token.strip())
                    _save_record(ctx, stored)
                    return _summary(stored)
            else:
                raise AuthExchangeError(
                    "the record carries no session_cookie or access_token"
                )
        kind, source = _normalize_source(raw)
        if kind == "cookie":
            try:
                doc = _fetch_session(source)
            except _Refused as exc:
                raise AuthExchangeError(
                    f"chatgpt.com rejected the session cookie (HTTP {exc.status})"
                ) from None
            stored = _record_from_session(source, raw.strip(), doc)
        elif kind == "access_token":
            stored = _record_from_token(source, raw.strip())
        else:
            raise AuthExchangeError("the session cookie is empty")
        with _record_lock(ctx):
            _save_record(ctx, stored)
        return _summary(stored)

    def revoke(self, ctx: AuthContext) -> bool:
        """Forget the stored record; chatgpt.com has no revoke endpoint here."""
        path = _record_path(ctx)
        with _record_lock(ctx):
            try:
                path.unlink()
            except FileNotFoundError:
                return False
            except OSError as exc:
                raise AuthExchangeError(
                    f"could not remove the credential record at {path}: {exc}"
                ) from None
        return False


EXCHANGE = ChatGPTWebAuth()
