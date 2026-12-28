"""Real loopback sockets exercise streaming and HTTP framing through the relay."""
import asyncio

import pytest

from llm_rosetta_ext.claude.transport.relay import Relay


async def _start_exchange(origin_handler, timeout=2):
    server = await asyncio.start_server(origin_handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    relay = Relay(f"http://127.0.0.1:{port}", timeout=timeout)
    url = await relay.start()
    from urllib.parse import urlsplit
    parsed = urlsplit(url)
    reader, writer = await asyncio.open_connection(parsed.hostname, parsed.port)
    writer.write(f"POST {parsed.path}/v1/messages HTTP/1.1\r\nhost: localhost\r\ncontent-length: 2\r\n\r\n{{}}".encode())
    await writer.drain()
    return server, relay, reader, writer


async def _request(reader):
    await reader.readuntil(b"\r\n\r\n")
    await reader.readexactly(2)


async def _close(server, relay, writer):
    writer.close()
    await writer.wait_closed()
    await relay.close()
    server.close()
    await server.wait_closed()


@pytest.mark.asyncio
async def test_chunk_streams_before_remainder_and_preserves_framing():
    release = asyncio.Event()
    first = b"data: first\n\n"
    rest = b"data: second\n\n"
    wire = f"{len(first) + len(rest):x};foo=bar\r\n".encode() + first + rest + b"\r\n0;end=yes\r\nX-Trailer: yes\r\n\r\n"

    async def origin(reader, writer):
        try:
            await _request(reader)
            writer.write(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\nContent-Type: text/event-stream\r\n\r\n" + wire[:wire.index(first) + len(first)])
            await writer.drain()
            await release.wait()
            for byte in wire[wire.index(first) + len(first):]:
                writer.write(bytes([byte]))
                await writer.drain()
                await asyncio.sleep(0)
        finally:
            writer.close()
            await writer.wait_closed()

    server, relay, reader, writer = await _start_exchange(origin)
    try:
        headers = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 1)
        assert b"transfer-encoding: chunked" in headers.lower()
        prefix = wire[:wire.index(first) + len(first)]
        assert await asyncio.wait_for(reader.readexactly(len(prefix)), 1) == prefix
        release.set()
        assert prefix + await asyncio.wait_for(reader.read(), 1) == wire
    finally:
        release.set()
        await _close(server, relay, writer)


@pytest.mark.asyncio
@pytest.mark.parametrize("suffix,timeout", [(b"abc", 2), (b"abc\r", 2), (b"abc", 0.15)])
async def test_truncated_or_timed_out_chunk_never_appends_another_response(suffix, timeout):
    async def origin(reader, writer):
        try:
            await _request(reader)
            writer.write(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n3\r\n" + suffix)
            await writer.drain()
            if timeout < 1:
                await asyncio.sleep(0.4)
        finally:
            writer.close()
            await writer.wait_closed()

    server, relay, reader, writer = await _start_exchange(origin, timeout)
    try:
        result = await asyncio.wait_for(reader.read(), 1)
        assert result.count(b"HTTP/1.1") == 1
        assert result.endswith(b"3\r\nabc")
    finally:
        await _close(server, relay, writer)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["close", "cancel", "disconnect", "timeout"])
async def test_active_forward_is_cancelled_and_upstream_closed(mode):
    started = asyncio.Event()
    closed = asyncio.Event()

    async def origin(reader, writer):
        try:
            await _request(reader)
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n\r\ndata: one\n\n")
            await writer.drain()
            started.set()
            await reader.read()
        finally:
            writer.close()
            await writer.wait_closed()
            closed.set()

    server, relay, reader, writer = await _start_exchange(origin, 0.2 if mode in ("timeout", "disconnect") else 2)
    try:
        await asyncio.wait_for(started.wait(), 1)
        assert b"data: one\n\n" in await asyncio.wait_for(reader.read(4096), 1)
        if mode == "close":
            await asyncio.wait_for(relay.close(), 1)
        elif mode == "cancel":
            next(iter(relay._handlers)).cancel()
        elif mode == "disconnect":
            writer.close()
            await writer.wait_closed()
        else:
            assert await asyncio.wait_for(reader.read(), 1) == b""
        await asyncio.wait_for(closed.wait(), 1)
        assert all(task.done() for task in relay._handlers)
    finally:
        await _close(server, relay, writer)


@pytest.mark.asyncio
@pytest.mark.parametrize("framing", ["length", "eof"])
async def test_sse_split_across_reads_and_eof(framing):
    release = asyncio.Event()
    first = b"event: message\r\ndata: first\r\n\r\n"
    second = b"data: second\n\n"
    async def origin(reader, writer):
        try:
            await _request(reader)
            length = f"Content-Length: {len(first + second)}\r\n".encode() if framing == "length" else b""
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n" + length + b"\r\n" + first)
            await writer.drain()
            await release.wait()
            for byte in second:
                writer.write(bytes([byte]))
                await writer.drain()
                await asyncio.sleep(0)
        finally:
            writer.close()
            await writer.wait_closed()
    server, relay, reader, writer = await _start_exchange(origin)
    try:
        await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 1)
        assert await asyncio.wait_for(reader.readexactly(len(first)), 1) == first
        release.set()
        assert await asyncio.wait_for(reader.read(), 1) == second
    finally:
        release.set()
        await _close(server, relay, writer)


@pytest.mark.asyncio
async def test_chunk_copy_respects_backpressure():
    from llm_rosetta_ext.claude.transport.relay import _copy_chunked, _CHUNK
    reader = asyncio.StreamReader()
    reader.feed_data(f"{_CHUNK * 3:x}\r\n".encode() + b"x" * (_CHUNK * 3) + b"\r\n0\r\n\r\n")
    reader.feed_eof()
    blocked = asyncio.Event()
    release = asyncio.Event()
    class Writer:
        def __init__(self):
            self.total = 0
        def write(self, data):
            self.total += len(data)
        async def drain(self):
            blocked.set()
            await release.wait()
    writer = Writer()
    task = asyncio.create_task(_copy_chunked(reader, writer))
    try:
        await asyncio.wait_for(blocked.wait(), 1)
        assert writer.total <= _CHUNK + 32
        release.set()
        await asyncio.wait_for(task, 1)
        assert writer.total > _CHUNK * 3
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_half_close_receives_slow_complete_response():
    async def origin(reader, writer):
        try:
            await _request(reader)
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 6\r\n\r\nabc")
            await writer.drain()
            await asyncio.sleep(0.1)
            writer.write(b"def")
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()
    server, relay, reader, writer = await _start_exchange(origin)
    try:
        writer.write_eof()
        assert b"abcdef" in await asyncio.wait_for(reader.read(), 1)
    finally:
        await _close(server, relay, writer)


@pytest.mark.asyncio
async def test_slow_socket_reader_receives_large_response():
    payload = b"x" * (4 * 1024 * 1024)
    async def origin(reader, writer):
        try:
            await _request(reader)
            writer.write(f"HTTP/1.1 200 OK\r\nContent-Length: {len(payload)}\r\n\r\n".encode())
            for offset in range(0, len(payload), 65536):
                writer.write(payload[offset:offset + 65536])
                await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()
    server, relay, reader, writer = await _start_exchange(origin, 10)
    try:
        writer.write_eof()
        await reader.readuntil(b"\r\n\r\n")
        await asyncio.sleep(0.1)
        result = bytearray()
        while True:
            part = await asyncio.wait_for(reader.read(32768), 2)
            if not part:
                break
            result.extend(part)
            await asyncio.sleep(0.001)
        assert result == payload
    finally:
        await _close(server, relay, writer)


@pytest.mark.asyncio
async def test_reset_client_closes_active_upstream_on_write():
    started = asyncio.Event()
    closed = asyncio.Event()
    release = asyncio.Event()
    async def origin(reader, writer):
        try:
            await _request(reader)
            writer.write(b"HTTP/1.1 200 OK\r\n\r\nfirst")
            await writer.drain()
            started.set()
            await release.wait()
            for _ in range(20):
                writer.write(b"x" * 65536)
                await writer.drain()
                await asyncio.sleep(0.01)
            await reader.read()
        except (ConnectionError, OSError):
            pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except (ConnectionError, OSError):
                pass
            closed.set()
    server, relay, reader, writer = await _start_exchange(origin, 3)
    try:
        await asyncio.wait_for(started.wait(), 1)
        await asyncio.wait_for(reader.readuntil(b"first"), 1)
        writer.transport.abort()
        release.set()
        await asyncio.wait_for(closed.wait(), 2)
        await asyncio.sleep(0)
        assert all(task.done() for task in relay._handlers)
    finally:
        release.set()
        await _close(server, relay, writer)
