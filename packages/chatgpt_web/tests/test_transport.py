"""The chatgpt_web transport: headers, sentinel, streams, listings, probe."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import urllib.error

from llm_rosetta_ext.chatgpt_web.transport import transport as transport_module
from llm_rosetta_ext.chatgpt_web.transport.transport import (
    ChatGPTWebTransport,
    WebOptionsError,
    account_id_from_bearer,
    parse_options,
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
    config_name = "chatgpt-web"
    base_url = "https://chatgpt.com"
    timeout = None
    transport_options: dict = {}
    headers = {"user-agent": "test-agent/1.0"}
    extra_headers = {}

    def auth_headers(self):
        return {"authorization": f"Bearer {ACCESS}"}


class _NoSentinelProvider(_Provider):
    transport_options = {"sentinel": False}


class _Response:
    def __init__(self, status=200, body=b"", lines=()):
        self.status = status
        self._body = body
        self._lines = list(lines)

    def read(self, n=None):
        return self._body

    def __iter__(self):
        return iter(self._lines)

    def close(self):
        pass


def _http_error(url, code, body=b'{"detail":"nope"}'):
    return urllib.error.HTTPError(url, code, "err", hdrs=None, fp=io.BytesIO(body))


def _sse_bytes(events):
    lines = [f"data: {json.dumps(e)}\n".encode() for e in events]
    lines.append(b"data: [DONE]\n")
    return lines


def _sentinel_body(proof=False, turnstile=False):
    return json.dumps(
        {
            "token": "chat-token",
            "so_token": "so-token",
            "proofofwork": {
                "required": proof,
                "seed": "seed-1",
                "difficulty": "ffffffffffffffff",
            },
            "turnstile": {"required": turnstile, "dx": ""},
        }
    ).encode()


def test_account_id_from_bearer():
    assert account_id_from_bearer(f"Bearer {ACCESS}") == "acct-7"
    assert account_id_from_bearer("") is None
    assert account_id_from_bearer("Bearer not-a-jwt") is None


def test_parse_options_accepts_known_keys_and_refuses_unknown():
    class _P(_Provider):
        transport_options = {"save_history": True, "sentinel": False}

    opts = parse_options(_P())
    assert opts.save_history is True and opts.sentinel is False

    class _Bad(_Provider):
        transport_options = {"bogus": 1}

    try:
        parse_options(_Bad())
    except WebOptionsError as exc:
        assert "bogus" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("unknown option accepted")


def test_streaming_translates_web_sse_to_responses_events(monkeypatch):
    seen = {}
    conversation_events = [
        {"p": "/message/content/parts/0", "o": "append", "v": "Hi"},
        {"o": "append", "v": " there"},
        {
            "message": {
                "author": {"role": "assistant"},
                "status": "finished_successfully",
            }
        },
    ]

    def fake_open(req, timeout):
        seen["url"] = req.full_url
        seen["headers"] = {k.lower(): v for k, v in req.header_items()}
        seen["body"] = json.loads(req.data)
        return _Response(200, lines=_sse_bytes(conversation_events))

    monkeypatch.setattr(
        transport_module, "_OPENER", type("O", (), {"open": staticmethod(fake_open)})()
    )

    t = ChatGPTWebTransport()

    async def collect():
        stream = await t.send_streaming(
            _NoSentinelProvider(),
            "https://chatgpt.com/responses",
            {"model": "gpt-5-6-instant", "input": "hello"},
        )
        assert stream.status_code == 200
        return [event async for event in stream]

    events = asyncio.run(collect())
    types = [e["type"] for e in events]
    assert types[0] == "response.created"
    assert types[-1] == "response.completed"
    deltas = [e["delta"] for e in events if e["type"] == "response.output_text.delta"]
    assert deltas == ["Hi", " there"]
    assert events[-1]["response"]["output"][0]["content"][0]["text"] == "Hi there"

    assert seen["url"] == "https://chatgpt.com/backend-api/conversation"
    assert seen["headers"]["authorization"] == f"Bearer {ACCESS}"
    assert seen["headers"]["chatgpt-account-id"] == "acct-7"
    assert seen["headers"]["accept"] == "text/event-stream"
    assert seen["body"]["model"] == "gpt-5-6-instant"
    assert seen["body"]["messages"][0]["content"]["parts"] == ["hello"]
    assert seen["body"]["history_and_training_disabled"] is True


def test_sentinel_headers_are_attached_to_the_conversation(monkeypatch):
    calls = []

    def fake_open(req, timeout):
        calls.append(req)
        if req.full_url.endswith("/sentinel/chat-requirements"):
            return _Response(200, body=_sentinel_body())
        return _Response(200, lines=_sse_bytes([{"o": "append", "v": "ok"}]))

    monkeypatch.setattr(
        transport_module, "_OPENER", type("O", (), {"open": staticmethod(fake_open)})()
    )
    monkeypatch.setattr(transport_module, "answer_token", lambda s, d, u: None)

    t = ChatGPTWebTransport()

    async def collect():
        stream = await t.send_streaming(
            _Provider(),
            "https://chatgpt.com/responses",
            {"model": "gpt-5-6-instant", "input": "hi"},
        )
        return [event async for event in stream]

    asyncio.run(collect())
    sentinel, conversation = calls
    assert sentinel.full_url.endswith("/backend-api/sentinel/chat-requirements")
    assert json.loads(sentinel.data)["p"].startswith("gAAAAAC")
    headers = {k.lower(): v for k, v in conversation.header_items()}
    assert headers["openai-sentinel-chat-requirements-token"] == "chat-token"
    assert headers["openai-sentinel-so-token"] == "so-token"


def test_proof_of_work_header_is_sent_when_required(monkeypatch):
    calls = []

    def fake_open(req, timeout):
        calls.append(req)
        if req.full_url.endswith("/sentinel/chat-requirements"):
            return _Response(200, body=_sentinel_body(proof=True))
        return _Response(200, lines=_sse_bytes([]))

    monkeypatch.setattr(
        transport_module, "_OPENER", type("O", (), {"open": staticmethod(fake_open)})()
    )
    monkeypatch.setattr(transport_module, "answer_token", lambda s, d, u: "proof-token")

    t = ChatGPTWebTransport()

    async def collect():
        stream = await t.send_streaming(
            _Provider(),
            "https://chatgpt.com/responses",
            {"model": "gpt-5-6-instant", "input": "hi"},
        )
        return [event async for event in stream]

    asyncio.run(collect())
    headers = {k.lower(): v for k, v in calls[1].header_items()}
    assert headers["openai-sentinel-proof-token"] == "proof-token"


def test_tools_are_refused_before_any_upstream_call(monkeypatch):
    called = []
    monkeypatch.setattr(
        transport_module,
        "_OPENER",
        type(
            "O", (), {"open": staticmethod(lambda req, timeout: called.append(req))}
        )(),
    )
    t = ChatGPTWebTransport()

    async def collect():
        stream = await t.send_streaming(
            _NoSentinelProvider(),
            "https://chatgpt.com/responses",
            {
                "model": "gpt-5-6-instant",
                "input": "hi",
                "tools": [{"type": "function"}],
            },
        )
        return stream

    stream = asyncio.run(collect())
    assert stream.status_code == 400
    assert "tools" in asyncio.run(stream.read_error())
    assert called == []


def test_upstream_http_error_is_returned_as_an_error_stream(monkeypatch):
    def fake_open(req, timeout):
        raise _http_error(req.full_url, 401, b'{"detail":"bad token"}')

    monkeypatch.setattr(
        transport_module, "_OPENER", type("O", (), {"open": staticmethod(fake_open)})()
    )

    t = ChatGPTWebTransport()

    async def collect():
        stream = await t.send_streaming(
            _NoSentinelProvider(),
            "https://chatgpt.com/responses",
            {"model": "gpt-5-6-instant", "input": "hi"},
        )
        return stream

    stream = asyncio.run(collect())
    assert stream.status_code == 401
    assert "bad token" in asyncio.run(stream.read_error())


def test_stream_error_frame_fails_the_response(monkeypatch):
    def fake_open(req, timeout):
        return _Response(200, lines=_sse_bytes([{"error": "too many requests"}]))

    monkeypatch.setattr(
        transport_module, "_OPENER", type("O", (), {"open": staticmethod(fake_open)})()
    )

    t = ChatGPTWebTransport()

    async def collect():
        stream = await t.send_streaming(
            _NoSentinelProvider(),
            "https://chatgpt.com/responses",
            {"model": "gpt-5-6-instant", "input": "hi"},
        )
        return [event async for event in stream]

    events = asyncio.run(collect())
    assert events[-1]["type"] == "response.failed"
    assert events[-1]["response"]["error"]["message"] == "too many requests"


def test_send_aggregates_the_completed_response(monkeypatch):
    def fake_open(req, timeout):
        return _Response(
            200,
            lines=_sse_bytes(
                [{"p": "/message/content/parts/0", "o": "append", "v": "hi"}]
            ),
        )

    monkeypatch.setattr(
        transport_module, "_OPENER", type("O", (), {"open": staticmethod(fake_open)})()
    )

    class _P(_Provider):
        transport_options = {"sentinel": False}

    result = asyncio.run(
        ChatGPTWebTransport().send(
            _NoSentinelProvider(),
            "https://chatgpt.com/responses",
            {"model": "gpt-5-6-instant", "input": "hi"},
        )
    )
    assert result.status_code == 200
    assert result.body["status"] == "completed"
    assert result.body["output"][0]["content"][0]["text"] == "hi"


def test_list_models_translates_slugs_to_openai_ids(monkeypatch):
    seen = {}

    def fake_open(req, timeout):
        seen["url"] = req.full_url
        seen["headers"] = {k.lower(): v for k, v in req.header_items()}
        body = json.dumps(
            {
                "models": [
                    {"slug": "gpt-5-6-instant", "title": "Instant"},
                    {"slug": "gpt-5-6-thinking", "is_hidden": True},
                ]
            }
        ).encode()
        return _Response(200, body=body)

    monkeypatch.setattr(
        transport_module, "_OPENER", type("O", (), {"open": staticmethod(fake_open)})()
    )
    result = asyncio.run(
        ChatGPTWebTransport().list_models(
            _Provider(),
            "https://chatgpt.com/backend-api/models?iim=false&is_gizmo=false",
        )
    )
    assert result.status_code == 200
    assert [m["id"] for m in result.body["data"]] == [
        "gpt-5-6-instant",
        "gpt-5-6-thinking",
    ]
    assert (
        seen["url"] == "https://chatgpt.com/backend-api/models?iim=false&is_gizmo=false"
    )
    assert seen["headers"]["chatgpt-account-id"] == "acct-7"
    assert "content-type" not in seen["headers"]


def test_probe_reports_ok_sign_in_and_unreachable(monkeypatch):
    def ok(req, timeout):
        return _Response(
            200, body=json.dumps({"models": [{"slug": "a"}, {"slug": "b"}]}).encode()
        )

    monkeypatch.setattr(
        transport_module, "_OPENER", type("O", (), {"open": staticmethod(ok)})()
    )
    result = asyncio.run(ChatGPTWebTransport().probe_provider(_Provider()))
    assert result["ok"] is True and result["models"] == 2

    def unauthorized(req, timeout):
        raise _http_error(req.full_url, 401)

    monkeypatch.setattr(
        transport_module,
        "_OPENER",
        type("O", (), {"open": staticmethod(unauthorized)})(),
    )
    result = asyncio.run(ChatGPTWebTransport().probe_provider(_Provider()))
    assert result["ok"] is False and result["needs_sign_in"] is True

    def down(req, timeout):
        raise urllib.error.URLError("no route")

    monkeypatch.setattr(
        transport_module, "_OPENER", type("O", (), {"open": staticmethod(down)})()
    )
    result = asyncio.run(ChatGPTWebTransport().probe_provider(_Provider()))
    assert result["reachable"] is False
