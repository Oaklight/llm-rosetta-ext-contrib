"""The ``codex`` transport: route A to the ChatGPT plan's Codex backend.

The lane targets ``https://chatgpt.com/backend-api/codex`` with the Codex
CLI's own sign-in — the same shape OpenAI's own client uses (see the
comments on each header).  Everything else about the request (the body,
the SSE stream) is the Open Responses format the lane declares, so the
only transport-specific work is:

1. add ``chatgpt-account-id``, decoded from the bearer token the gateway
   attaches (the backend routes on it and 401s without it), and
2. read the SSE stream incrementally and hand the gateway the parsed
   events, plus aggregate the non-streaming answer from those events.

The static identity headers (``originator``, ``User-Agent``, ``version``,
``OpenAI-Beta``) live in ``llm/provider.yaml`` so an operator can see them.
Only stdlib is used; HTTP is ``http.client`` on worker threads, over a small
pool of kept-alive connections: a new request skips the TCP and TLS handshakes
(about 0.2 s of the first-token wait from a cloud host) and reuses one loaded
CA store.  The proxy environment (``http_proxy`` / ``https_proxy`` / ``no_proxy``)
is honoured the way ``urllib`` does: an ``https`` target is tunnelled with
CONNECT, an ``http`` target is sent the full URL.  Only an ``http://`` proxy is
spoken to directly; a SOCKS or ``https://`` proxy URL still goes to ``urllib``,
which reports it.
"""

from __future__ import annotations

import asyncio
import base64
import http.client
import json
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, AsyncIterator, Mapping

from llm_rosetta.contracts.transport import (
    TransportProvider,
    UpstreamResponse,
    UpstreamStream,
    UpstreamTransport,
)

_AUTH_CLAIM = "https://api.openai.com/auth"
_SENTINEL = object()


def _jwt_claims(token: str) -> dict[str, Any]:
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


def account_id_from_bearer(value: str) -> str | None:
    token = value.split(None, 1)[-1].strip() if value else ""
    if not token:
        return None
    auth = _jwt_claims(token).get(_AUTH_CLAIM)
    if isinstance(auth, dict):
        account = auth.get("chatgpt_account_id")
        if isinstance(account, str) and account:
            return account
    return None


def _header_items(value: Any) -> list[tuple[str, str]]:
    if not isinstance(value, Mapping):
        return []
    items: list[tuple[str, str]] = []
    for key, item in value.items():
        if isinstance(key, str) and isinstance(item, (str, int, float)):
            items.append((key, str(item)))
    return items


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any):  # noqa: D102
        return None


#: Idle connections kept per ``(scheme, host, port, proxy)``, and how long one may sit
#: idle before it is dropped (the server closes idle connections too, so a
#: longer wait only buys a stale-connection retry).
_POOL_MAX_IDLE = 4
_POOL_IDLE_SECONDS = 30.0

_ssl_lock = threading.Lock()
_ssl_context: ssl.SSLContext | None = None


def _shared_ssl_context() -> ssl.SSLContext:
    """One default context for every connection: building it loads the CA store."""
    global _ssl_context
    with _ssl_lock:
        if _ssl_context is None:
            _ssl_context = ssl.create_default_context()
        return _ssl_context


class _ConnectionPool:
    """A thread-safe pool of idle ``http.client`` connections."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._idle: dict[tuple, list[tuple[Any, float]]] = {}

    def acquire(self, key: tuple, timeout: float) -> tuple[Any, bool]:
        """Return ``(connection, reused)``; a fresh one connects on first use."""
        now = time.monotonic()
        with self._lock:
            entries = self._idle.get(key, [])
            while entries:
                conn, since = entries.pop()
                if now - since <= _POOL_IDLE_SECONDS:
                    break
                conn.close()
            else:
                conn = None
        if conn is not None:
            if conn.sock is not None:
                conn.sock.settimeout(timeout)
            conn.timeout = timeout
            return conn, True
        scheme, host, port, proxy = key
        if proxy is None:
            origin, origin_port = host, port
        else:
            origin, origin_port = proxy[0], proxy[1]
        if scheme == "https":
            conn = http.client.HTTPSConnection(
                origin, origin_port, timeout=timeout, context=_shared_ssl_context()
            )
            if proxy is not None:
                conn.set_tunnel(host, port, headers=_proxy_headers(proxy))
        else:
            conn = http.client.HTTPConnection(origin, origin_port, timeout=timeout)
        return conn, False

    def release(self, key: tuple, conn: Any) -> None:
        with self._lock:
            entries = self._idle.setdefault(key, [])
            entries.append((conn, time.monotonic()))
            surplus = entries[:-_POOL_MAX_IDLE]
            del entries[:-_POOL_MAX_IDLE]
        for old, _ in surplus:
            old.close()

    def close_all(self) -> None:
        with self._lock:
            idle, self._idle = self._idle, {}
        for entries in idle.values():
            for conn, _ in entries:
                conn.close()


_POOL = _ConnectionPool()


class _PooledResponse:
    """An ``http.client`` response that hands its connection back when done.

    The connection returns to the pool once the body has been read to its end
    and the server did not ask to close; any other end (a partial read, an
    abort, ``will_close``) closes it.
    """

    def __init__(self, resp: Any, conn: Any, key: tuple) -> None:
        self._resp = resp
        self._conn = conn
        self._key = key
        self._done = False
        self.status = resp.status
        self.headers = resp.headers

    def _finish(self, *, reusable: bool) -> None:
        if self._done:
            return
        self._done = True
        if reusable and not self._resp.will_close:
            _POOL.release(self._key, self._conn)
        else:
            self._conn.close()

    def read(self, amt: int | None = None) -> bytes:
        data = self._resp.read(amt) if amt is not None else self._resp.read()
        if self._resp.isclosed():
            self._finish(reusable=True)
        return data

    def __iter__(self):
        for line in self._resp:
            yield line
        # Line iteration reaches the end of the body without every Python
        # version marking the response closed (3.10 does not); a plain read
        # returns ``b""`` and closes it, so the connection can go back.
        self._resp.read()
        if self._resp.isclosed():
            self._finish(reusable=True)

    def close(self) -> None:
        self._finish(reusable=self._resp.isclosed())

    def abort(self) -> None:
        """Close from another thread, waking a reader blocked on the socket."""
        sock = getattr(self._conn, "sock", None)
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        self._finish(reusable=False)


#: Failures of a *reused* connection before any response byte arrived: the
#: server closed it while it sat idle, so the request is sent again once on a
#: fresh connection.
_STALE = (
    http.client.RemoteDisconnected,
    BrokenPipeError,
    ConnectionResetError,
    ConnectionAbortedError,
)


def _proxy_headers(proxy: tuple) -> dict[str, str]:
    return {"Proxy-Authorization": proxy[2]} if proxy[2] else {}


def _proxy_for(host: str, scheme: str):
    """The ``(host, port, basic_auth)`` of the proxy the environment names.

    Returns ``None`` for a direct connection, and ``False`` for a proxy this
    transport does not speak (SOCKS, ``https://``), which ``urllib`` handles.
    """
    url = urllib.request.getproxies().get(scheme)
    if not url or urllib.request.proxy_bypass(host):
        return None
    if "://" not in url:
        url = "http://" + url
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "http" or not parts.hostname:
        return False
    auth = ""
    if parts.username is not None:
        user = urllib.parse.unquote(parts.username)
        password = urllib.parse.unquote(parts.password or "")
        token = base64.b64encode(f"{user}:{password}".encode()).decode()
        auth = f"Basic {token}"
    return (parts.hostname, parts.port or 80, auth)


def _open_pooled(req: urllib.request.Request, timeout: float, proxy: Any = None):
    parts = urllib.parse.urlsplit(req.full_url)
    scheme = parts.scheme
    port = parts.port or (443 if scheme == "https" else 80)
    key = (scheme, parts.hostname or "", port, proxy)
    target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    headers = dict(req.header_items())
    if proxy is not None and scheme == "http":
        # A plain-HTTP proxy takes the full URL and the credential per request;
        # an https target is tunnelled and the proxy never sees the request.
        target = req.full_url
        headers.update(_proxy_headers(proxy))
    for _ in range(_POOL_MAX_IDLE + 1):
        conn, reused = _POOL.acquire(key, timeout)
        try:
            conn.request(req.get_method(), target, body=req.data, headers=headers)
            resp = conn.getresponse()
        except _STALE as exc:
            conn.close()
            if reused:
                continue
            raise urllib.error.URLError(exc) from exc
        except (OSError, http.client.HTTPException) as exc:
            conn.close()
            raise urllib.error.URLError(exc) from exc
        except BaseException:
            conn.close()
            raise
        wrapped = _PooledResponse(resp, conn, key)
        if resp.status >= 300:
            # urllib raised for every non-2xx (redirects were refused too), and
            # the callers read the error body from the exception.
            raise urllib.error.HTTPError(
                req.full_url, resp.status, resp.reason, resp.headers, wrapped
            )
        return wrapped
    raise AssertionError("unreachable")  # pragma: no cover


def _open(req: urllib.request.Request, timeout: float):
    parts = urllib.parse.urlsplit(req.full_url)
    if parts.scheme in ("http", "https"):
        proxy = _proxy_for(parts.hostname or "", parts.scheme)
        if proxy is not False:
            return _open_pooled(req, timeout, proxy)
    return urllib.request.build_opener(_NoRedirect()).open(req, timeout=timeout)


def _read_capped(resp: Any, limit: int = 4_000_000) -> bytes:
    return resp.read(limit + 1)[:limit]


class CodexTransport(UpstreamTransport):
    """POST to the Codex backend with the account header attached."""

    def __init__(self, *, timeout: float | None = None) -> None:
        self.timeout = (
            timeout if isinstance(timeout, (int, float)) and timeout > 0 else 120.0
        )

    # -- headers ---------------------------------------------------------
    def _headers(
        self, provider_info: TransportProvider, extra_headers: Mapping | None
    ) -> dict[str, str]:
        headers: dict[str, str] = {
            "content-type": "application/json",
            "accept": "text/event-stream",
        }
        for key, value in _header_items(extra_headers):
            headers[key] = value
        for key, value in _header_items(getattr(provider_info, "extra_headers", None)):
            headers[key] = value
        for key, value in _header_items(getattr(provider_info, "headers", None)):
            headers[key] = value
        # The conversation id the gateway derived (``connection.session_header``):
        # the backend routes on it to keep a conversation on one cache shard.
        session_headers = getattr(provider_info, "session_headers", None)
        if callable(session_headers):
            for key, value in _header_items(session_headers()):
                headers[key] = value
        auth = (
            provider_info.auth_headers()
            if callable(getattr(provider_info, "auth_headers", None))
            else {}
        )
        try:
            for key, value in _header_items(auth):
                headers[key] = value
        except Exception:
            # An unreadable credential must surface as an upstream 401, not
            # as a transport crash: the gateway owns that error path.
            pass
        auth_value = next(
            (value for key, value in headers.items() if key.lower() == "authorization"),
            "",
        )
        account = account_id_from_bearer(auth_value)
        if account:
            headers["chatgpt-account-id"] = account
        return headers

    # -- request ---------------------------------------------------------
    def _request(self, provider_info, url, body, extra_headers):
        payload = dict(body)
        payload["stream"] = True  # the lane declares stream_required
        # Without a cache key the backend spreads requests of one conversation
        # across cache shards and a large prefix rarely hits (measured: 12% of
        # input tokens cached on 250-500K prompts).  The Codex CLI sends the
        # thread id as ``prompt_cache_key``; do the same.
        session_id = getattr(provider_info, "session_id", None)
        if isinstance(session_id, str) and session_id:
            payload.setdefault("prompt_cache_key", session_id)
        headers = self._headers(provider_info, extra_headers)
        timeout = self.timeout
        provider_timeout = getattr(provider_info, "timeout", None)
        if isinstance(provider_timeout, (int, float)) and provider_timeout > 0:
            timeout = float(provider_timeout)
        request = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        return request, timeout, headers

    def _send_blocking(self, request, timeout):
        try:
            resp = _open(request, timeout)
        except urllib.error.HTTPError as exc:
            body = exc.read(1_000_000) if hasattr(exc, "read") else b""
            content_type = exc.headers.get("content-type", "") if exc.headers else ""
            return None, exc.code, content_type, body
        return resp, resp.status, resp.headers.get("content-type", ""), None

    async def send(
        self, provider_info, url, body, *, extra_headers=None
    ) -> UpstreamResponse:
        request, timeout, headers = self._request(
            provider_info, url, body, extra_headers
        )
        resp, status, content_type, raw_error = await asyncio.to_thread(
            self._send_blocking, request, timeout
        )
        if resp is None:
            return UpstreamResponse(
                status_code=status, body=None, raw_content=raw_error or b""
            )
        events: list[dict[str, Any]] = []
        raw = await asyncio.to_thread(_read_capped, resp)
        resp.close()
        for event in _iter_sse_events(raw):
            events.append(event)
        completed = next(
            (
                e
                for e in events
                if e.get("type") == "response.completed"
                and isinstance(e.get("response"), dict)
            ),
            None,
        )
        if completed is not None:
            return UpstreamResponse(
                status_code=status,
                body=completed["response"],
                raw_content=json.dumps(
                    completed["response"], ensure_ascii=False
                ).encode(),
            )
        return UpstreamResponse(status_code=status, body=None, raw_content=raw)

    async def send_streaming(
        self, provider_info, url, body, *, extra_headers=None
    ) -> UpstreamStream:
        request, timeout, headers = self._request(
            provider_info, url, body, extra_headers
        )
        resp, status, content_type, raw_error = await asyncio.to_thread(
            self._send_blocking, request, timeout
        )
        if resp is None:
            return _BufferedStream(status, raw_error or b"")
        return _SSEStream(resp, status)

    # -- model listing ---------------------------------------------------
    def _list_blocking(self, provider_info, url: str, timeout: float):
        headers = self._headers(provider_info, None)
        headers["accept"] = "application/json"
        headers.pop("content-type", None)
        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            resp = _open(request, timeout)
        except urllib.error.HTTPError as exc:
            raw = exc.read(1_000_000) if hasattr(exc, "read") else b""
            return exc.code, raw
        raw = _read_capped(resp)
        resp.close()
        return resp.status, raw

    async def list_models(
        self, provider_info, path: str, *, timeout: float = 10.0
    ) -> UpstreamResponse:
        """Read the Codex backend's models listing.

        The backend answers ``{"models": [{"slug": ..., ...}]}``; the gateway
        reads OpenAI-shaped ``{"data": [{"id": ...}]}``, so the slugs are
        translated here and the rest of the entry is kept alongside ``id``.
        """
        base = str(getattr(provider_info, "base_url", "") or "").rstrip("/")
        if path.startswith(("http://", "https://")):
            url = path
        elif path.startswith("/"):
            url = base + path
        else:
            url = base + "/" + path
        status, raw = await asyncio.to_thread(
            self._list_blocking, provider_info, url, timeout
        )
        if status >= 400:
            return UpstreamResponse(status_code=status, body=None, raw_content=raw)
        try:
            parsed = json.loads(raw)
        except ValueError:
            return UpstreamResponse(status_code=status, body=None, raw_content=raw)
        if isinstance(parsed, dict) and isinstance(parsed.get("models"), list):
            data = []
            for entry in parsed["models"]:
                if isinstance(entry, dict) and isinstance(entry.get("slug"), str):
                    data.append({**entry, "id": entry["slug"]})
            body = {**parsed, "data": data}
        elif isinstance(parsed, dict):
            body = parsed
        else:
            body = None
        return UpstreamResponse(status_code=status, body=body, raw_content=raw)

    # -- connectivity test -----------------------------------------------
    def _probe_blocking(self, provider_info) -> dict[str, Any]:
        headers = self._headers(provider_info, None)
        headers["accept"] = "application/json"
        headers.pop("content-type", None)
        version = headers.get("version") or headers.get("Version") or ""
        base = str(getattr(provider_info, "base_url", "") or "").rstrip("/")
        url = f"{base}/models" + (f"?client_version={version}" if version else "")
        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            resp = _open(request, min(self.timeout, 20.0))
        except urllib.error.HTTPError as exc:
            status = exc.code
            body = exc.read(2000) if hasattr(exc, "read") else b""
            detail = body.decode("utf-8", "replace")[:160]
            return {
                "transport": "codex",
                "reachable": True,
                "ok": False,
                "needs_sign_in": status in (401, 403),
                "error": f"the Codex backend answered HTTP {status}"
                + (f": {detail}" if detail else ""),
            }
        except Exception as exc:  # noqa: BLE001 - a failed probe is a result
            return {
                "transport": "codex",
                "reachable": False,
                "ok": False,
                "error": f"the Codex backend is unreachable: {exc}",
            }
        try:
            raw = _read_capped(resp, 1_000_000)
        finally:
            resp.close()
        count = None
        try:
            doc = json.loads(raw)
            models = doc.get("models") if isinstance(doc, dict) else None
            count = len(models) if isinstance(models, list) else None
        except ValueError:
            pass
        result: dict[str, Any] = {
            "transport": "codex",
            "reachable": True,
            "ok": True,
            "agent": {"name": "Codex backend", "version": version or None},
        }
        if count is not None:
            result["models"] = count
        return result

    async def probe_provider(self, provider_info) -> dict[str, Any]:
        """Check the credential against the Codex models listing.

        The lane is not served by the host's HTTP client (it needs the account
        header), so the admin panel's Test asks the transport instead.  The
        listing is read-only and spends no plan usage.
        """
        return await asyncio.to_thread(self._probe_blocking, provider_info)

    async def close(self) -> None:
        await asyncio.to_thread(_POOL.close_all)


def _iter_sse_events(raw: bytes):
    for line in raw.decode("utf-8", "replace").splitlines():
        line = line.strip()
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if not payload or payload == "[DONE]":
            continue
        try:
            event = json.loads(payload)
        except ValueError:
            continue
        if isinstance(event, dict):
            yield event


class _BufferedStream(UpstreamStream):
    """An upstream error, already read: replays as an error stream."""

    def __init__(self, status: int, body: bytes) -> None:
        self.status_code = status
        self._body = body

    async def read_error(self) -> str:
        return self._body.decode("utf-8", "replace")

    def __aiter__(self) -> AsyncIterator[dict[str, Any]]:
        async def gen():
            return
            yield  # pragma: no cover - empty generator

        return gen()

    async def close(self) -> None:
        return None


def _parse_sse_line(line: Any) -> dict[str, Any] | None:
    if isinstance(line, bytes):
        line = line.decode("utf-8", "replace")
    line = line.strip()
    if not line.startswith("data:"):
        return None
    payload = line[5:].strip()
    if not payload or payload == "[DONE]":
        return None
    try:
        event = json.loads(payload)
    except ValueError:
        return None
    return event if isinstance(event, dict) else None


class _SSEStream(UpstreamStream):
    """Events from one reader thread, which parses off the event loop.

    A thread hop per line (two lines per event) cost more than the event; the
    reader thread blocks on the socket and hands each parsed event to the loop
    with one ``call_soon_threadsafe``.
    """

    def __init__(self, resp: Any, status: int) -> None:
        self.status_code = status
        self._resp = resp

    async def read_error(self) -> str:
        raw = await asyncio.to_thread(_read_capped, self._resp, 1_000_000)
        return raw.decode("utf-8", "replace")

    def _stop(self) -> None:
        abort = getattr(self._resp, "abort", None)
        try:
            (abort or self._resp.close)()
        except Exception:
            pass

    def __aiter__(self) -> AsyncIterator[dict[str, Any]]:
        async def gen():
            loop = asyncio.get_running_loop()
            queue: asyncio.Queue = asyncio.Queue()
            stopped = threading.Event()

            def put(item: Any) -> None:
                try:
                    loop.call_soon_threadsafe(queue.put_nowait, item)
                except RuntimeError:  # the loop is gone
                    pass

            def pump() -> None:
                try:
                    for line in self._resp:
                        event = _parse_sse_line(line)
                        if event is not None:
                            put(event)
                except BaseException as exc:  # noqa: BLE001 - handed to the consumer
                    if not stopped.is_set():
                        put(exc)
                    return
                put(_SENTINEL)

            item: Any = None
            threading.Thread(target=pump, name="codex-sse", daemon=True).start()
            try:
                while True:
                    item = await queue.get()
                    if item is _SENTINEL:
                        break
                    if isinstance(item, BaseException):
                        raise item
                    yield item
                self._resp.close()
            finally:
                stopped.set()
                if item is not _SENTINEL:
                    self._stop()

        return gen()

    async def close(self) -> None:
        self._stop()
