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
