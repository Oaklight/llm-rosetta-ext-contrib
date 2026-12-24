"""``list_models`` on the Claude lane: one borrowed turn, no model tokens.

The fake CLI does what the real one does for this path: it replays the frame,
then posts its one signed request to the relay.  The relay answers it locally
and reads the catalogue upstream with the CLI's own headers.  The fake
upstream therefore sees exactly one request: the GET listing.
"""

from __future__ import annotations

import asyncio
import json
import sys
import textwrap
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import pytest

from llm_rosetta.contracts.transport import (
    TransportProvider,
    UpstreamConnectionError,
)
from llm_rosetta_ext.claude.transport import ClaudeCliTransport

FAKE_CLI = textwrap.dedent(
    """
    import json, os, sys, urllib.error, urllib.request

    log = os.environ.get("FAKE_CLI_LOG", "")
    if log:
        with open(log, "w", encoding="utf-8") as handle:
            json.dump({name: os.environ.get(name) for name in (
                "DISABLE_TELEMETRY",
                "DISABLE_AUTOUPDATER",
                "NONESSENTIAL_TRAFFIC",
                "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC",
                "CLAUDE_CONFIG_DIR",
                "ANTHROPIC_API_KEY",
                "ANTHROPIC_AUTH_TOKEN",
                "ANTHROPIC_MODEL",
            )}, handle)

    base = os.environ.get("ANTHROPIC_BASE_URL", "")
    queried = None
    for line in sys.stdin:
        frame = json.loads(line)
        if frame.get("shouldQuery") is False:
            continue
        queried = frame
        break

    payload = json.dumps({
        "model": "claude-test",
        "messages": [queried["message"]] if queried else [],
    }).encode()
    request = urllib.request.Request(
        base + "/v1/messages",
        data=payload,
        headers={
            "content-type": "application/json",
            "authorization": "Bearer test-token",
            "anthropic-version": "2023-06-01",
            "anthropic-beta": "oauth-2025-04-20",
            "user-agent": "claude-cli/2.1.299 (external, cli)",
            "x-app": "cli",
        },
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        opener.open(request, timeout=10).read()
    except urllib.error.HTTPError as exc:
        exc.read()
    sys.stdout.write(json.dumps({"type": "result", "subtype": "success",
                                 "is_error": False}) + "\\n")
    sys.stdout.flush()
    """
)


@dataclass
class FakeProvider:
    """The provider view the direct-CLI lane reads, without the gateway."""

    config_name: str = "claude"
    transport: str = "claude_cli"
    keyless: bool = True
    base_url: str = "http://claude.local"
    timeout: float | None = None
    transport_options: Any = None
    auth_exchange: Any = None
    auth_context: Any = None


def _provider(
    argv: tuple[str, ...], *, upstream: str, exchange: Any = None, **options: Any
) -> FakeProvider:
    return FakeProvider(
        transport_options={"argv": list(argv), "upstream": upstream, **options},
        auth_exchange=exchange,
        auth_context=object() if exchange is not None else None,
    )


def _write_cli(tmp_path: Path) -> tuple[str, ...]:
    script = tmp_path / "fake_claude.py"
    script.write_text(FAKE_CLI, encoding="utf-8")
    return (sys.executable, str(script))


class FakeUpstream:
    """Answers a paged ``/v1/models`` and records every request it received."""

    def __init__(
        self,
        pages: list[dict[str, Any]],
        *,
        status: int = 200,
        delay: float = 0.0,
    ) -> None:
        self._pages = list(pages)
        self._status = status
        self._delay = delay
        self.requests: list[dict[str, Any]] = []
        self._server: asyncio.AbstractServer | None = None

    async def start(self) -> str:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        socket = (self._server.sockets or [None])[0]
        assert socket is not None
        return f"http://127.0.0.1:{socket.getsockname()[1]}"

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    async def _handle(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            request_line = (await reader.readline()).decode("latin-1").strip()
            method, target, _ = request_line.split(" ", 2)
            headers: dict[str, str] = {}
            while True:
                line = await reader.readline()
                if not line or line in (b"\r\n", b"\n"):
                    break
                name, _, value = line.decode("latin-1").rstrip("\r\n").partition(":")
                headers[name.strip().lower()] = value.strip()
            body = b""
            length = headers.get("content-length")
            if length:
                body = await reader.readexactly(int(length))
            self.requests.append(
                {"method": method, "target": target, "headers": headers, "body": body}
            )
            if method == "GET" and "/v1/models" in target:
                if self._delay:
                    await asyncio.sleep(self._delay)
                payload = json.dumps(
                    self._pages.pop(0) if self._pages else {"data": []}
                ).encode()
                status = self._status
            else:
                payload, status = b'{"error":"unexpected"}', 400
            head = (
                f"HTTP/1.1 {status} Scripted\r\n"
                "content-type: application/json\r\n"
                f"content-length: {len(payload)}\r\n\r\n"
            )
            writer.write(head.encode("latin-1") + payload)
            await writer.drain()
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except (ConnectionError, OSError):
                pass


def _list(transport: ClaudeCliTransport, provider: FakeProvider) -> Any:
    return asyncio.run(
        transport.list_models(
            cast(TransportProvider, provider), "/models", timeout=30.0
        )
    )


class TestTheCatalogue:
    def test_every_page_is_merged_in_server_order(self, tmp_path):
        cli = _write_cli(tmp_path)

        async def scenario() -> tuple[Any, FakeUpstream]:
            upstream = FakeUpstream(
                [
                    {
                        "data": [{"id": "m1"}, {"id": "m2"}],
                        "has_more": True,
                        "last_id": "m2",
                    },
                    {"data": [{"id": "m3"}], "has_more": False},
                ]
            )
            url = await upstream.start()
            try:
                transport = ClaudeCliTransport(timeout=30)
                provider = _provider(cli, upstream=url)
                return await transport.list_models(
                    cast(TransportProvider, provider), "/models", timeout=30.0
                ), upstream
            finally:
                await upstream.close()

        response, upstream = asyncio.run(scenario())

        assert response.status_code == 200
        assert [entry["id"] for entry in response.body["data"]] == ["m1", "m2", "m3"]
        assert [r["method"] for r in upstream.requests] == ["GET", "GET"]
        assert "after_id=m2" in upstream.requests[1]["target"]

    def test_a_slow_upstream_does_not_lose_the_read(self, tmp_path):
        """The CLI exits as soon as the relay answers; the read must outlive it.

        A regression test for the race that answered an empty catalogue on any
        upstream latency: the turn's drain closed the stream, which closed the
        relay, which cancelled the read.
        """
        cli = _write_cli(tmp_path)

        async def scenario() -> Any:
            upstream = FakeUpstream(
                [{"data": [{"id": f"m{i}"} for i in range(5)]}], delay=0.15
            )
            url = await upstream.start()
            try:
                transport = ClaudeCliTransport(timeout=30)
                provider = _provider(cli, upstream=url)
                return await transport.list_models(
                    cast(TransportProvider, provider), "/models", timeout=30.0
                )
            finally:
                await upstream.close()

        response = asyncio.run(scenario())

        assert response.status_code == 200
        assert [entry["id"] for entry in response.body["data"]] == [
            "m0",
            "m1",
            "m2",
            "m3",
            "m4",
        ]

    def test_the_get_borrows_the_cli_headers(self, tmp_path):
        cli = _write_cli(tmp_path)

        async def scenario() -> FakeUpstream:
            upstream = FakeUpstream([{"data": [{"id": "m1"}]}])
            url = await upstream.start()
            try:
                transport = ClaudeCliTransport(timeout=30)
                provider = _provider(cli, upstream=url)
                await transport.list_models(
                    cast(TransportProvider, provider), "/models", timeout=30.0
                )
                return upstream
            finally:
                await upstream.close()

        upstream = asyncio.run(scenario())
        (request,) = upstream.requests
        headers = request["headers"]

        assert headers["authorization"] == "Bearer test-token"
        assert headers["anthropic-version"] == "2023-06-01"
        assert headers["anthropic-beta"] == "oauth-2025-04-20"
        assert headers["x-app"] == "cli"
        assert "accept-encoding" not in headers
        assert "content-type" not in headers

    def test_no_model_turn_is_forwarded(self, tmp_path):
        """The turn's POST is answered locally; only the GET reaches upstream."""
        cli = _write_cli(tmp_path)

        async def scenario() -> FakeUpstream:
            upstream = FakeUpstream([{"data": [{"id": "m1"}]}])
            url = await upstream.start()
            try:
                transport = ClaudeCliTransport(timeout=30)
                provider = _provider(cli, upstream=url)
                await transport.list_models(
                    cast(TransportProvider, provider), "/models", timeout=30.0
                )
                return upstream
            finally:
                await upstream.close()

        upstream = asyncio.run(scenario())

        assert all(r["method"] == "GET" for r in upstream.requests)

    def test_catalogue_does_not_apply_inference_traffic_defaults(
        self, tmp_path, monkeypatch
    ):
        """Discovery keeps its environment; only inference gets the new flags."""
        log = tmp_path / "env.json"
        monkeypatch.setenv("FAKE_CLI_LOG", str(log))
        monkeypatch.delenv("DISABLE_TELEMETRY", raising=False)
        monkeypatch.delenv("DISABLE_AUTOUPDATER", raising=False)
        monkeypatch.setenv("NONESSENTIAL_TRAFFIC", "caller-value")
        monkeypatch.setenv("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "caller-value")
        cli = _write_cli(tmp_path)

        async def scenario() -> FakeUpstream:
            upstream = FakeUpstream([{"data": [{"id": "m1"}]}])
            url = await upstream.start()
            try:
                transport = ClaudeCliTransport(timeout=30)
                provider = _provider(cli, upstream=url)
                await transport.list_models(
                    cast(TransportProvider, provider), "/models", timeout=30.0
                )
                return upstream
            finally:
                await upstream.close()

        upstream = asyncio.run(scenario())
        env = json.loads(log.read_text(encoding="utf-8"))
        assert env["DISABLE_TELEMETRY"] is None
        assert env["DISABLE_AUTOUPDATER"] is None
        assert env["NONESSENTIAL_TRAFFIC"] == "caller-value"
        assert env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] == "caller-value"
        assert all(r["method"] == "GET" for r in upstream.requests)

    def test_catalogue_preserves_explicit_traffic_overrides(
        self, tmp_path, monkeypatch
    ):
        log = tmp_path / "env.json"
        monkeypatch.setenv("FAKE_CLI_LOG", str(log))
        cli = _write_cli(tmp_path)

        async def scenario() -> None:
            upstream = FakeUpstream([{"data": [{"id": "m1"}]}])
            url = await upstream.start()
            try:
                transport = ClaudeCliTransport(timeout=30)
                provider = _provider(
                    cli,
                    upstream=url,
                    env={"DISABLE_TELEMETRY": "1", "DISABLE_AUTOUPDATER": "1"},
                )
                await transport.list_models(
                    cast(TransportProvider, provider), "/models", timeout=30.0
                )
            finally:
                await upstream.close()

        asyncio.run(scenario())
        env = json.loads(log.read_text(encoding="utf-8"))
        assert env["DISABLE_TELEMETRY"] == "1"
        assert env["DISABLE_AUTOUPDATER"] == "1"

    def test_a_signed_out_lane_names_the_sign_in(self, tmp_path):
        cli = _write_cli(tmp_path)

        class _Exchange:
            def needs_interactive_setup(self, context: Any) -> bool:
                return True

        transport = ClaudeCliTransport(timeout=30)
        provider = _provider(cli, upstream="http://127.0.0.1:9", exchange=_Exchange())

        with pytest.raises(UpstreamConnectionError, match="Sign in"):
            _list(transport, provider)

    def test_an_upstream_refusal_reaches_the_caller(self, tmp_path):
        cli = _write_cli(tmp_path)

        async def scenario() -> None:
            upstream = FakeUpstream([], status=401)
            url = await upstream.start()
            try:
                transport = ClaudeCliTransport(timeout=30)
                provider = _provider(cli, upstream=url)
                with pytest.raises(UpstreamConnectionError, match="HTTP 401"):
                    await transport.list_models(
                        cast(TransportProvider, provider), "/models", timeout=30.0
                    )
            finally:
                await upstream.close()

        asyncio.run(scenario())
