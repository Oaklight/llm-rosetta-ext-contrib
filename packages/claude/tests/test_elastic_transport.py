"""Public transport behavior with fake CLIs and loopback upstreams only."""

from __future__ import annotations

import asyncio
import json

import pytest
from llm_rosetta_ext.claude.transport import ClaudeCliTransport
from test_transport import (
    FakeUpstream,
    _log,
    _other_turn,
    _provider,
    _turn,
    _wait_for,
    _write_cli,
)


class FakeResources:
    def __init__(self, target: int) -> None:
        self.target = target
        self.sample_seconds = 3600.0
        self.pids: set[int] = set()

    def configure(self, *, hard_cap: int) -> None:
        pass

    def limit(self, *, queue_pressure: bool | None = None) -> int:
        return self.target

    def register(self, pid: int, started_ticks: int = 0) -> None:
        self.pids.add(pid)

    def unregister(self, pid: int, started_ticks: int = 0) -> None:
        self.pids.discard(pid)

    def snapshot(self) -> dict:
        return {"target": self.target, "active_processes": len(self.pids)}


def _transport(monkeypatch: pytest.MonkeyPatch, tmp_path, target: int = 2):
    monkeypatch.setenv("FAKE_CLI_MODE", "stream")
    log = tmp_path / "cli.jsonl"
    monkeypatch.setenv("FAKE_CLI_LOG", str(log))
    transport = ClaudeCliTransport(timeout=30)
    resources = FakeResources(target)
    transport._resources = resources  # type: ignore[assignment]
    transport._admission._resources = resources  # type: ignore[assignment]
    return transport, resources, log


async def test_public_transport_serializes_session_and_tracks_child_lifecycle(
    monkeypatch, tmp_path
):
    transport, resources, log = _transport(monkeypatch, tmp_path, target=2)
    provider = _provider(_write_cli(tmp_path), elastic=True)
    first = await transport.send_streaming(provider, "", _turn())
    same = asyncio.create_task(transport.send_streaming(provider, "", _turn()))
    other = None
    second = None
    try:
        other = await asyncio.wait_for(
            transport.send_streaming(provider, "", _other_turn()), 2
        )
        # Process creation does not mean the fake script has executed its first
        # log write, especially on Python 3.10.  Wait for both actual boots.
        await _wait_for(lambda: len([e for e in _log(log) if e["kind"] == "boot"]) == 2)
        await asyncio.sleep(0.05)
        assert not same.done()
        snapshot = transport.capacity_snapshot()
        assert snapshot["global"]["active"] == 2
        assert snapshot["providers"]["claude"]["pending"] == 1
        assert len(resources.pids) == 2

        await first.close()
        second = await asyncio.wait_for(same, 2)
        assert len(resources.pids) == 2
        await _wait_for(lambda: len([e for e in _log(log) if e["kind"] == "boot"]) == 3)
    finally:
        if not same.done():
            same.cancel()
            try:
                await same
            except asyncio.CancelledError:
                pass
        if second is not None:
            await second.close()
        if other is not None:
            await other.close()
        await first.close()
        monitor = transport._resource_task
        await transport.close()

    assert not resources.pids
    assert monitor is not None and monitor.done()
    assert transport.capacity_snapshot()["global"]["active"] == 0


async def test_public_transport_shares_elastic_budget_across_providers(
    monkeypatch, tmp_path
):
    transport, resources, _log_path = _transport(monkeypatch, tmp_path, target=1)
    first_provider = _provider(_write_cli(tmp_path), elastic=True)
    second_provider = _provider(_write_cli(tmp_path), elastic=True)
    second_provider.config_name = "claude-other"
    first = await transport.send_streaming(first_provider, "", _turn())
    waiting = asyncio.create_task(
        transport.send_streaming(second_provider, "", _other_turn())
    )
    second = None
    try:
        await asyncio.sleep(0.05)
        assert not waiting.done()
        resources.target = 2
        await asyncio.to_thread(transport._admission.refresh_resources)
        second = await asyncio.wait_for(waiting, 2)
        snapshot = transport.capacity_snapshot()
        assert snapshot["global"]["active"] == 2
        assert snapshot["providers"]["claude"]["active"] == 1
        assert snapshot["providers"]["claude-other"]["active"] == 1
    finally:
        if not waiting.done():
            waiting.cancel()
            try:
                await waiting
            except asyncio.CancelledError:
                pass
        if second is not None:
            await second.close()
        await first.close()
        await transport.close()


class ConcurrentUpstream:
    """Hold requests until both arrive, recording actual upstream concurrency."""

    def __init__(self) -> None:
        self.active = 0
        self.max_active = 0
        self.both_started = asyncio.Event()
        self.release = asyncio.Event()
        self._server: asyncio.AbstractServer | None = None

    async def start(self) -> str:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        socket = (self._server.sockets or [None])[0]
        assert socket is not None
        return f"http://127.0.0.1:{socket.getsockname()[1]}"

    async def close(self) -> None:
        self.release.set()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    async def _handle(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            await reader.readline()
            length = 0
            while True:
                line = await reader.readline()
                if not line or line in (b"\r\n", b"\n"):
                    break
                name, _, value = line.decode("latin-1").partition(":")
                if name.lower() == "content-length":
                    length = int(value.strip())
            if length:
                await reader.readexactly(length)
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            if self.active == 2:
                self.both_started.set()
            await self.release.wait()
            payload = b'{"ok":true}'
            writer.write(
                b"HTTP/1.1 200 OK\r\ncontent-length: "
                + str(len(payload)).encode()
                + b"\r\nconnection: close\r\n\r\n"
                + payload
            )
            await writer.drain()
        finally:
            self.active -= 1
            writer.close()
            try:
                await writer.wait_closed()
            except (ConnectionError, OSError):
                pass


async def test_mock_upstream_observes_two_distinct_conversations(monkeypatch, tmp_path):
    transport, _resources, _log_path = _transport(monkeypatch, tmp_path, target=2)
    monkeypatch.setenv("FAKE_CLI_MODE", "relay-once")
    upstream = ConcurrentUpstream()
    url = await upstream.start()
    provider = _provider(_write_cli(tmp_path), elastic=True, upstream=url)
    try:
        tasks = [
            asyncio.create_task(transport.send(provider, "", _turn())),
            asyncio.create_task(transport.send(provider, "", _other_turn())),
        ]
        await asyncio.wait_for(upstream.both_started.wait(), 5)
        assert upstream.max_active == 2
        upstream.release.set()
        responses = await asyncio.wait_for(asyncio.gather(*tasks), 5)
        assert [response.status_code for response in responses] == [200, 200]
    finally:
        await upstream.close()
        await transport.close()


async def test_upstream_429_stays_upstream_not_local_saturation(monkeypatch, tmp_path):
    transport, resources, _log_path = _transport(monkeypatch, tmp_path, target=1)
    monkeypatch.setenv("FAKE_CLI_MODE", "relay-refusal")
    body = json.dumps(
        {"type": "error", "error": {"type": "rate_limit_error", "message": "slow"}}
    ).encode()
    upstream = FakeUpstream([(429, body)])
    url = await upstream.start()
    provider = _provider(_write_cli(tmp_path), elastic=True, upstream=url)
    try:
        response = await transport.send(provider, "", _turn())
        snapshot = transport.capacity_snapshot()
        assert response.status_code == 429
        assert response.body["error"]["type"] == "rate_limit_error"
        assert snapshot["counters"]["rejected"] == 0
        assert resources.target == 1
    finally:
        await upstream.close()
        await transport.close()
