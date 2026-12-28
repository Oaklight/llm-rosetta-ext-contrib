"""The per-turn loopback relay the Claude Code CLI's base URL points at.

The CLI builds and signs its own upstream request, so the gateway cannot read
that request from a return value: it has to stand where the request goes.  The
transport sets ``ANTHROPIC_BASE_URL`` to this relay, the CLI posts its turn to
``/<token>/v1/messages`` here, and the relay forwards it unchanged to the real
upstream with the CLI's own headers.  The credential never leaves the proxy
path it already had; it is copied through memory and never logged.

Three jobs belong here beyond forwarding:

* **Single-request admission.**  ``--max-turns 1`` bounds the CLI's agent
  loop, not its recovery attempts: the CLI can retry or continue on its own
  and issue a second upstream request for one host request.  The relay admits
  exactly one and answers any further attempt locally with a 429, so one host
  request costs one upstream call.  An upstream 401 is the exception: the CLI
  refreshes its login and retries, and that retry is admitted once.
* **Capturing the wire reading.**  The upstream status and the
  ``anthropic-ratelimit-*`` headers are kept for the quota card and the
  request log, which the CLI's own stdout does not carry reliably.
* **Reading the catalogue.**  In models mode the CLI's one request is answered
  locally with a 400 and the relay reads ``GET /v1/models`` itself with the
  headers the CLI just sent, following the listing's cursor.  No model turn
  reaches the upstream, no tokens are spent, and the credential is still the
  one the CLI signed with.

The forward honours ``https_proxy`` / ``HTTPS_PROXY`` (then ``http_proxy`` /
``HTTP_PROXY``) and ``no_proxy`` / ``NO_PROXY``: a proxied upstream is reached
with a ``CONNECT`` tunnel, and the TLS handshake and certificate check happen
over the tunnel against the upstream's own host name.

Response framing is preserved as the upstream sent it (``Content-Length`` or
chunked), with ``Connection: close`` added, so the CLI reads exactly one
response.
"""

from __future__ import annotations

import asyncio
import functools
import json
import base64
import os
import secrets
import socket
import ssl
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import SplitResult, unquote, urlsplit

from .model_utils import (
    MODELS_PATH,
    collect_model_entries,
    models_request_headers,
    page_query,
)

#: Where the relay forwards when the shim names no upstream.
DEFAULT_UPSTREAM = "https://api.anthropic.com"

#: Headers the relay owns on the forwarded request.
_HOP_BY_HOP = frozenset(
    {
        "host",
        "connection",
        "proxy-connection",
        "keep-alive",
        "upgrade",
        "transfer-encoding",
        "content-length",
    }
)

#: A loopback host may be plain ``http``; anything else must be TLS.
_LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})

#: Bytes copied per read when forwarding a body.
_CHUNK = 64 * 1024

#: The local answer to a second upstream attempt in one turn.
_REFUSAL = json.dumps(
    {
        "type": "error",
        "error": {
            "type": "rate_limit_error",
            "message": (
                "claude_cli: this turn already sent its upstream request; "
                "one gateway request admits one upstream call"
            ),
        },
    }
).encode("utf-8")

#: The local answer to the CLI's one turn in models mode.  The turn exists
#: only so the CLI builds and signs a request the relay can borrow headers
#: from; it is never forwarded, so no model tokens are spent.
_MODELS_LOCAL_ANSWER = json.dumps(
    {
        "type": "error",
        "error": {
            "type": "invalid_request_error",
            "message": (
                "claude_cli: this process only reads the model list; "
                "no model turn was requested"
            ),
        },
    }
).encode("utf-8")

#: Anthropic's beta that lets the API answer a refused turn from a fallback
#: model in the same request.  The request carries ``fallbacks`` and names
#: this beta; the API swaps models when the first one refuses (a policy
#: refusal such as ``reasoning_extraction``), and the client sees one answer.
SERVER_SIDE_FALLBACK_BETA = "server-side-fallback-2026-06-01"


@dataclass
class RelayReading:
    """What one upstream call returned, as the gateway observed it."""

    status: int = 0
    headers: dict[str, str] = field(default_factory=dict)
    #: Whether the transport's rewrite reached the upstream.  ``None`` when the
    #: relay was built without one.
    restored: bool | None = None

    def rate_limit(self) -> dict[str, str]:
        """The ``anthropic-ratelimit-*`` headers, lower-cased."""
        return {
            key: value
            for key, value in self.headers.items()
            if key.startswith("anthropic-ratelimit-")
        }


class RelayError(RuntimeError):
    """The relay could not be started or reached its upstream."""


def _env_proxy(upstream: SplitResult) -> SplitResult | None:
    """The CONNECT proxy the environment names for *upstream*, or ``None``.

    Reads ``https_proxy`` / ``HTTPS_PROXY`` and, when those are unset,
    ``http_proxy`` / ``HTTP_PROXY`` (an operator who set one variable means
    every outbound call), and honours ``no_proxy`` / ``NO_PROXY``.  Only an
    ``https`` upstream is tunnelled: a plain ``http`` upstream is a loopback
    host, which a proxy cannot reach.

    Raises:
        RelayError: The variable does not name an ``http://host[:port]`` proxy.
    """
    if upstream.scheme != "https":
        return None
    proxies = urllib.request.getproxies_environment()
    value = proxies.get("https") or proxies.get("http")
    if not value:
        return None
    host = upstream.hostname or ""
    port = upstream.port or 443
    if urllib.request.proxy_bypass_environment(f"{host}:{port}", proxies):
        return None
    proxy = urlsplit(value if "://" in value else f"http://{value}")
    try:
        usable = proxy.scheme == "http" and bool(proxy.hostname)
        proxy.port  # noqa: B018 - raises ValueError on a malformed port
    except ValueError:
        usable = False
    if not usable:
        raise RelayError(
            "claude_cli: the proxy variable must name an http://host[:port] "
            "proxy (CONNECT only)"
        )
    return proxy


def _proxy_label(proxy: SplitResult) -> str:
    """``host:port`` of a proxy; its credential never appears in a message."""
    return f"{proxy.hostname}:{proxy.port or 80}"


@functools.lru_cache(maxsize=4)
def _tls_context(stamp: tuple[Any, ...]) -> ssl.SSLContext:
    """One verifying client context per state of the trust store.

    ``ssl.create_default_context()`` reads the whole CA bundle again on every
    call, about 7 ms of CPU on a 120-certificate bundle, and the relay made one
    per forwarded turn.  A context holds no per-connection state, so every turn
    shares it.  *stamp* names the trust store (see :func:`_trust_store_stamp`),
    so a replaced bundle builds a new context instead of serving a stale one.
    """
    del stamp  # the cache key only
    return ssl.create_default_context()


def _trust_store_stamp() -> tuple[Any, ...]:
    """What identifies the trust store OpenSSL would load right now.

    The environment variables it reads and the modification stamp of the bundle
    file and the hashed directory, so an in-place bundle update (an operator
    refreshing the system CA file) still reaches the next turn.
    """
    paths = ssl.get_default_verify_paths()
    cafile = os.environ.get("SSL_CERT_FILE") or paths.cafile
    capath = os.environ.get("SSL_CERT_DIR") or paths.capath
    stamps: list[Any] = []
    for entry in (cafile, capath):
        try:
            info = os.stat(entry) if entry else None
        except OSError:
            info = None
        stamps.append(
            (entry, info.st_mtime_ns, info.st_size) if info is not None else (entry,)
        )
    return (
        os.environ.get("SSL_CERT_FILE"),
        os.environ.get("SSL_CERT_DIR"),
        *stamps,
    )


def _default_tls_context() -> ssl.SSLContext:
    """The shared verifying context for the current trust store."""
    return _tls_context(_trust_store_stamp())


def _open_tunnel(
    proxy: SplitResult, host: str, port: int, timeout: float
) -> socket.socket:
    """Open a TCP tunnel to ``host:port`` through *proxy* with ``CONNECT``.

    Blocking; the caller runs it off the event loop.  The socket comes back
    connected to the origin and still plain: the TLS handshake, and with it the
    certificate check, happens over the tunnel in the caller.

    Raises:
        RelayError: The proxy answered anything but ``2xx``.
        OSError: The proxy could not be reached.
    """
    label = _proxy_label(proxy)
    sock = socket.create_connection((proxy.hostname or "", proxy.port or 80), timeout)
    try:
        sock.settimeout(timeout)
        target = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
        head = [f"CONNECT {target} HTTP/1.1", f"Host: {target}"]
        if proxy.username is not None:
            credential = f"{unquote(proxy.username)}:{unquote(proxy.password or '')}"
            token = base64.b64encode(credential.encode("utf-8")).decode("ascii")
            head.append(f"Proxy-Authorization: Basic {token}")
        sock.sendall(("\r\n".join(head) + "\r\n\r\n").encode("latin-1"))
        answer = b""
        while b"\r\n\r\n" not in answer:
            chunk = sock.recv(4096)
            if not chunk:
                break
            answer += chunk
            if len(answer) > 64 * 1024:
                break
        status_line = answer.split(b"\r\n", 1)[0].decode("latin-1")
        parts = status_line.split(" ", 2)
        if len(parts) < 2 or not parts[1].startswith("2"):
            raise RelayError(
                f"claude_cli: the proxy {label} refused CONNECT to {target}: "
                f"{status_line or 'no answer'}"
            )
        return sock
    except BaseException:
        sock.close()
        raise


class Relay:
    """A one-turn loopback endpoint that forwards one request upstream."""

    def __init__(
        self,
        upstream: str | None = None,
        *,
        timeout: float = 300.0,
        rewrite: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        models: bool = False,
        fallbacks: tuple[str, ...] = (),
    ) -> None:
        self._upstream = urlsplit(upstream or DEFAULT_UPSTREAM)
        if (
            self._upstream.scheme not in ("http", "https")
            or not self._upstream.hostname
        ):
            raise RelayError(f"claude_cli: upstream {upstream!r} is not a URL")
        if self._upstream.scheme == "http" and self._upstream.hostname not in _LOOPBACK:
            raise RelayError(
                "claude_cli: the upstream must be https:// (http:// only for a "
                f"loopback host), got {upstream!r}"
            )
        self._timeout = float(timeout)
        # Read once per turn: the relay lives for one request.
        self._proxy = _env_proxy(self._upstream)
        self._rewrite = rewrite
        self._restored: bool | None = None
        # Models the API may answer from when the requested one refuses.  The
        # relay adds them to the turn it forwards and names the beta; an empty
        # tuple leaves the request exactly as the CLI built it.
        self._fallbacks = tuple(fallbacks)
        self._token = secrets.token_urlsafe(18)
        self._server: asyncio.AbstractServer | None = None
        self._handlers: set[asyncio.Task[None]] = set()
        self._port = 0
        self._admitted = 0
        self._retried_after_401 = False
        self._last_status: int | None = None
        self._last_error: str | None = None
        self.readings: list[RelayReading] = []
        # Models mode: the CLI's one request is answered locally and the
        # relay reads the catalogue itself, with the CLI's own headers.  No
        # part of the turn reaches the upstream.
        self._models = models
        self._models_done = asyncio.Event()
        self._models_entries: list[dict[str, Any]] = []
        self._models_error: str | None = None
        self._models_task: asyncio.Task[None] | None = None

    # -- lifecycle ----------------------------------------------------------

    @property
    def url(self) -> str:
        """The base URL to hand the CLI."""
        return f"http://127.0.0.1:{self._port}/{self._token}"

    @property
    def path_prefix(self) -> str:
        """The path every admitted request must start with."""
        return f"/{self._token}"

    async def start(self) -> str:
        """Bind an ephemeral loopback port and start serving."""
        self._server = await asyncio.start_server(self._accept, "127.0.0.1", 0)
        sockets = self._server.sockets or ()
        if not sockets:
            await self.close()
            raise RelayError("claude_cli: the relay could not bind a port")
        self._port = int(sockets[0].getsockname()[1])
        return self.url

    async def close(self) -> None:
        """Stop accepting connections.  In-flight requests are cancelled."""
        server, self._server = self._server, None
        if server is not None:
            server.close()
        handlers = tuple(self._handlers)
        for handler in handlers:
            handler.cancel()
        if handlers:
            await asyncio.gather(*handlers, return_exceptions=True)
        if server is not None:
            try:
                await server.wait_closed()
            except Exception:  # noqa: BLE001 - closing must not raise
                pass
        task, self._models_task = self._models_task, None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception:  # noqa: BLE001 - closing must not raise
                pass
        if (
            self._models
            and not self._models_done.is_set()
            and self._models_error is None
        ):
            # A process that ended without sending its request leaves no
            # credential to borrow; say why instead of answering an empty list.
            self._models_error = "claude_cli: the CLI ended before it sent its request"
        self._models_done.set()

    # -- serving ------------------------------------------------------------

    def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self._server is None:
            writer.close()
            return
        task = asyncio.create_task(self._handle(reader, writer))
        self._handlers.add(task)
        task.add_done_callback(self._handlers.discard)

    async def _handle(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        abort = True
        try:
            await asyncio.wait_for(
                self._serve_one(reader, writer), timeout=self._timeout
            )
            abort = False
        except (TimeoutError, asyncio.TimeoutError):
            if not getattr(writer, "_relay_response_started", False):
                await _reply(writer, 504, b"relay timeout")
        except (ConnectionError, OSError):
            pass
        except (RelayError, asyncio.IncompleteReadError) as exc:
            if not getattr(writer, "_relay_response_started", False):
                await _reply(writer, 502, str(exc).encode("utf-8"))
        finally:
            if abort:
                writer.transport.abort()
            else:
                writer.close()
            try:
                await asyncio.wait_for(writer.wait_closed(), timeout=self._timeout)
            except (ConnectionError, OSError, asyncio.TimeoutError):
                writer.transport.abort()

    async def _serve_one(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        request = await _read_request(reader)
        if request is None:
            return
        method, target, headers, body = request
        prefix = self.path_prefix
        path = target.split("?", 1)[0]
        if method != "POST" or path != f"{prefix}/v1/messages":
            await _reply(writer, 404, b"not found")
            return
        if not self._admits():
            if self._last_error is not None:
                # The one attempt failed before it reached the upstream.  A
                # retry gets the real cause, not "already sent".
                await _reply(writer, 502, self._last_error.encode("utf-8"))
            elif self._last_status is not None and self._last_status >= 400:
                # The one attempt reached the upstream and it refused.  Repeat
                # that refusal, so the client reports the real status (an
                # expired login, a plan limit) instead of a gateway 429.
                await _reply(
                    writer,
                    self._last_status,
                    json.dumps(
                        {
                            "type": "error",
                            "error": {
                                "type": "api_error",
                                "message": (
                                    "claude_cli: the upstream answered "
                                    f"{self._last_status}; this turn admits one "
                                    "upstream request"
                                ),
                            },
                        }
                    ).encode("utf-8"),
                )
            else:
                await _reply(writer, 429, _REFUSAL)
            return
        # The relay's own token is not part of the upstream path.
        if self._models:
            # Models mode: the turn is answered here, without a model call.
            # The relay reads the catalogue itself with the CLI's headers, so
            # the credential is the one the CLI just signed with.
            self._models_task = asyncio.create_task(self._query_models(headers))
            await _reply(writer, 400, _MODELS_LOCAL_ANSWER)
            return
        forwarded = self._forwarded_body(body)
        if self._fallbacks:
            headers = self._with_fallback_beta(headers)
        # EOF on the request side also represents a valid TCP half-close.
        # Detect abandonment through response write failures or the overall
        # request timeout; Relay.close() cancels the handler directly.
        await self._forward(target[len(prefix) :], headers, forwarded, writer)

    def _with_fallbacks(self, body: bytes) -> bytes:
        """Add the configured fallback models to a forwarded Messages body.

        A caller's own ``fallbacks`` list wins; this option supplies one only
        when the host named none.  A body this relay cannot parse stays as it
        is — the option must never fail a turn.

        Args:
            body: The request body after the transport's rewrite.

        Returns:
            The body with ``fallbacks``, or *body* unchanged.
        """
        try:
            payload = json.loads(body) if body else None
        except ValueError:
            return body
        if not isinstance(payload, dict) or payload.get("fallbacks"):
            return body
        payload["fallbacks"] = [{"model": model} for model in self._fallbacks]
        return json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def _with_fallback_beta(self, headers: dict[str, str]) -> dict[str, str]:
        """Name the server-side-fallback beta on a forwarded request.

        Args:
            headers: The CLI's request headers.

        Returns:
            A copy with the beta appended to ``anthropic-beta``, or a new
            header when the CLI sent none.
        """
        out = dict(headers)
        for key in out:
            if key.lower() != "anthropic-beta":
                continue
            values = [part.strip() for part in out[key].split(",") if part.strip()]
            if SERVER_SIDE_FALLBACK_BETA not in values:
                values.append(SERVER_SIDE_FALLBACK_BETA)
            out[key] = ",".join(values)
            return out
        out["anthropic-beta"] = SERVER_SIDE_FALLBACK_BETA
        return out

    def _forwarded_body(self, body: bytes) -> bytes:
        """The body to forward: the rewrite, then the fallback models.

        Both steps used to parse and serialise the whole history on their own.
        When the rewrite applied and fallbacks are configured, the rewritten
        mapping takes the ``fallbacks`` key before its single serialisation;
        the bytes are the ones the two passes produced.  A body the rewrite
        left alone goes through :meth:`_with_fallbacks` as before.

        Args:
            body: The request body the CLI posted.

        Returns:
            The body to forward.
        """
        if not self._fallbacks:
            return self._rewritten(body)
        rewritten = self._rewritten_payload(body)
        if rewritten is None:
            return self._with_fallbacks(body)
        if not rewritten.get("fallbacks"):
            rewritten["fallbacks"] = [{"model": model} for model in self._fallbacks]
        return json.dumps(rewritten, ensure_ascii=False).encode("utf-8")

    def _rewritten_payload(self, body: bytes) -> dict[str, Any] | None:
        """The rewrite's result as a mapping, or ``None`` to keep *body*.

        A rewrite that cannot be applied — a body this relay cannot parse, a
        hook that raises, a result that is not a mapping — leaves the request
        as the CLI built it.  The turn must not fail over an optimisation.
        """
        if self._rewrite is None:
            return None
        try:
            payload = json.loads(body) if body else None
        except ValueError:
            payload = None
        if not isinstance(payload, dict):
            self._restored = False
            return None
        try:
            rewritten = self._rewrite(payload)
        except Exception:  # noqa: BLE001 - a rewrite must never fail a turn
            self._restored = False
            return None
        if not isinstance(rewritten, dict):
            self._restored = False
            return None
        self._restored = rewritten is not payload
        return rewritten

    def _rewritten(self, body: bytes) -> bytes:
        """Apply the transport's rewrite to the CLI's request body.

        Args:
            body: The request body the CLI posted.

        Returns:
            The body to forward.
        """
        rewritten = self._rewritten_payload(body)
        if rewritten is None:
            return body
        return json.dumps(rewritten, ensure_ascii=False).encode("utf-8")

    @property
    def refusal_status(self) -> int:
        """The status of a refusal no retry can change, or ``0``.

        The turn admits one upstream request, so a repeated refusal can never
        turn into a success.  A 401 is the exception: the CLI's one allowed
        retry (an expired token) has not happened yet, so its first 401 is not
        final.
        """
        last = self.readings[-1] if self.readings else None
        status = int(getattr(last, "status", 0) or 0)
        if status < 400:
            return 0
        if status == 401 and not self._retried_after_401:
            return 0
        return status

    def _admits(self) -> bool:
        """Whether this attempt may reach the upstream."""
        if self._admitted == 0:
            self._admitted += 1
            return True
        if self._last_status == 401 and not self._retried_after_401:
            self._retried_after_401 = True
            self._admitted += 1
            return True
        return False

    async def _forward(
        self,
        target: str,
        headers: dict[str, str],
        body: bytes,
        writer: asyncio.StreamWriter,
    ) -> None:
        """Send one request upstream and copy its response back verbatim."""
        host = self._upstream.hostname or ""
        port = self._upstream.port or (443 if self._upstream.scheme == "https" else 80)
        context = _default_tls_context() if self._upstream.scheme == "https" else None
        proxy = self._proxy
        via = f" through the proxy {_proxy_label(proxy)}" if proxy else ""
        try:
            up_reader, up_writer = await asyncio.wait_for(
                self._connect(host, port, context),
                timeout=self._timeout,
            )
        except RelayError as exc:
            self._last_error = str(exc)
            raise
        except (OSError, asyncio.TimeoutError) as exc:
            # A failed certificate check lands here too, named in *exc*.
            self._last_error = f"claude_cli: cannot reach {host}{via}: {exc}"
            raise RelayError(self._last_error) from exc
        try:
            await self._exchange(target, headers, body, up_reader, up_writer, writer)
        except BaseException:
            up_writer.transport.abort()
            raise
        finally:
            up_writer.close()
            try:
                await asyncio.wait_for(up_writer.wait_closed(), timeout=self._timeout)
            except (ConnectionError, OSError, asyncio.TimeoutError):
                up_writer.transport.abort()

    # -- catalogue ----------------------------------------------------------

    async def model_entries(self) -> list[dict[str, Any]]:
        """Wait for the catalogue read and return its entries.

        Returns:
            The listing's entries, one dict per model, in server order.

        Raises:
            RelayError: The read failed.  The message names the upstream's
                status or why the request could not be built; it never
                carries a header value.
        """
        if not self._models:
            raise RelayError("claude_cli: this relay was not built for a catalogue")
        await self._models_done.wait()
        if self._models_error is not None:
            raise RelayError(self._models_error)
        return list(self._models_entries)

    async def _query_models(self, headers: dict[str, str]) -> None:
        """Read every page of the catalogue with the CLI's own headers.

        A cancelled read is an error, not an empty catalogue: ``close()``
        cancels this task when the turn ends first, and the host must not read
        that as "the account has no models".
        """
        try:
            selected = models_request_headers(headers)
            self._models_entries = await collect_model_entries(
                lambda cursor: self._read_models_page(selected, cursor)
            )
        except asyncio.CancelledError:
            self._models_error = (
                "claude_cli: the model list read was cancelled before it finished"
            )
            raise
        except Exception as exc:  # noqa: BLE001 - a failed read is a result
            self._models_error = str(exc) or exc.__class__.__name__
        finally:
            self._models_done.set()

    async def _read_models_page(
        self, headers: dict[str, str], cursor: str | None
    ) -> dict[str, Any]:
        """Read one listing page from the upstream."""
        prefix = self._upstream.path.rstrip("/")
        target = f"{prefix}{MODELS_PATH}{page_query(cursor)}"
        return await self._get_json(target, headers)

    async def _get_json(self, target: str, headers: dict[str, str]) -> dict[str, Any]:
        """Send one GET upstream and parse its JSON answer.

        The connection is the turn's own: the same proxy resolution, the same
        TLS verification against the upstream's name.

        Args:
            target: The path and query, already prefixed with the upstream's
                own path.
            headers: The selected request headers, the credential included.

        Returns:
            The parsed JSON object.

        Raises:
            RelayError: The connection failed, the status is >= 400, or the
                body is not a JSON object.
        """
        host = self._upstream.hostname or ""
        port = self._upstream.port or (443 if self._upstream.scheme == "https" else 80)
        context = _default_tls_context() if self._upstream.scheme == "https" else None
        try:
            reader, writer = await asyncio.wait_for(
                self._connect(host, port, context), timeout=self._timeout
            )
        except RelayError:
            raise
        except (OSError, asyncio.TimeoutError) as exc:
            raise RelayError(
                f"claude_cli: cannot reach {host} for the model list: {exc}"
            ) from exc
        try:
            forwarded = {
                key: value
                for key, value in headers.items()
                if key.lower() not in _HOP_BY_HOP
            }
            forwarded["host"] = host
            forwarded["accept"] = "application/json"
            forwarded["connection"] = "close"
            head = [f"GET {target} HTTP/1.1"]
            head += [f"{key}: {value}" for key, value in forwarded.items()]
            writer.write(("\r\n".join(head) + "\r\n\r\n").encode("latin-1"))
            await writer.drain()

            status_line = await _readline(reader)
            response_headers = await _read_headers(reader)
            try:
                status = int(status_line.split(" ", 2)[1])
            except (IndexError, ValueError) as exc:
                raise RelayError(
                    "claude_cli: the model list sent no status line"
                ) from exc
            raw = await _read_response_body(reader, response_headers)
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except (ConnectionError, OSError):
                pass
        if status >= 400:
            detail = _error_detail(raw)
            raise RelayError(
                f"claude_cli: the model list answered HTTP {status}"
                + (f": {detail}" if detail else "")
            )
        try:
            body = json.loads(raw)
        except ValueError as exc:
            raise RelayError(
                "claude_cli: the model list answered a non-JSON body"
            ) from exc
        if not isinstance(body, dict):
            raise RelayError("claude_cli: the model list answered a non-object")
        return body

    async def _connect(
        self, host: str, port: int, context: ssl.SSLContext | None
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        """Open the upstream connection, through the proxy when one applies.

        The TLS handshake is made against *host* itself, so the certificate is
        verified the same way whether or not a proxy carries the bytes.
        """
        if self._proxy is None:
            return await asyncio.open_connection(host, port, ssl=context)
        tunnel = asyncio.create_task(asyncio.to_thread(
            _open_tunnel, self._proxy, host, port, self._timeout
        ))
        try:
            sock = await asyncio.shield(tunnel)
        except asyncio.CancelledError:
            def close_late(task: asyncio.Task) -> None:
                try:
                    task.result().close()
                except BaseException:
                    pass
            tunnel.add_done_callback(close_late)
            raise
        try:
            return await asyncio.open_connection(
                sock=sock, ssl=context, server_hostname=host
            )
        except BaseException:
            sock.close()
            raise

    async def _exchange(
        self,
        target: str,
        headers: dict[str, str],
        body: bytes,
        up_reader: asyncio.StreamReader,
        up_writer: asyncio.StreamWriter,
        writer: asyncio.StreamWriter,
    ) -> None:
        path = target if target.startswith("/") else f"/{target}"
        prefix = self._upstream.path.rstrip("/")
        query = ""
        if "?" in path:
            path, query = path.split("?", 1)
            query = f"?{query}"
        forwarded = {
            key: value
            for key, value in headers.items()
            if key.lower() not in _HOP_BY_HOP
        }
        forwarded["host"] = self._upstream.hostname or ""
        forwarded["content-length"] = str(len(body))
        head = [f"POST {prefix}{path}{query} HTTP/1.1"]
        head += [f"{key}: {value}" for key, value in forwarded.items()]
        up_writer.write(("\r\n".join(head) + "\r\n\r\n").encode("latin-1"))
        if body:
            up_writer.write(body)
        await up_writer.drain()

        status_line = await _readline(up_reader)
        response_headers = await _read_headers(up_reader)
        try:
            status = int(status_line.split(" ", 2)[1])
        except (IndexError, ValueError) as exc:
            raise RelayError("claude_cli: the upstream sent no status line") from exc
        self._last_status = status
        self.readings.append(
            RelayReading(
                status=status,
                headers={k.lower(): v for k, v in response_headers.items()},
                restored=self._restored,
            )
        )
        out = [status_line]
        for key, value in response_headers.items():
            if key.lower() in ("connection", "transfer-encoding", "content-length"):
                continue
            out.append(f"{key}: {value}")
        if status >= 400:
            # The turn admits one upstream request, so the CLI's retry can
            # never succeed.  Say so instead of letting it back off for
            # minutes: the SDK behind the CLI honours this header.
            out.append("x-should-retry: false")
        for key in ("transfer-encoding", "content-length"):
            for name, value in response_headers.items():
                if name.lower() == key:
                    out.append(f"{key}: {value}")
        out.append("connection: close")
        writer._relay_response_started = True
        writer.write(("\r\n".join(out) + "\r\n\r\n").encode("latin-1"))
        await _copy_body(up_reader, writer, response_headers)
        await writer.drain()


async def _readline(reader: asyncio.StreamReader) -> str:
    """One CRLF-terminated line, decoded as latin-1."""
    line = await reader.readline()
    if not line:
        raise RelayError("claude_cli: the upstream closed before a status line")
    return line.decode("latin-1").rstrip("\r\n")


async def _read_response_body(
    reader: asyncio.StreamReader, headers: dict[str, str]
) -> bytes:
    """Read a response body by its framing; read to EOF when it declares none.

    The catalogue read asks for ``connection: close``, so a body without a
    ``Content-Length`` or chunked framing ends at EOF rather than being lost.
    """
    lowered = {key.lower(): value for key, value in headers.items()}
    if "chunked" in lowered.get("transfer-encoding", "").lower():
        return await _read_chunked(reader)
    length = lowered.get("content-length")
    if not length:
        return await reader.read()
    try:
        size = int(length)
    except ValueError as exc:
        raise RelayError("claude_cli: malformed Content-Length") from exc
    return await reader.readexactly(size) if size else b""


def _error_detail(raw: bytes) -> str:
    """The upstream's own error sentence, truncated, or the raw text."""
    try:
        body = json.loads(raw)
    except ValueError:
        return raw.decode("utf-8", "replace")[:200]
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict) and isinstance(error.get("message"), str):
            return error["message"][:200]
    return ""


async def _read_request(
    reader: asyncio.StreamReader,
) -> tuple[str, str, dict[str, str], bytes] | None:
    """Read one HTTP/1.1 request; ``None`` when the peer sent nothing."""
    line = await reader.readline()
    if not line:
        return None
    try:
        method, target, _version = line.decode("latin-1").split()
    except ValueError as exc:
        raise RelayError("claude_cli: malformed request line") from exc
    headers = await _read_headers(reader)
    body = await _read_body(reader, headers)
    return method, target, headers, body


async def _read_headers(reader: asyncio.StreamReader) -> dict[str, str]:
    """Read header lines until the blank one, preserving the order given."""
    headers: dict[str, str] = {}
    while True:
        line = await reader.readline()
        if not line or line in (b"\r\n", b"\n"):
            return headers
        text = line.decode("latin-1").rstrip("\r\n")
        if ":" not in text:
            continue
        name, _, value = text.partition(":")
        headers[name.strip()] = value.strip()


async def _read_body(reader: asyncio.StreamReader, headers: dict[str, str]) -> bytes:
    """Read a request body by ``Content-Length`` or chunked framing."""
    lowered = {key.lower(): value for key, value in headers.items()}
    if "chunked" in lowered.get("transfer-encoding", "").lower():
        return await _read_chunked(reader)
    length = lowered.get("content-length")
    if not length:
        return b""
    try:
        size = int(length)
    except ValueError as exc:
        raise RelayError("claude_cli: malformed Content-Length") from exc
    return await reader.readexactly(size) if size else b""


async def _read_chunked(reader: asyncio.StreamReader) -> bytes:
    """De-chunk a request body."""
    body = bytearray()
    while True:
        line = await reader.readline()
        if not line:
            raise RelayError("claude_cli: truncated chunked body")
        try:
            size = int(line.split(b";", 1)[0].strip(), 16)
        except ValueError as exc:
            raise RelayError("claude_cli: malformed chunk size") from exc
        if size == 0:
            while True:
                trailer = await reader.readline()
                if not trailer or trailer in (b"\r\n", b"\n"):
                    return bytes(body)
        body += await reader.readexactly(size)
        await reader.readexactly(2)


async def _copy_body(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    headers: dict[str, str],
) -> None:
    """Copy an upstream response body with its own framing."""
    lowered = {key.lower(): value for key, value in headers.items()}
    if "chunked" in lowered.get("transfer-encoding", "").lower():
        await _copy_chunked(reader, writer)
        return
    length = lowered.get("content-length")
    if length is not None:
        try:
            remaining = int(length)
        except ValueError:
            remaining = -1
        if remaining >= 0:
            await _copy_sized(reader, writer, remaining)
            return
    await _copy_until_eof(reader, writer)


async def _copy_chunked(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> None:
    """Copy chunk framing unchanged, streaming each payload with backpressure."""
    while True:
        line = await reader.readline()
        if not line:
            return
        writer.write(line)
        try:
            size = int(line.split(b";", 1)[0].strip(), 16)
        except ValueError:
            return
        if size == 0:
            await _copy_trailers(reader, writer)
            return
        remaining = size
        while remaining > 0:
            piece = await reader.read(min(_CHUNK, remaining))
            if not piece:
                return
            writer.write(piece)
            remaining -= len(piece)
            await writer.drain()
        writer.write(await reader.readexactly(2))
        await writer.drain()


async def _copy_trailers(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> None:
    """Copy the trailer section that ends a chunked body."""
    while True:
        trailer = await reader.readline()
        writer.write(trailer)
        if not trailer or trailer in (b"\r\n", b"\n"):
            return


async def _copy_sized(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter, remaining: int
) -> None:
    """Copy exactly *remaining* bytes."""
    while remaining:
        piece = await reader.read(min(_CHUNK, remaining))
        if not piece:
            return
        writer.write(piece)
        remaining -= len(piece)
        await writer.drain()


async def _copy_until_eof(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> None:
    """Copy until the upstream closes the connection."""
    while True:
        piece = await reader.read(_CHUNK)
        if not piece:
            return
        writer.write(piece)
        await writer.drain()


async def _reply(
    writer: asyncio.StreamWriter,
    status: int,
    body: bytes,
    *,
    content_type: str = "application/json",
) -> None:
    """Answer the peer locally, without touching the upstream."""
    reason = {
        404: "Not Found",
        429: "Too Many Requests",
        502: "Bad Gateway",
        504: "Gateway Timeout",
    }.get(status, "Error")
    head = (
        f"HTTP/1.1 {status} {reason}\r\n"
        f"content-type: {content_type}\r\n"
        f"content-length: {len(body)}\r\n"
        "connection: close\r\n\r\n"
    )
    try:
        writer.write(head.encode("latin-1") + body)
        await writer.drain()
    except (ConnectionError, OSError):
        pass
