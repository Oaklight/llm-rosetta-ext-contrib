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
Only stdlib is used; HTTP is ``urllib`` on a worker thread.
"""

from __future__ import annotations

import asyncio
import base64
import json
import urllib.error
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


def _open(req: urllib.request.Request, timeout: float):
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
        return None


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


class _SSEStream(UpstreamStream):
    def __init__(self, resp: Any, status: int) -> None:
        self.status_code = status
        self._resp = resp

    async def read_error(self) -> str:
        raw = await asyncio.to_thread(_read_capped, self._resp, 1_000_000)
        return raw.decode("utf-8", "replace")

    def __aiter__(self) -> AsyncIterator[dict[str, Any]]:
        async def gen():
            iterator = iter(self._resp)
            while True:
                line = await asyncio.to_thread(next, iterator, _SENTINEL)
                if line is _SENTINEL:
                    break
                if isinstance(line, bytes):
                    line = line.decode("utf-8", "replace")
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
            self._resp.close()

        return gen()

    async def close(self) -> None:
        try:
            self._resp.close()
        except Exception:
            pass
