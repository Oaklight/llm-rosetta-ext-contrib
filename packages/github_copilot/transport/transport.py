"""The ``fim_bridge`` transport: FIM SSE -> standard Chat Completions.

The gateway builds one transport instance per provider, but each call to
:meth:`send_streaming` or :meth:`send` creates its own buffers and adapter
state.  That is what lets prompt-level JSON tool calls become standard
Chat Completions ``tool_calls`` (streaming deltas and full bodies) without
pretending the upstream has native tool calling, and lets forged role
delimiters be neutralized without cross-request shared state.
"""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
import urllib.error
import urllib.request
from collections.abc import AsyncIterator, Mapping
from typing import Any

from llm_rosetta.contracts.transport import (
    TransportProvider,
    UpstreamConnectionError,
    UpstreamResponse,
    UpstreamStream,
    UpstreamTimeoutError,
    UpstreamTransport,
)

from .adapter import (
    DEFAULT_MODEL,
    META_KEY,
    build_nonstream,
    iter_stream_chunks,
    plan_response,
    preflight_error,
)

_FINGERPRINT_DEFAULTS = {
    "openai-intent": "copilot-ghost",
    "copilot-integration-id": "vscode-chat",
    "editor-version": "vscode/1.104.3",
    "editor-plugin-version": "copilot-chat/0.26.7",
    "user-agent": "GitHubCopilotChat/0.26.7",
    "x-github-api-version": "2025-04-01",
    "x-vscode-user-agent-library-version": "electron-fetch",
}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


def _header_items(source: Any) -> list[tuple[str, str]]:
    if isinstance(source, Mapping):
        return [(str(k), str(v)) for k, v in source.items() if isinstance(k, str)]
    if callable(source):
        try:
            value = source()
        except Exception:
            return []
        if isinstance(value, Mapping):
            return [(str(k), str(v)) for k, v in value.items() if isinstance(k, str)]
    return []


def _scrub(text: str, headers: Mapping[str, str]) -> str:
    for key, value in headers.items():
        if key.lower() in {"authorization", "x-api-key", "api-key"} and value:
            text = text.replace(value, "<redacted>")
            if value.lower().startswith("bearer "):
                text = text.replace(value[7:], "<redacted>")
    return text


def _parse_sse_or_json(raw: bytes, content_type: str) -> tuple[str, str | None]:
    text = raw.decode("utf-8", "replace")
    texts: list[str] = []
    finish: str | None = None
    if "text/event-stream" in content_type or "data:" in text:
        for line in text.splitlines():
            line = line.strip()
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                break
            try:
                obj = json.loads(payload)
            except Exception:
                continue
            if not isinstance(obj, dict):
                continue
            for choice in obj.get("choices") or []:
                if not isinstance(choice, dict):
                    continue
                if choice.get("index", 0) not in (0, None):
                    continue
                piece = choice.get("text")
                if piece is None and isinstance(choice.get("delta"), dict):
                    piece = choice["delta"].get("content")
                if isinstance(piece, str):
                    texts.append(piece)
                if choice.get("finish_reason") is not None:
                    finish = str(choice["finish_reason"])
        return "".join(texts), finish
    try:
        obj = json.loads(text)
    except Exception:
        return text, None
    if isinstance(obj, dict):
        for choice in obj.get("choices") or []:
            if not isinstance(choice, dict):
                continue
            if choice.get("index", 0) not in (0, None):
                continue
            piece = choice.get("text")
            if piece is None and isinstance(choice.get("message"), dict):
                piece = choice["message"].get("content")
            if isinstance(piece, str):
                texts.append(piece)
            if choice.get("finish_reason") is not None:
                finish = str(choice["finish_reason"])
    return "".join(texts), finish


def _post_sync(
    url: str,
    body: dict[str, Any],
    headers: dict[str, str],
    timeout: float,
) -> tuple[int, str, bytes]:
    data = json.dumps(body).encode("utf-8")
    request = urllib.request.Request(url, data=data, headers=headers, method="POST")
    opener = urllib.request.build_opener(_NoRedirect())
    try:
        with opener.open(request, timeout=timeout) as response:
            return (
                int(response.status),
                response.headers.get("content-type", ""),
                response.read(2_000_000),
            )
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read(300_000)
        except Exception:
            raw = b""
        return (
            int(exc.code),
            exc.headers.get("content-type", "") if exc.headers else "",
            raw,
        )
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        message = _scrub(f"FIM upstream connection failed: {reason}", headers)
        if isinstance(reason, (TimeoutError, socket.timeout)):
            raise UpstreamTimeoutError(message) from exc
        raise UpstreamConnectionError(message) from exc
    except (TimeoutError, socket.timeout) as exc:
        raise UpstreamTimeoutError(
            _scrub(f"FIM upstream timeout: {exc}", headers)
        ) from exc


def _get_sync(
    url: str,
    headers: dict[str, str],
    timeout: float,
) -> tuple[int, bytes]:
    request = urllib.request.Request(url, headers=headers, method="GET")
    opener = urllib.request.build_opener(_NoRedirect())
    try:
        with opener.open(request, timeout=timeout) as response:
            return int(response.status), response.read(2_000_000)
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read(300_000)
        except Exception:
            raw = b""
        return int(exc.code), raw
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        message = _scrub(f"FIM upstream connection failed: {reason}", headers)
        if isinstance(reason, (TimeoutError, socket.timeout)):
            raise UpstreamTimeoutError(message) from exc
        raise UpstreamConnectionError(message) from exc
    except (TimeoutError, socket.timeout) as exc:
        raise UpstreamTimeoutError(
            _scrub(f"FIM upstream timeout: {exc}", headers)
        ) from exc


#: The Copilot account/model plane; the FIM lane's own host serves only the
#: completion route, while the credential and model roster live here.
MODELS_URL = "https://api.githubcopilot.com/models"


class _FIMBufferStream(UpstreamStream):
    def __init__(
        self,
        status_code: int,
        chunks: list[dict[str, Any]] | None = None,
        error_text: str = "",
    ) -> None:
        self.status_code = status_code
        self._chunks = chunks or []
        self._error_text = error_text

    async def read_error(self) -> str:
        return self._error_text

    def __aiter__(self) -> AsyncIterator[dict[str, Any]]:
        async def gen() -> AsyncIterator[dict[str, Any]]:
            for chunk in self._chunks:
                yield chunk

        return gen()

    async def close(self) -> None:
        return None


class FIMBridgeTransport(UpstreamTransport):
    """Bridge the FIM SSE endpoint to standard Chat Completions responses."""

    def __init__(self, *, timeout: float | None = None) -> None:
        self.timeout = (
            timeout if isinstance(timeout, (int, float)) and timeout > 0 else 40.0
        )

    def _build_headers(
        self,
        provider_info: TransportProvider,
        extra_headers: Mapping[str, str] | None,
    ) -> dict[str, str]:
        headers: dict[str, str] = {
            "content-type": "application/json",
            "accept": "text/event-stream",
        }
        # Mirror the host HTTP transport: request-scoped headers first, then
        # shim-declared static fingerprint headers (they must win over a
        # forwarded client User-Agent), then auth/session/request headers.
        for key, item in _header_items(extra_headers):
            headers[key] = item
        for attr in ("extra_headers", "headers", "static_headers"):
            value = getattr(provider_info, attr, None)
            for key, item in _header_items(value):
                headers[key] = item
        for attr in ("auth_headers", "session_headers", "request_headers"):
            value = getattr(provider_info, attr, None)
            for key, item in _header_items(value):
                headers[key] = item
        # A client-supplied session id is forwarded verbatim, as the host
        # HTTP transport does.
        session_header = getattr(provider_info, "session_header", None)
        if (
            isinstance(session_header, str)
            and session_header
            and isinstance(extra_headers, Mapping)
            and session_header in extra_headers
        ):
            headers[session_header] = extra_headers[session_header]
        lower = {key.lower() for key in headers}
        for key, value in _FINGERPRINT_DEFAULTS.items():
            if key.lower() not in lower:
                headers[key] = value
        return headers

    @staticmethod
    def _split_request(
        body: dict[str, Any],
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        clean = dict(body)
        raw_meta = clean.pop(META_KEY, None)
        meta = dict(raw_meta) if isinstance(raw_meta, Mapping) else {}
        clean["stream"] = True
        return clean, meta

    async def _call(
        self,
        provider_info: TransportProvider,
        url: str,
        body: dict[str, Any],
        extra_headers: dict[str, str] | None,
    ) -> tuple[dict[str, Any], dict[str, Any], int, str, bytes, dict[str, str], float]:
        clean, meta = self._split_request(body)
        blocked = preflight_error(meta)
        if blocked is not None:
            payload = json.dumps(
                {"error": blocked["error"]}, ensure_ascii=False
            ).encode()
            return (
                clean,
                meta,
                int(blocked.get("status_code", 400)),
                "application/json",
                payload,
                {},
                0.0,
            )
        headers = self._build_headers(provider_info, extra_headers)
        timeout = self.timeout
        provider_timeout = getattr(provider_info, "timeout", None)
        if isinstance(provider_timeout, (int, float)) and provider_timeout > 0:
            timeout = float(provider_timeout)
        t0 = time.perf_counter()
        status, content_type, raw = await asyncio.to_thread(
            _post_sync, url, clean, headers, timeout
        )
        return clean, meta, status, content_type, raw, headers, time.perf_counter() - t0

    @staticmethod
    def _response_identity(meta: Mapping[str, Any]) -> tuple[str, str]:
        model = (
            meta.get("model")
            if isinstance(meta.get("model"), str) and meta.get("model")
            else DEFAULT_MODEL
        )
        nonce = (
            meta.get("nonce")
            if isinstance(meta.get("nonce"), str) and meta.get("nonce")
            else None
        )
        response_id = (
            f"chatcmpl-fim-{nonce}" if nonce else f"chatcmpl-fim-{time.time_ns()}"
        )
        return response_id, model

    async def send(
        self,
        provider_info: TransportProvider,
        url: str,
        body: dict[str, Any],
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> UpstreamResponse:
        _, meta, status, content_type, raw, headers, _ = await self._call(
            provider_info, url, body, extra_headers
        )
        if status >= 400:
            return UpstreamResponse(
                status_code=status,
                body=None,
                raw_content=_scrub(raw.decode("utf-8", "replace"), headers).encode(),
            )
        text, finish = _parse_sse_or_json(raw, content_type)
        plan = plan_response(text, meta, upstream_finish=finish)
        if plan.get("kind") == "error":
            payload = {"error": plan["error"]}
            return UpstreamResponse(
                status_code=int(plan.get("status_code", 400)),
                body=None,
                raw_content=json.dumps(payload, ensure_ascii=False).encode(),
            )
        response_id, model = self._response_identity(meta)
        response_body = build_nonstream(
            plan, response_id=response_id, model=model, created=int(time.time())
        )
        return UpstreamResponse(
            status_code=200,
            body=response_body,
            raw_content=json.dumps(response_body, ensure_ascii=False).encode(),
        )

    async def send_streaming(
        self,
        provider_info: TransportProvider,
        url: str,
        body: dict[str, Any],
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> UpstreamStream:
        _, meta, status, content_type, raw, headers, _ = await self._call(
            provider_info, url, body, extra_headers
        )
        if status >= 400:
            error_text = _scrub(raw.decode("utf-8", "replace"), headers)
            return _FIMBufferStream(status, [], error_text)
        text, finish = _parse_sse_or_json(raw, content_type)
        plan = plan_response(text, meta, upstream_finish=finish)
        if plan.get("kind") == "error":
            payload = json.dumps({"error": plan["error"]}, ensure_ascii=False)
            return _FIMBufferStream(int(plan.get("status_code", 400)), [], payload)
        response_id, model = self._response_identity(meta)
        chunks = list(
            iter_stream_chunks(
                plan,
                response_id=response_id,
                model=model,
                created=int(time.time()),
            )
        )
        return _FIMBufferStream(200, chunks)

    # -- model listing and the panel's credential test -----------------
    def _list_headers(self, provider_info: TransportProvider) -> dict[str, str]:
        headers = self._build_headers(provider_info, None)
        headers["accept"] = "application/json"
        headers.pop("content-type", None)
        return headers

    def _list_sync(self, provider_info: TransportProvider, url: str, timeout: float):
        return _get_sync(url, self._list_headers(provider_info), timeout)

    async def list_models(
        self, provider_info: TransportProvider, path: str, *, timeout: float = 10.0
    ) -> UpstreamResponse:
        """Read the Copilot account's model listing with this lane's credential."""
        if path.startswith(("http://", "https://")):
            url = path
        else:
            base = str(getattr(provider_info, "base_url", "") or "").rstrip("/")
            url = base + (path if path.startswith("/") else "/" + path)
        status, raw = await asyncio.to_thread(
            self._list_sync, provider_info, url, timeout
        )
        body: dict[str, Any] | None = None
        if status < 400:
            try:
                parsed = json.loads(raw)
            except ValueError:
                parsed = None
            if isinstance(parsed, dict):
                body = parsed
        return UpstreamResponse(status_code=status, body=body, raw_content=raw)

    def _probe_sync(self, provider_info: TransportProvider) -> dict[str, Any]:
        url = getattr(provider_info, "models_path", None) or MODELS_URL
        try:
            status, raw = _get_sync(
                url, self._list_headers(provider_info), min(self.timeout, 20.0)
            )
        except Exception as exc:  # noqa: BLE001 - a failed probe is a result
            return {
                "transport": "fim_bridge",
                "reachable": False,
                "ok": False,
                "error": f"the Copilot API is unreachable: {exc}",
            }
        if status in (401, 403):
            return {
                "transport": "fim_bridge",
                "reachable": True,
                "ok": False,
                "needs_sign_in": True,
                "error": f"the Copilot API answered HTTP {status}",
            }
        if status >= 400:
            return {
                "transport": "fim_bridge",
                "reachable": True,
                "ok": False,
                "error": f"the Copilot API answered HTTP {status}",
            }
        count = None
        try:
            parsed = json.loads(raw)
            data = parsed.get("data") if isinstance(parsed, dict) else None
            count = len(data) if isinstance(data, list) else None
        except ValueError:
            pass
        result: dict[str, Any] = {
            "transport": "fim_bridge",
            "reachable": True,
            "ok": True,
            "agent": {"name": "GitHub Copilot API"},
        }
        if count is not None:
            result["models"] = count
        return result

    async def probe_provider(self, provider_info: TransportProvider) -> dict[str, Any]:
        """Check the credential against the Copilot model listing (read-only)."""
        return await asyncio.to_thread(self._probe_sync, provider_info)

    async def close(self) -> None:
        return None


# ---------------------------------------------------------------------------
# Native Chat Completions transport: dynamic Copilot headers
# ---------------------------------------------------------------------------

#: Fingerprint defaults for the native conversation-panel lane.  The vendor
#: manifest's static headers normally supply these; the defaults only fill a
#: gap so a leaf cannot go out with no editor shape at all.
_CHAT_FINGERPRINT_DEFAULTS = {
    "openai-intent": "conversation-panel",
    "copilot-integration-id": "vscode-chat",
    "editor-version": "vscode/1.104.3",
    "editor-plugin-version": "copilot-chat/0.26.7",
    "user-agent": "GitHubCopilotChat/0.26.7",
    "x-github-api-version": "2025-04-01",
    "x-vscode-user-agent-library-version": "electron-fetch",
}

VISION_HEADER = "Copilot-Vision-Request"
INITIATOR_HEADER = "X-Initiator"
_IMAGE_PART_TYPES = frozenset({"image_url", "input_image", "image"})


def request_has_image(body: Mapping[str, Any] | Any) -> bool:
    """Whether any message carries an image content part."""
    if not isinstance(body, Mapping):
        return False
    messages = body.get("messages")
    if not isinstance(messages, list):
        return False
    for message in messages:
        if not isinstance(message, Mapping):
            continue
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for part in content:
            part_type = part.get("type") if isinstance(part, Mapping) else None
            if isinstance(part_type, str) and part_type in _IMAGE_PART_TYPES:
                return True
    return False


def request_initiator(body: Mapping[str, Any] | Any) -> str:
    """``agent`` when the newest turn is an assistant/tool message, else ``user``.

    Matches the newer ``copilot-api`` rule: only the last message decides, so
    a user message after assistant history is still attributed to the user.
    """
    if not isinstance(body, Mapping):
        return "user"
    messages = body.get("messages")
    if isinstance(messages, list) and messages:
        last = messages[-1]
        if isinstance(last, Mapping) and last.get("role") in ("assistant", "tool"):
            return "agent"
    return "user"


def _set_header(headers: dict[str, str], name: str, value: str) -> None:
    """Set a header, replacing any differently-cased existing spelling."""
    lower = name.lower()
    for key in [key for key in headers if key.lower() == lower]:
        del headers[key]
    headers[name] = value


def _chat_post_sync(
    url: str,
    body: dict[str, Any],
    headers: dict[str, str],
    timeout: float,
) -> tuple[int, str, bytes]:
    data = json.dumps(body).encode("utf-8")
    request = urllib.request.Request(url, data=data, headers=headers, method="POST")
    opener = urllib.request.build_opener(_NoRedirect())
    try:
        with opener.open(request, timeout=timeout) as response:
            return (
                int(response.status),
                response.headers.get("content-type", ""),
                response.read(4_000_000),
            )
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read(300_000)
        except Exception:
            raw = b""
        return (
            int(exc.code),
            exc.headers.get("content-type", "") if exc.headers else "",
            raw,
        )
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        message = _scrub(f"Copilot upstream connection failed: {reason}", headers)
        if isinstance(reason, (TimeoutError, socket.timeout)):
            raise UpstreamTimeoutError(message) from exc
        raise UpstreamConnectionError(message) from exc
    except (TimeoutError, socket.timeout) as exc:
        raise UpstreamTimeoutError(
            _scrub(f"Copilot upstream timeout: {exc}", headers)
        ) from exc


def _open_stream_sync(
    url: str,
    body: dict[str, Any],
    headers: dict[str, str],
    timeout: float,
) -> tuple[int, str, Any, bytes]:
    """Open an upstream POST; returns ``(status, content_type, response, raw_error)``."""
    data = json.dumps(body).encode("utf-8")
    request = urllib.request.Request(url, data=data, headers=headers, method="POST")
    opener = urllib.request.build_opener(_NoRedirect())
    try:
        response = opener.open(request, timeout=timeout)
        content_type = response.headers.get("content-type", "")
        return int(getattr(response, "status", 200)), content_type, response, b""
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read(300_000)
        except Exception:
            raw = b""
        content_type = exc.headers.get("content-type", "") if exc.headers else ""
        return int(exc.code), content_type, None, raw
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        message = _scrub(f"Copilot upstream connection failed: {reason}", headers)
        if isinstance(reason, (TimeoutError, socket.timeout)):
            raise UpstreamTimeoutError(message) from exc
        raise UpstreamConnectionError(message) from exc
    except (TimeoutError, socket.timeout) as exc:
        raise UpstreamTimeoutError(
            _scrub(f"Copilot upstream timeout: {exc}", headers)
        ) from exc


class _CopilotHTTPStream(UpstreamStream):
    """SSE stream fed by a reader thread into an asyncio queue."""

    def __init__(
        self,
        status_code: int,
        *,
        queue: asyncio.Queue[tuple[str, Any]] | None = None,
        error_text: str = "",
        response: Any = None,
        closed: threading.Event | None = None,
        scrub_headers: Mapping[str, str] | None = None,
    ) -> None:
        self.status_code = status_code
        self._queue = queue
        self._error_text = error_text
        self._response = response
        self._closed = closed or threading.Event()
        self._scrub_headers = scrub_headers or {}

    async def read_error(self) -> str:
        return self._error_text

    def __aiter__(self) -> AsyncIterator[dict[str, Any]]:
        return self._iterate()

    async def _iterate(self) -> AsyncIterator[dict[str, Any]]:
        if self._queue is None:
            return
        while True:
            kind, payload = await self._queue.get()
            if kind == "chunk":
                yield payload
            elif kind == "error":
                text = _scrub(str(payload), self._scrub_headers)
                if isinstance(payload, (TimeoutError, socket.timeout)):
                    raise UpstreamTimeoutError(text)
                raise UpstreamConnectionError(text)
            else:
                return

    async def close(self) -> None:
        self._closed.set()
        response = self._response
        self._response = None
        if response is not None:
            try:
                await asyncio.to_thread(response.close)
            except Exception:  # noqa: BLE001 - closing a dead stream is best effort
                pass


class CopilotHTTPTransport(UpstreamTransport):
    """HTTP/SSE transport for the native Copilot Chat Completions lane.

    Same wire behavior as the host HTTP transport, plus the two Copilot
    headers that depend on the request body:

    * ``Copilot-Vision-Request: true`` when any message carries an image part;
    * ``X-Initiator: agent`` when the newest message is an ``assistant`` or
      ``tool`` turn, otherwise ``user``.
    """

    def __init__(self, *, timeout: float | None = None) -> None:
        self.timeout = (
            timeout if isinstance(timeout, (int, float)) and timeout > 0 else 300.0
        )

    def _effective_timeout(self, provider_info: TransportProvider) -> float:
        provider_timeout = getattr(provider_info, "timeout", None)
        if isinstance(provider_timeout, (int, float)) and provider_timeout > 0:
            return float(provider_timeout)
        return self.timeout

    def _static_headers(
        self,
        provider_info: TransportProvider,
        extra_headers: Mapping[str, str] | None,
    ) -> dict[str, str]:
        headers: dict[str, str] = {
            "content-type": "application/json",
            "accept": "application/json",
        }
        # Mirror the host HTTP transport: forwarded request headers first,
        # static fingerprint headers next, auth/session/request headers last.
        for key, item in _header_items(extra_headers):
            headers[key] = item
        for attr in ("extra_headers", "headers", "static_headers"):
            value = getattr(provider_info, attr, None)
            for key, item in _header_items(value):
                headers[key] = item
        for attr in ("auth_headers", "session_headers", "request_headers"):
            value = getattr(provider_info, attr, None)
            for key, item in _header_items(value):
                headers[key] = item
        session_header = getattr(provider_info, "session_header", None)
        if (
            isinstance(session_header, str)
            and session_header
            and isinstance(extra_headers, Mapping)
            and session_header in extra_headers
        ):
            headers[session_header] = extra_headers[session_header]
        lower = {key.lower() for key in headers}
        for key, value in _CHAT_FINGERPRINT_DEFAULTS.items():
            if key.lower() not in lower:
                headers[key] = value
        return headers

    def _build_headers(
        self,
        provider_info: TransportProvider,
        extra_headers: Mapping[str, str] | None,
        body: Mapping[str, Any] | Any,
    ) -> dict[str, str]:
        headers = self._static_headers(provider_info, extra_headers)
        _set_header(headers, INITIATOR_HEADER, request_initiator(body))
        if request_has_image(body):
            _set_header(headers, VISION_HEADER, "true")
        return headers

    async def send(
        self,
        provider_info: TransportProvider,
        url: str,
        body: dict[str, Any],
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> UpstreamResponse:
        headers = self._build_headers(provider_info, extra_headers, body)
        timeout = self._effective_timeout(provider_info)
        status, _, raw = await asyncio.to_thread(
            _chat_post_sync, url, body, headers, timeout
        )
        if status >= 400:
            scrubbed = _scrub(raw.decode("utf-8", "replace"), headers).encode()
            return UpstreamResponse(
                status_code=status, body=None, raw_content=scrubbed
            )
        parsed: dict[str, Any] | None = None
        try:
            value = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            value = None
        if isinstance(value, dict):
            parsed = value
        return UpstreamResponse(
            status_code=status, body=parsed, raw_content=raw
        )

    async def send_streaming(
        self,
        provider_info: TransportProvider,
        url: str,
        body: dict[str, Any],
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> UpstreamStream:
        headers = self._build_headers(provider_info, extra_headers, body)
        timeout = self._effective_timeout(provider_info)
        status, _content_type, response, raw = await asyncio.to_thread(
            _open_stream_sync, url, body, headers, timeout
        )
        if status >= 400:
            error_text = _scrub(raw.decode("utf-8", "replace"), headers)
            if response is not None:
                try:
                    response.close()
                except Exception:  # noqa: BLE001
                    pass
            return _CopilotHTTPStream(status, error_text=error_text)

        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()
        closed = threading.Event()

        def put(item: tuple[str, Any]) -> None:
            try:
                loop.call_soon_threadsafe(queue.put_nowait, item)
            except RuntimeError:
                # The consuming loop is gone; nothing to deliver.
                pass

        def reader() -> None:
            try:
                for raw_line in response:
                    if closed.is_set():
                        break
                    line = raw_line.decode("utf-8", "replace").strip()
                    if not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if not payload:
                        continue
                    if payload == "[DONE]":
                        break
                    try:
                        chunk = json.loads(payload)
                    except ValueError:
                        continue
                    if isinstance(chunk, dict):
                        put(("chunk", chunk))
            except Exception as exc:  # noqa: BLE001 - relayed to the consumer
                put(("error", exc))
            finally:
                try:
                    response.close()
                except Exception:  # noqa: BLE001
                    pass
                put(("done", None))

        threading.Thread(
            target=reader, name="copilot-chat-sse", daemon=True
        ).start()
        return _CopilotHTTPStream(
            status,
            queue=queue,
            response=response,
            closed=closed,
            scrub_headers=headers,
        )

    # -- model listing and the panel's credential test -----------------
    def _list_headers(self, provider_info: TransportProvider) -> dict[str, str]:
        headers = self._static_headers(provider_info, None)
        headers["accept"] = "application/json"
        headers.pop("content-type", None)
        return headers

    async def list_models(
        self, provider_info: TransportProvider, path: str, *, timeout: float = 10.0
    ) -> UpstreamResponse:
        """Read the Copilot account's model listing with this lane's credential."""
        if path.startswith(("http://", "https://")):
            url = path
        else:
            base = str(getattr(provider_info, "base_url", "") or "").rstrip("/")
            url = base + (path if path.startswith("/") else "/" + path)
        status, raw = await asyncio.to_thread(
            _get_sync, url, self._list_headers(provider_info), timeout
        )
        body: dict[str, Any] | None = None
        if status < 400:
            try:
                parsed = json.loads(raw)
            except ValueError:
                parsed = None
            if isinstance(parsed, dict):
                body = parsed
        return UpstreamResponse(status_code=status, body=body, raw_content=raw)

    def _probe_sync(self, provider_info: TransportProvider) -> dict[str, Any]:
        url = getattr(provider_info, "models_path", None) or MODELS_URL
        try:
            status, raw = _get_sync(
                url, self._list_headers(provider_info), min(self.timeout, 20.0)
            )
        except Exception as exc:  # noqa: BLE001 - a failed probe is a result
            return {
                "transport": "copilot_http",
                "reachable": False,
                "ok": False,
                "error": f"the Copilot API is unreachable: {exc}",
            }
        if status in (401, 403):
            return {
                "transport": "copilot_http",
                "reachable": True,
                "ok": False,
                "needs_sign_in": True,
                "error": f"the Copilot API answered HTTP {status}",
            }
        if status >= 400:
            return {
                "transport": "copilot_http",
                "reachable": True,
                "ok": False,
                "error": f"the Copilot API answered HTTP {status}",
            }
        count = None
        try:
            parsed = json.loads(raw)
            data = parsed.get("data") if isinstance(parsed, dict) else None
            count = len(data) if isinstance(data, list) else None
        except ValueError:
            pass
        result: dict[str, Any] = {
            "transport": "copilot_http",
            "reachable": True,
            "ok": True,
            "agent": {"name": "GitHub Copilot API"},
        }
        if count is not None:
            result["models"] = count
        return result

    async def probe_provider(self, provider_info: TransportProvider) -> dict[str, Any]:
        """Check the credential against the Copilot model listing (read-only)."""
        return await asyncio.to_thread(self._probe_sync, provider_info)

    async def close(self) -> None:
        return None
