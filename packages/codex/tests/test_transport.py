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
