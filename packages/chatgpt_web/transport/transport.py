"""The ``chatgpt_web`` transport: ChatGPT's web conversation backend.

The lane speaks the ChatGPT web app's own protocol instead of the API:

* auth is the web access token the gateway's ``auth.py`` mints from a
  chatgpt.com session cookie (``Authorization: Bearer``);
* before a conversation the sentinel endpoint is asked for a chat token and
  a proof-of-work challenge, which :mod:`llm_rosetta_ext.chatgpt_web.transport.pow`
  answers;
* the request body is the web conversation payload built by
  :mod:`~llm_rosetta_ext.chatgpt_web.transport.wire` from the Open Responses
  body the gateway wrote;
* the web SSE patch stream is translated back into Open Responses events.

The web endpoints are undocumented and protected by the same client checks a
browser passes (including a TLS fingerprint this stdlib transport does not
imitate).  Expect refusals, and treat the lane as experimental.
"""

from __future__ import annotations

import asyncio
import base64
import json
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from typing import Any

from llm_rosetta.contracts.transport import (
    TransportProvider,
    UpstreamConnectionError,
    UpstreamResponse,
    UpstreamStream,
    UpstreamTransport,
)

from .pow import answer_token, requirements_token, solve_turnstile_token
from .wire import (
    RequestNotSupported,
    WebResponsesTranslator,
    build_conversation_body,
    parse_sse_payload,
)

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/141.0.0.0 Safari/537.36"
)
DEFAULT_TIMEOUT = 300.0
PROBE_PATH = "/backend-api/models?iim=false&is_gizmo=false"
_AUTH_CLAIM = "https://api.openai.com/auth"
_SENTINEL_PATH = "/backend-api/sentinel/chat-requirements"
_CONVERSATION_PATH = "/backend-api/conversation"
_SENTINEL = object()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse redirects so an auth header is never forwarded to another host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


_OPENER = urllib.request.build_opener(_NoRedirect())


class WebOptionsError(ValueError):
    """A ``transport_options`` value the chatgpt_web lane cannot use."""


@dataclass(frozen=True)
class WebOptions:
    """The validated ``transport_options`` of one chatgpt_web provider.

    Attributes:
        save_history: Let ChatGPT store the conversation (the web default).
            ``False`` sends ``history_and_training_disabled: true`` so gateway
            traffic stays out of the account's chat history.
        sentinel: Ask the sentinel endpoint for a chat token and solve its
            proof-of-work/Turnstile challenge.  ``False`` skips both headers
            (useful when the challenge format changed or in tests).
    """

    save_history: bool = False
    sentinel: bool = True


def parse_options(provider_info: TransportProvider) -> WebOptions:
    """Validate a provider's ``transport_options``."""
    raw = getattr(provider_info, "transport_options", None) or {}
    if not isinstance(raw, Mapping):
        raise WebOptionsError(
            f"Provider '{provider_info.config_name}': transport_options must "
            f"be an object, got {raw!r}"
        )
    unknown = sorted(set(raw) - {"save_history", "sentinel"})
    if unknown:
        raise WebOptionsError(
            f"Provider '{provider_info.config_name}': unknown chatgpt_web "
            f"transport option(s) {', '.join(unknown)}; accepted: save_history, "
            "sentinel"
        )
    save_history = raw.get("save_history", False)
    sentinel = raw.get("sentinel", True)
    if not isinstance(save_history, bool) or not isinstance(sentinel, bool):
        raise WebOptionsError(
            f"Provider '{provider_info.config_name}': save_history and sentinel "
            "must be true or false"
        )
    return WebOptions(save_history=save_history, sentinel=sentinel)


def _header_items(value: Any) -> list[tuple[str, str]]:
    if not isinstance(value, Mapping):
        return []
    return [
        (key, str(item))
        for key, item in value.items()
        if isinstance(key, str) and isinstance(item, (str, int, float))
    ]


def _jwt_claims(token: str) -> dict[str, Any]:
    parts = token.split(".")
    if len(parts) != 3:
        return {}
    try:
        claims = json.loads(
            base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4))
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


def _read_capped(resp: Any, limit: int = 4_000_000) -> bytes:
    raw = resp.read(limit + 1)
    return raw[:limit] if isinstance(raw, bytes) else b""


def _error_body(status: int, message: str) -> bytes:
    kind = "invalid_request_error" if status < 500 else "server_error"
    return json.dumps(
        {"error": {"type": kind, "message": message}},
        ensure_ascii=False,
    ).encode("utf-8")


class _HTTPFailure(Exception):
    """An upstream HTTP answer that is not a stream."""

    def __init__(self, status: int, body: bytes) -> None:
        super().__init__(f"HTTP {status}")
        self.status = status
        self.body = body


class ChatGPTWebTransport(UpstreamTransport):
    """Talk to ChatGPT's web conversation backend."""

    def __init__(self, *, timeout: float | None = None) -> None:
        self.timeout = (
            float(timeout)
            if isinstance(timeout, (int, float))
            and not isinstance(timeout, bool)
            and timeout > 0
            else DEFAULT_TIMEOUT
        )
        self._device_id = str(uuid.uuid4())

    # -- headers ---------------------------------------------------------
    def _headers(
        self,
        provider_info: TransportProvider,
        extra_headers: Mapping[str, Any] | None,
        *,
        accept: str,
        content_type: bool = True,
    ) -> dict[str, str]:
        headers: dict[str, str] = {"accept": accept}
        if content_type:
            headers["content-type"] = "application/json"
        headers["user-agent"] = DEFAULT_USER_AGENT
        headers["accept-language"] = "en-US,en;q=0.9"
        headers["origin"] = "https://chatgpt.com"
        headers["referer"] = "https://chatgpt.com/"
        headers["oai-language"] = "en-US"
        headers["oai-device-id"] = self._device_id
        for source in (
            getattr(provider_info, "extra_headers", None),
            getattr(provider_info, "headers", None),
            extra_headers,
        ):
            for key, value in _header_items(source):
                headers[key.lower()] = value
        auth = (
            provider_info.auth_headers()
            if callable(getattr(provider_info, "auth_headers", None))
            else {}
        )
        try:
            for key, value in _header_items(auth):
                headers[key.lower()] = value
        except Exception:
            # An unreadable credential surfaces as an upstream 401 from the
            # gateway's own error path, not as a transport crash.
            pass
        account = account_id_from_bearer(headers.get("authorization", ""))
        if account:
            headers["chatgpt-account-id"] = account
        return headers

    def _timeout_for(self, provider_info: TransportProvider) -> float:
        value = getattr(provider_info, "timeout", None)
        if (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and value > 0
        ):
            return float(value)
        return self.timeout

    def _base(self, provider_info: TransportProvider) -> str:
        base = str(getattr(provider_info, "base_url", "") or "").rstrip("/")
        return base or "https://chatgpt.com"

    # -- sentinel --------------------------------------------------------
    def _sentinel_blocking(
        self, base: str, headers: dict[str, str], timeout: float
    ) -> dict[str, str]:
        url = base + _SENTINEL_PATH
        user_agent = headers.get("user-agent", DEFAULT_USER_AGENT)
        p = requirements_token(user_agent)
        payload = json.dumps({"p": p}).encode("utf-8")

        def post(request_headers: dict[str, str]) -> tuple[int, bytes]:
            request = urllib.request.Request(
                url, data=payload, headers=request_headers, method="POST"
            )
            try:
                response = _OPENER.open(request, timeout=timeout)
            except urllib.error.HTTPError as exc:
                body = b""
                try:
                    body = exc.read(1_000_000)
                except Exception:
                    pass
                return exc.code, body
            try:
                return response.status, _read_capped(response)
            finally:
                response.close()

        status, raw = post(headers)
        if status in (403, 503):
            minimal = {
                key: value
                for key, value in headers.items()
                if key
                in (
                    "authorization",
                    "chatgpt-account-id",
                    "user-agent",
                    "accept",
                    "content-type",
                )
            }
            status, raw = post(minimal)
        if status >= 400:
            raise _HTTPFailure(status, raw)
        try:
            data = json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            raise UpstreamConnectionError(
                "ChatGPT sentinel answered non-JSON; the web protocol may have changed"
            ) from None
        if not isinstance(data, dict):
            raise UpstreamConnectionError("ChatGPT sentinel answer is not an object")

        extra: dict[str, str] = {}
        chat_token = data.get("token")
        if isinstance(chat_token, str) and chat_token:
            extra["openai-sentinel-chat-requirements-token"] = chat_token
        so_token = data.get("so_token")
        if isinstance(so_token, str) and so_token:
            extra["openai-sentinel-so-token"] = so_token
        proof = data.get("proofofwork")
        if isinstance(proof, dict) and proof.get("required"):
            seed = proof.get("seed")
            difficulty = proof.get("difficulty")
            if isinstance(seed, str) and isinstance(difficulty, str):
                proof_token = answer_token(seed, difficulty, user_agent)
                if proof_token:
                    extra["openai-sentinel-proof-token"] = proof_token
        turnstile = data.get("turnstile")
        if isinstance(turnstile, dict) and turnstile.get("required"):
            dx = turnstile.get("dx")
            if isinstance(dx, str) and dx:
                token = solve_turnstile_token(dx, p)
                if token:
                    extra["openai-sentinel-turnstile-token"] = token
        return extra

    # -- request construction --------------------------------------------
    def _prepare(
        self,
        provider_info: TransportProvider,
        body: dict[str, Any],
        extra_headers: Mapping[str, Any] | None,
    ) -> tuple[WebOptions, dict[str, Any], str, dict[str, str], float]:
        options = parse_options(provider_info)
        web_body, slug, _effort = build_conversation_body(
            body, save_history=options.save_history
        )
        headers = self._headers(
            provider_info,
            extra_headers,
            accept="text/event-stream",
            content_type=True,
        )
        return options, web_body, slug, headers, self._timeout_for(provider_info)

    def _open_blocking(
        self,
        base: str,
        options: WebOptions,
        web_body: dict[str, Any],
        headers: dict[str, str],
        timeout: float,
    ) -> Any:
        if options.sentinel:
            headers = dict(headers)
            headers.update(self._sentinel_blocking(base, headers, timeout))
        request = urllib.request.Request(
            base + _CONVERSATION_PATH,
            data=json.dumps(web_body).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            return _OPENER.open(request, timeout=timeout)
        except urllib.error.HTTPError as exc:
            body = b""
            try:
                body = exc.read(1_000_000)
            except Exception:
                pass
            raise _HTTPFailure(exc.code, body) from None
        except (urllib.error.URLError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise UpstreamConnectionError(
                f"ChatGPT web backend is unreachable: {reason}"
            ) from None

    # -- UpstreamTransport ----------------------------------------------
    async def send_streaming(
        self,
        provider_info: TransportProvider,
        url: str,
        body: dict[str, Any],
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> UpstreamStream:
        base = self._base(provider_info)
        try:
            options, web_body, slug, headers, timeout = self._prepare(
                provider_info, body, extra_headers
            )
        except RequestNotSupported as exc:
            return _BufferedStream(400, _error_body(400, str(exc)))
        except WebOptionsError as exc:
            return _BufferedStream(500, _error_body(500, str(exc)))

        try:
            response = await asyncio.to_thread(
                self._open_blocking, base, options, web_body, headers, timeout
            )
        except _HTTPFailure as exc:
            return _BufferedStream(exc.status, exc.body)

        translator = WebResponsesTranslator(slug)
        return _ResponsesStream(response, 200, translator)

    async def send(
        self,
        provider_info: TransportProvider,
        url: str,
        body: dict[str, Any],
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> UpstreamResponse:
        stream = await self.send_streaming(
            provider_info, url, body, extra_headers=extra_headers
        )
        async with stream:
            if stream.is_error:
                raw = (await stream.read_error()).encode("utf-8")
                return UpstreamResponse(
                    status_code=stream.status_code, body=None, raw_content=raw
                )
            completed: dict[str, Any] | None = None
            failed: dict[str, Any] | None = None
            async for event in stream:
                if event.get("type") == "response.completed":
                    completed = event.get("response")
                elif event.get("type") == "response.failed":
                    failed = event.get("response")
            if isinstance(completed, dict):
                return UpstreamResponse(
                    status_code=200,
                    body=completed,
                    raw_content=json.dumps(completed, ensure_ascii=False).encode(),
                )
            detail = "ChatGPT web stream ended without a completed response"
            if isinstance(failed, dict):
                error = failed.get("error")
                if isinstance(error, dict) and isinstance(error.get("message"), str):
                    detail = error["message"]
            return UpstreamResponse(
                status_code=502,
                body=None,
                raw_content=_error_body(502, detail),
            )

    async def close(self) -> None:
        return None

    # -- optional capabilities -------------------------------------------
    def _list_blocking(
        self, provider_info: TransportProvider, url: str, timeout: float
    ) -> tuple[int, bytes]:
        headers = self._headers(
            provider_info, None, accept="application/json", content_type=False
        )
        request = urllib.request.Request(url, headers=headers, method="GET")
        try:
            response = _OPENER.open(request, timeout=timeout)
        except urllib.error.HTTPError as exc:
            raw = b""
            try:
                raw = exc.read(1_000_000)
            except Exception:
                pass
            return exc.code, raw
        except (urllib.error.URLError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise UpstreamConnectionError(
                f"ChatGPT web backend is unreachable: {reason}"
            ) from None
        try:
            return response.status, _read_capped(response)
        finally:
            response.close()

    async def list_models(
        self,
        provider_info: TransportProvider,
        path: str,
        *,
        timeout: float = 10.0,
    ) -> UpstreamResponse:
        base = self._base(provider_info)
        if path.startswith(("http://", "https://")):
            url = path
        elif path.startswith("/"):
            url = base + path
        else:
            url = base + "/" + path
        try:
            status, raw = await asyncio.to_thread(
                self._list_blocking, provider_info, url, timeout
            )
        except UpstreamConnectionError:
            return UpstreamResponse(status_code=502, body=None, raw_content=b"")
        if status >= 400:
            return UpstreamResponse(status_code=status, body=None, raw_content=raw)
        try:
            parsed = json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            return UpstreamResponse(status_code=status, body=None, raw_content=raw)
        if isinstance(parsed, dict) and isinstance(parsed.get("models"), list):
            data = []
            for entry in parsed["models"]:
                if not isinstance(entry, dict):
                    continue
                slug = entry.get("slug") or entry.get("id")
                if isinstance(slug, str) and slug:
                    data.append({**entry, "id": slug})
            body = {**parsed, "data": data}
            return UpstreamResponse(status_code=status, body=body, raw_content=raw)
        if isinstance(parsed, dict) and isinstance(parsed.get("data"), list):
            return UpstreamResponse(status_code=status, body=parsed, raw_content=raw)
        return UpstreamResponse(status_code=status, body=None, raw_content=raw)

    def _probe_blocking(self, provider_info: TransportProvider) -> dict[str, Any]:
        base = self._base(provider_info)
        url = base + PROBE_PATH
        try:
            status, raw = self._list_blocking(
                provider_info, url, min(self._timeout_for(provider_info), 20.0)
            )
        except Exception as exc:  # noqa: BLE001 - a failed probe is a result
            return {
                "transport": "chatgpt_web",
                "reachable": False,
                "ok": False,
                "error": f"the ChatGPT web backend is unreachable: {exc}",
            }
        if status in (401, 403):
            return {
                "transport": "chatgpt_web",
                "reachable": True,
                "ok": False,
                "needs_sign_in": True,
                "error": f"the ChatGPT web backend answered HTTP {status}",
            }
        if status >= 400:
            return {
                "transport": "chatgpt_web",
                "reachable": True,
                "ok": False,
                "error": f"the ChatGPT web backend answered HTTP {status}",
            }
        count = None
        try:
            doc = json.loads(raw.decode("utf-8", "replace"))
            models = doc.get("models") if isinstance(doc, dict) else None
            count = len(models) if isinstance(models, list) else None
        except ValueError:
            pass
        result: dict[str, Any] = {
            "transport": "chatgpt_web",
            "reachable": True,
            "ok": True,
        }
        if count is not None:
            result["models"] = count
        return result

    async def probe_provider(self, provider_info: TransportProvider) -> dict[str, Any]:
        return await asyncio.to_thread(self._probe_blocking, provider_info)


class _BufferedStream(UpstreamStream):
    """An upstream answer already read: replays as an error stream."""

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


class _ResponsesStream(UpstreamStream):
    """Open Responses events translated from the web SSE stream.

    The HTTP response is read on one worker thread (blocking on the socket)
    and decoded by :class:`WebResponsesTranslator` there; the event loop only
    consumes translated events.
    """

    def __init__(
        self, resp: Any, status: int, translator: WebResponsesTranslator
    ) -> None:
        self.status_code = status
        self._resp = resp
        self._translator = translator

    async def read_error(self) -> str:
        raw = await asyncio.to_thread(_read_capped, self._resp, 1_000_000)
        return raw.decode("utf-8", "replace")

    def _stop(self) -> None:
        try:
            self._resp.close()
        except Exception:
            pass

    def __aiter__(self) -> AsyncIterator[dict[str, Any]]:
        async def gen():
            translator = self._translator
            for event in translator.start_events():
                yield event
            loop = asyncio.get_running_loop()
            queue: asyncio.Queue = asyncio.Queue()
            stopped = threading.Event()

            def put(item: Any) -> None:
                try:
                    loop.call_soon_threadsafe(queue.put_nowait, item)
                except RuntimeError:
                    pass

            def pump() -> None:
                try:
                    for line in self._resp:
                        text = (
                            line.decode("utf-8", "replace")
                            if isinstance(line, bytes)
                            else line
                        )
                        stripped = text.strip()
                        if (
                            stripped.startswith("data:")
                            and stripped[5:].strip() == "[DONE]"
                        ):
                            break
                        raw = parse_sse_payload(text)
                        if raw is None:
                            continue
                        for event in translator.feed(raw):
                            put(("event", event))
                        if translator.finished or translator.failed:
                            break
                    if not translator.finished and not translator.failed:
                        for event in translator.finish():
                            put(("event", event))
                except BaseException as exc:  # noqa: BLE001 - handed to the consumer
                    if not stopped.is_set():
                        put(("error", exc))
                    return
                put(_SENTINEL)

            item: Any = None
            threading.Thread(target=pump, name="chatgpt-web-sse", daemon=True).start()
            try:
                while True:
                    item = await queue.get()
                    if item is _SENTINEL:
                        break
                    kind, payload = item
                    if kind == "error":
                        message = f"ChatGPT web stream failed: {type(payload).__name__}"
                        if isinstance(payload, UpstreamConnectionError):
                            message = str(payload)
                        for event in translator.fail(message):
                            yield event
                        break
                    yield payload
                self._stop()
            finally:
                stopped.set()
                if item is not _SENTINEL:
                    self._stop()

        return gen()

    async def close(self) -> None:
        self._stop()
