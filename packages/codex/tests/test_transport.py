"""The Codex transport: header injection and SSE handling."""

from __future__ import annotations

import asyncio
import base64
import json

from llm_rosetta.contracts.transport import UpstreamResponse

from llm_rosetta_ext.codex.transport import transport as transport_module
from llm_rosetta_ext.codex.transport.transport import (
    CodexTransport,
    account_id_from_bearer,
)


def _jwt(claims: dict) -> str:
    raw = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
    header = (
        base64.urlsafe_b64encode(json.dumps({"alg": "RS256"}).encode())
        .rstrip(b"=")
        .decode()
    )
    return f"{header}.{raw}.sig"


ACCESS = _jwt({"https://api.openai.com/auth": {"chatgpt_account_id": "acct-7"}})


class _Provider:
    extra_headers = {
        "openai-beta": "responses=experimental",
        "originator": "codex_cli_rs",
    }
    timeout = None
    session_header = None
    session_id = None

    def auth_headers(self):
        return {"authorization": f"Bearer {ACCESS}"}


class _Resp:
    def __init__(self, status, body=b"", headers=None, lines=()):
        self.status = status
        self._body = body
        self.headers = headers or {"content-type": "application/json"}
        self._lines = list(lines)

    def read(self, *args):
        return self._body

    def __iter__(self):
        return iter(self._lines)

    def close(self):
        pass


def _sse_lines(events):
    lines = []
    for event in events:
        lines.append(f"data: {json.dumps(event)}\n".encode())
        lines.append(b"\n")
    lines.append(b"data: [DONE]\n")
    return lines


def _sse_bytes(events):
    return b"".join(_sse_lines(events))


def test_account_id_is_read_from_the_bearer_token():
    assert account_id_from_bearer(f"Bearer {ACCESS}") == "acct-7"
    assert account_id_from_bearer("") is None
    assert account_id_from_bearer("Bearer not-a-jwt") is None


def test_headers_merge_and_carry_the_account_id():
    t = CodexTransport()
    provider = _Provider()
    headers = t._headers(provider, {"x-forwarded": "yes"})
    assert headers["chatgpt-account-id"] == "acct-7"
    assert headers["originator"] == "codex_cli_rs"
    assert headers["x-forwarded"] == "yes"
    assert headers["authorization"] == f"Bearer {ACCESS}"


def test_send_forces_stream_and_returns_completed_response(monkeypatch):
    events = [
        {"type": "response.created", "response": {"id": "resp_1"}},
        {
            "type": "response.completed",
            "response": {"id": "resp_1", "status": "completed"},
        },
    ]
    seen = {}

    def fake_open(req, timeout):
        seen["body"] = json.loads(req.data)
        return _Resp(
            200, body=_sse_bytes(events), headers={"content-type": "text/event-stream"}
        )

    monkeypatch.setattr(transport_module, "_open", fake_open)
    t = CodexTransport()
    result = asyncio.run(
        t.send(
            _Provider(),
            "https://chatgpt.com/backend-api/codex/responses",
            {"model": "gpt-5"},
        )
    )
    assert seen["body"]["stream"] is True
    assert isinstance(result, UpstreamResponse)
    assert result.body["id"] == "resp_1"


def test_send_streaming_yields_events_and_skips_done(monkeypatch):
    events = [
        {"type": "response.created", "response": {"id": "resp_1"}},
        {"type": "response.output_text.delta", "delta": "hi"},
        {"type": "response.completed", "response": {"id": "resp_1"}},
    ]

    def fake_open(req, timeout):
        return _Resp(
            200, lines=_sse_lines(events), headers={"content-type": "text/event-stream"}
        )

    monkeypatch.setattr(transport_module, "_open", fake_open)
    t = CodexTransport()

    async def collect():
        stream = await t.send_streaming(
            _Provider(),
            "https://chatgpt.com/backend-api/codex/responses",
            {"model": "gpt-5"},
        )
        return [event async for event in stream]

    out = asyncio.run(collect())
    assert [e["type"] for e in out] == [e["type"] for e in events]


def test_error_status_is_returned_not_raised(monkeypatch):
    import urllib.error

    class FakeHTTPError(urllib.error.HTTPError):
        def __init__(self):
            super().__init__("https://x", 401, "unauthorized", hdrs=None, fp=None)

        def read(self, *args):
            return b'{"error":{"message":"nope"}}'

    def fake_open(req, timeout):
        raise FakeHTTPError()

    monkeypatch.setattr(transport_module, "_open", fake_open)
    t = CodexTransport()
    result = asyncio.run(
        t.send(_Provider(), "https://chatgpt.com/backend-api/codex/responses", {})
    )
    assert result.status_code == 401
    assert b"nope" in result.raw_content


class _ProbeProvider(_Provider):
    base_url = "https://chatgpt.com/backend-api/codex"
    extra_headers = {**_Provider.extra_headers, "version": "0.179.0"}


def test_probe_reads_the_models_listing_with_the_account_header(monkeypatch):
    seen = {}

    def fake_open(req, timeout):
        seen["url"] = req.full_url
        seen["method"] = req.get_method()
        seen["headers"] = {k.lower(): v for k, v in req.header_items()}
        return _Resp(
            200, body=json.dumps({"models": [{"slug": "a"}, {"slug": "b"}]}).encode()
        )

    monkeypatch.setattr(transport_module, "_open", fake_open)
    result = asyncio.run(CodexTransport().probe_provider(_ProbeProvider()))
    assert (
        result["ok"] is True and result["reachable"] is True and result["models"] == 2
    )
    assert (
        seen["url"]
        == "https://chatgpt.com/backend-api/codex/models?client_version=0.179.0"
    )
    assert seen["method"] == "GET"
    assert seen["headers"]["chatgpt-account-id"] == "acct-7"
    assert "content-type" not in seen["headers"]


def test_probe_reports_a_rejected_credential_as_needing_sign_in(monkeypatch):
    import io
    import urllib.error

    def fake_open(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 401, "no", {}, io.BytesIO(b"denied"))

    monkeypatch.setattr(transport_module, "_open", fake_open)
    result = asyncio.run(CodexTransport().probe_provider(_ProbeProvider()))
    assert result["ok"] is False and result["needs_sign_in"] is True
    assert "401" in result["error"]


def test_probe_reports_an_unreachable_host(monkeypatch):
    def fake_open(req, timeout):
        raise OSError("down")

    monkeypatch.setattr(transport_module, "_open", fake_open)
    result = asyncio.run(CodexTransport().probe_provider(_ProbeProvider()))
    assert result["ok"] is False and result["reachable"] is False


def test_list_models_translates_slugs_to_openai_ids(monkeypatch):
    seen = {}

    def fake_open(req, timeout):
        seen["url"] = req.full_url
        seen["method"] = req.get_method()
        seen["headers"] = {k.lower(): v for k, v in req.header_items()}
        body = json.dumps(
            {
                "models": [
                    {"slug": "gpt-5.6-sol", "context_window": 200000},
                    {"slug": "gpt-6"},
                ]
            }
        ).encode()
        return _Resp(200, body=body)

    monkeypatch.setattr(transport_module, "_open", fake_open)
    result = asyncio.run(
        CodexTransport().list_models(
            _ProbeProvider(),
            "https://chatgpt.com/backend-api/codex/models?client_version=0.179.0",
        )
    )
    assert result.status_code == 200
    assert [m["id"] for m in result.body["data"]] == ["gpt-5.6-sol", "gpt-6"]
    assert result.body["data"][0]["context_window"] == 200000
    assert (
        seen["url"]
        == "https://chatgpt.com/backend-api/codex/models?client_version=0.179.0"
    )
    assert seen["method"] == "GET"
    assert seen["headers"]["chatgpt-account-id"] == "acct-7"
    assert "content-type" not in seen["headers"]


def test_list_models_keeps_an_error_status_and_body(monkeypatch):
    import io
    import urllib.error

    def fake_open(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 401, "no", {}, io.BytesIO(b"denied"))

    monkeypatch.setattr(transport_module, "_open", fake_open)
    result = asyncio.run(
        CodexTransport().list_models(
            _ProbeProvider(), "https://chatgpt.com/backend-api/codex/models"
        )
    )
    assert result.status_code == 401
    assert result.body is None
    assert result.raw_content == b"denied"


# -- connection pool and reader thread ------------------------------------


import http.server  # noqa: E402
import threading  # noqa: E402
import urllib.error  # noqa: E402
import urllib.request  # noqa: E402

import pytest  # noqa: E402


class _Server:
    """A local HTTP/1.1 server that counts connections and can drop one."""

    def __init__(self, events=3, drop_after_first=False, hold=None):
        outer = self
        self.connections = 0
        self.requests = 0
        self.drop_after_first = drop_after_first

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def setup(self):
                super().setup()
                outer.connections += 1

            def do_POST(self):
                outer.requests += 1
                self.rfile.read(int(self.headers.get("content-length", 0)))
                if self.path == "/err":
                    body = b'{"detail":"nope"}'
                    self.send_response(400)
                    self.send_header("content-length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                body = _sse_bytes([{"type": "e", "n": i} for i in range(events)])
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                if hold is not None:
                    # Send one event, then stall: the stream is still open
                    # when the client gives up on it.
                    cut = body.index(b"\n\n") + 2
                    self.wfile.write(body[:cut])
                    self.wfile.flush()
                    hold.wait(5)
                    return
                self.wfile.write(body)
                if outer.drop_after_first and outer.requests == 1:
                    self.close_connection = True
                    self.connection.close()

            def log_message(self, *a):
                pass

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def _post(url, body=b"{}"):
    return urllib.request.Request(url, data=body, method="POST", headers={})


def test_connections_are_reused_across_requests(monkeypatch):
    for var in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
        monkeypatch.delenv(var, raising=False)
    server = _Server()
    try:
        for _ in range(3):
            resp = transport_module._open(_post(server.url + "/r"), 5)
            assert len(list(resp)) > 0
            resp.close()
        assert server.requests == 3
        assert server.connections == 1
    finally:
        transport_module._POOL.close_all()
        server.stop()


def test_a_connection_the_server_closed_is_retried_once(monkeypatch):
    for var in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
        monkeypatch.delenv(var, raising=False)
    server = _Server(drop_after_first=True)
    try:
        for _ in range(2):
            resp = transport_module._open(_post(server.url + "/r"), 5)
            assert len(list(resp)) > 0
            resp.close()
        assert server.connections == 2
    finally:
        transport_module._POOL.close_all()
        server.stop()


def test_error_status_raises_with_a_readable_body(monkeypatch):
    for var in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
        monkeypatch.delenv(var, raising=False)
    server = _Server()
    try:
        t = CodexTransport()
        stream = asyncio.run(
            t.send_streaming(_Provider(), server.url + "/err", {"model": "m"})
        )
        assert stream.status_code == 400
        assert b"nope" in stream._body
    finally:
        transport_module._POOL.close_all()
        server.stop()


def test_streaming_through_the_pool_yields_every_event(monkeypatch):
    for var in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
        monkeypatch.delenv(var, raising=False)
    server = _Server(events=50)
    try:
        t = CodexTransport()

        async def collect():
            stream = await t.send_streaming(
                _Provider(), server.url + "/r", {"model": "m"}
            )
            return [e["n"] async for e in stream]

        assert asyncio.run(collect()) == list(range(50))
    finally:
        transport_module._POOL.close_all()
        server.stop()


def test_abandoning_a_stream_does_not_return_its_connection(monkeypatch):
    for var in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
        monkeypatch.delenv(var, raising=False)
    hold = threading.Event()
    server = _Server(events=50, hold=hold)
    try:
        t = CodexTransport()

        async def first_only():
            stream = await t.send_streaming(
                _Provider(), server.url + "/r", {"model": "m"}
            )
            agen = stream.__aiter__()
            await agen.__anext__()
            await agen.aclose()
            await stream.close()

        asyncio.run(first_only())
        assert not any(transport_module._POOL._idle.values())
    finally:
        hold.set()
        transport_module._POOL.close_all()
        server.stop()


# -- proxy environment ----------------------------------------------------


def _set_proxy(monkeypatch, scheme, url):
    for var in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "no_proxy"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv(f"{scheme}_proxy", url)
    monkeypatch.setattr(urllib.request, "proxy_bypass", lambda host: False)


def test_http_target_through_a_proxy_sends_the_full_url(monkeypatch):
    seen = []

    class Proxy(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):
            seen.append((self.path, self.headers.get("proxy-authorization")))
            self.rfile.read(int(self.headers.get("content-length", 0)))
            body = b"data: {}\n"
            self.send_response(200)
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    _set_proxy(
        monkeypatch, "http", f"http://u%40x:pw@127.0.0.1:{httpd.server_address[1]}"
    )
    try:
        resp = transport_module._open(_post("http://upstream.test/v1/r?a=1"), 5)
        resp.read()
        resp.close()
        assert seen[0][0] == "http://upstream.test/v1/r?a=1"
        expected = base64.b64encode(b"u@x:pw").decode()
        assert seen[0][1] == f"Basic {expected}"
    finally:
        transport_module._POOL.close_all()
        httpd.shutdown()
        httpd.server_close()


def test_https_target_through_a_proxy_is_tunnelled_with_connect(monkeypatch):
    seen = []

    class Proxy(http.server.BaseHTTPRequestHandler):
        def do_CONNECT(self):
            seen.append((self.path, self.headers.get("proxy-authorization")))
            self.send_error(502)

        def log_message(self, *a):
            pass

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    _set_proxy(monkeypatch, "https", f"http://u:pw@127.0.0.1:{httpd.server_address[1]}")
    try:
        with pytest.raises(urllib.error.URLError):
            transport_module._open(_post("https://chatgpt.com/backend-api/codex"), 5)
        expected = base64.b64encode(b"u:pw").decode()
        assert seen == [("chatgpt.com:443", f"Basic {expected}")]
    finally:
        transport_module._POOL.close_all()
        httpd.shutdown()
        httpd.server_close()


def test_a_socks_proxy_is_left_to_urllib(monkeypatch):
    _set_proxy(monkeypatch, "https", "socks5://127.0.0.1:1080")
    assert transport_module._proxy_for("chatgpt.com", "https") is False


def test_a_bypassed_host_connects_directly(monkeypatch):
    _set_proxy(monkeypatch, "https", "http://127.0.0.1:3128")
    monkeypatch.setattr(urllib.request, "proxy_bypass", lambda host: True)
    assert transport_module._proxy_for("chatgpt.com", "https") is None


def test_session_id_becomes_header_and_prompt_cache_key(monkeypatch):
    class P(_Provider):
        session_id = "conv-123"

        def session_headers(self):
            return {"session_id": "conv-123"}

    assert CodexTransport()._headers(P(), None)["session_id"] == "conv-123"
    seen = {}

    def fake_open(req, timeout):
        seen["body"] = json.loads(req.data)
        return _Resp(200, body=b"", headers={"content-type": "text/event-stream"})

    monkeypatch.setattr(transport_module, "_open", fake_open)
    asyncio.run(
        CodexTransport().send(P(), "https://x/responses", {"model": "m"})
    )
    assert seen["body"]["prompt_cache_key"] == "conv-123"


def test_no_session_id_adds_no_cache_key(monkeypatch):
    seen = {}

    def fake_open(req, timeout):
        seen["body"] = json.loads(req.data)
        return _Resp(200, body=b"", headers={"content-type": "text/event-stream"})

    monkeypatch.setattr(transport_module, "_open", fake_open)
    asyncio.run(CodexTransport().send(_Provider(), "https://x/responses", {"model": "m"}))
    assert "prompt_cache_key" not in seen["body"]
