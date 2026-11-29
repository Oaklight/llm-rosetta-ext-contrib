"""The relay's outbound forward through an HTTP proxy (#1696).

The proxy here is a real listener that speaks just enough ``CONNECT``; the
origin is a real TLS server with a self-signed certificate that the test
chooses to trust (through ``SSL_CERT_FILE``, which the relay's default TLS
context reads) or not.  Nothing is mocked inside the relay.
"""

from __future__ import annotations

import asyncio
import base64
import shutil
import ssl
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from llm_rosetta_ext.claude.transport.relay import Relay, RelayError

_PROXY_VARS = (
    "https_proxy",
    "HTTPS_PROXY",
    "http_proxy",
    "HTTP_PROXY",
    "no_proxy",
    "NO_PROXY",
    "all_proxy",
    "ALL_PROXY",
)

_BODY = b'{"model":"claude-test"}'


def _make_cert(directory: Path, name: str) -> tuple[Path, Path]:
    """A self-signed certificate for ``localhost``: ``(certificate, key)``."""
    if shutil.which("openssl") is None:  # pragma: no cover - CI images have it
        pytest.skip("the openssl command is needed to make a test certificate")
    cert, key = directory / f"{name}.pem", directory / f"{name}.key"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=localhost",
            "-addext",
            "subjectAltName=DNS:localhost",
            "-keyout",
            str(key),
            "-out",
            str(cert),
        ],
        check=True,
        capture_output=True,
    )
    return cert, key


@pytest.fixture(scope="module")
def certs(tmp_path_factory: pytest.TempPathFactory) -> dict[str, tuple[Path, Path]]:
    directory = tmp_path_factory.mktemp("certs")
    return {name: _make_cert(directory, name) for name in ("origin", "stranger")}


@pytest.fixture(autouse=True)
def _clean_environment(monkeypatch: pytest.MonkeyPatch, certs) -> None:
    """No inherited proxy, and the origin's certificate is the trusted one."""
    for name in _PROXY_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SSL_CERT_FILE", str(certs["origin"][0]))
    monkeypatch.delenv("SSL_CERT_DIR", raising=False)


class Origin:
    """A TLS upstream that answers every request ``200`` and records it."""

    def __init__(self, cert: Path, key: Path) -> None:
        self.requests: list[bytes] = []
        self._context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self._context.load_cert_chain(str(cert), str(key))
        self._server: asyncio.AbstractServer | None = None
        self.port = 0

    async def start(self) -> None:
        self._server = await asyncio.start_server(
            self._handle, "127.0.0.1", 0, ssl=self._context
        )
        self.port = self._server.sockets[0].getsockname()[1]

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    async def _handle(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            length = 0
            for line in head.split(b"\r\n"):
                if line.lower().startswith(b"content-length:"):
                    length = int(line.split(b":", 1)[1])
            self.requests.append(head + await reader.readexactly(length))
            payload = b'{"ok":true}'
            writer.write(
                b"HTTP/1.1 200 OK\r\ncontent-type: application/json\r\n"
                + f"content-length: {len(payload)}\r\n\r\n".encode()
                + payload
            )
            await writer.drain()
        except (ConnectionError, ssl.SSLError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()


class Proxy:
    """A ``CONNECT`` proxy that tunnels to a fixed origin, or refuses."""

    def __init__(self, origin_port: int, *, refuse: str | None = None) -> None:
        self._origin_port = origin_port
        self._refuse = refuse
        #: The ``host:port`` of every CONNECT it received.
        self.connects: list[str] = []
        #: The header block of each CONNECT, lower-cased names.
        self.headers: list[dict[str, str]] = []
        self._server: asyncio.AbstractServer | None = None
        self.port = 0

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    async def _handle(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            head = (await reader.readuntil(b"\r\n\r\n")).decode("latin-1")
            first, *lines = head.split("\r\n")
            method, target, _ = first.split(" ", 2)
            assert method == "CONNECT", first
            self.connects.append(target)
            self.headers.append(
                {
                    key.lower(): value.strip()
                    for key, _, value in (line.partition(":") for line in lines if line)
                }
            )
            if self._refuse is not None:
                writer.write(f"HTTP/1.1 {self._refuse}\r\n\r\n".encode())
                await writer.drain()
                return
            up_reader, up_writer = await asyncio.open_connection(
                "127.0.0.1", self._origin_port
            )
            writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            await writer.drain()
            await asyncio.gather(_pipe(reader, up_writer), _pipe(up_reader, writer))
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()


async def _pipe(source: asyncio.StreamReader, sink: asyncio.StreamWriter) -> None:
    try:
        while data := await source.read(65536):
            sink.write(data)
            await sink.drain()
    except ConnectionError:
        pass
    finally:
        sink.close()


async def _post(relay: Relay) -> tuple[int, bytes]:
    """Send one turn to the relay the way the CLI does; return status, body."""
    url = urlsplit(await relay.start())
    reader, writer = await asyncio.open_connection(url.hostname, url.port)
    writer.write(
        f"POST {url.path}/v1/messages HTTP/1.1\r\nhost: relay\r\n"
        f"content-length: {len(_BODY)}\r\n\r\n".encode()
        + _BODY
    )
    await writer.drain()
    raw = await reader.read()
    writer.close()
    head, _, body = raw.partition(b"\r\n\r\n")
    return int(head.split(b" ", 2)[1]), body


@pytest.fixture()
async def origin(certs):
    server = Origin(*certs["origin"])
    await server.start()
    yield server
    await server.close()


async def _through(
    monkeypatch: pytest.MonkeyPatch,
    origin: Origin,
    proxy: Proxy,
    *,
    var: str = "HTTPS_PROXY",
    value: str | None = None,
) -> tuple[int, bytes]:
    monkeypatch.setenv(var, value or f"http://127.0.0.1:{proxy.port}")
    relay = Relay(f"https://localhost:{origin.port}", timeout=10)
    try:
        return await _post(relay)
    finally:
        await relay.close()


class TestThroughTheProxy:
    async def test_the_request_goes_through_the_proxy(self, monkeypatch, origin):
        proxy = Proxy(origin.port)
        await proxy.start()
        try:
            status, body = await _through(monkeypatch, origin, proxy)
        finally:
            await proxy.close()

        assert status == 200
        assert proxy.connects == [f"localhost:{origin.port}"]
        assert len(origin.requests) == 1
        assert origin.requests[0].endswith(_BODY)

    @pytest.mark.parametrize(
        "var", ["https_proxy", "HTTPS_PROXY", "http_proxy", "HTTP_PROXY"]
    )
    async def test_every_proxy_variable_is_read(self, monkeypatch, origin, var):
        proxy = Proxy(origin.port)
        await proxy.start()
        try:
            status, _ = await _through(monkeypatch, origin, proxy, var=var)
        finally:
            await proxy.close()

        assert status == 200
        assert len(proxy.connects) == 1

    async def test_the_https_variable_wins_over_the_http_one(self, monkeypatch, origin):
        used, unused = Proxy(origin.port), Proxy(origin.port)
        await used.start()
        await unused.start()
        monkeypatch.setenv("http_proxy", f"http://127.0.0.1:{unused.port}")
        try:
            status, _ = await _through(monkeypatch, origin, used)
        finally:
            await used.close()
            await unused.close()

        assert status == 200
        assert len(used.connects) == 1
        assert unused.connects == []

    async def test_a_scheme_less_value_is_read_as_http(self, monkeypatch, origin):
        proxy = Proxy(origin.port)
        await proxy.start()
        try:
            status, _ = await _through(
                monkeypatch, origin, proxy, value=f"127.0.0.1:{proxy.port}"
            )
        finally:
            await proxy.close()

        assert status == 200
        assert len(proxy.connects) == 1

    async def test_no_proxy_variable_means_a_direct_connection(
        self, monkeypatch, origin
    ):
        relay = Relay(f"https://localhost:{origin.port}", timeout=10)
        try:
            status, _ = await _post(relay)
        finally:
            await relay.close()

        assert status == 200
        assert len(origin.requests) == 1


class TestNoProxy:
    @pytest.mark.parametrize(
        "value", ["localhost", "*", "other.test,localhost", ".localhost,localhost"]
    )
    async def test_a_listed_host_is_reached_directly(self, monkeypatch, origin, value):
        proxy = Proxy(origin.port)
        await proxy.start()
        monkeypatch.setenv("NO_PROXY", value)
        try:
            status, _ = await _through(monkeypatch, origin, proxy)
        finally:
            await proxy.close()

        assert status == 200
        assert proxy.connects == []
        assert len(origin.requests) == 1

    async def test_an_unlisted_host_still_uses_the_proxy(self, monkeypatch, origin):
        proxy = Proxy(origin.port)
        await proxy.start()
        monkeypatch.setenv("no_proxy", "other.test,.internal")
        try:
            status, _ = await _through(monkeypatch, origin, proxy)
        finally:
            await proxy.close()

        assert status == 200
        assert len(proxy.connects) == 1

    async def test_a_plain_http_loopback_upstream_ignores_the_proxy(self, monkeypatch):
        monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
        assert Relay("http://127.0.0.1:8080")._proxy is None


class TestFailures:
    async def test_a_refused_connect_is_a_clear_connection_error(
        self, monkeypatch, origin
    ):
        proxy = Proxy(origin.port, refuse="403 Forbidden")
        await proxy.start()
        try:
            status, body = await _through(monkeypatch, origin, proxy)
        finally:
            await proxy.close()

        message = body.decode()
        assert status == 502
        assert f"the proxy 127.0.0.1:{proxy.port} refused CONNECT" in message
        assert f"localhost:{origin.port}" in message
        assert "403 Forbidden" in message
        assert origin.requests == []

    async def test_a_proxy_nobody_answers_names_the_proxy(self, monkeypatch, origin):
        dead = Proxy(origin.port)
        await dead.start()
        port = dead.port
        await dead.close()
        monkeypatch.setenv("HTTPS_PROXY", f"http://127.0.0.1:{port}")
        relay = Relay(f"https://localhost:{origin.port}", timeout=10)
        try:
            status, body = await _post(relay)
        finally:
            await relay.close()

        assert status == 502
        assert f"through the proxy 127.0.0.1:{port}" in body.decode()
        assert origin.requests == []

    async def test_a_failed_certificate_check_is_not_swallowed(
        self, monkeypatch, certs, origin
    ):
        # The tunnel is fine; the certificate behind it is one nobody trusts.
        monkeypatch.setenv("SSL_CERT_FILE", str(certs["stranger"][0]))
        proxy = Proxy(origin.port)
        await proxy.start()
        try:
            status, body = await _through(monkeypatch, origin, proxy)
        finally:
            await proxy.close()

        assert status == 502
        assert "CERTIFICATE_VERIFY_FAILED" in body.decode()
        assert len(proxy.connects) == 1
        assert origin.requests == []

    async def test_a_malformed_proxy_variable_is_refused_up_front(self, monkeypatch):
        monkeypatch.setenv("HTTPS_PROXY", "socks5://127.0.0.1:1080")
        with pytest.raises(RelayError, match=r"http://host\[:port\]"):
            Relay("https://api.example.com")


class TestProxyCredential:
    async def test_the_credential_is_sent_to_the_proxy_only(self, monkeypatch, origin):
        proxy = Proxy(origin.port)
        await proxy.start()
        try:
            status, _ = await _through(
                monkeypatch,
                origin,
                proxy,
                value=f"http://ann:p%40ss@127.0.0.1:{proxy.port}",
            )
        finally:
            await proxy.close()

        token = base64.b64encode(b"ann:p@ss").decode()
        assert status == 200
        assert proxy.headers[0]["proxy-authorization"] == f"Basic {token}"
        # The origin's request is the CLI's own; no proxy header rides on it.
        assert b"proxy-authorization" not in origin.requests[0].lower()

    async def test_the_credential_never_reaches_an_error_message(
        self, monkeypatch, origin
    ):
        proxy = Proxy(origin.port, refuse="407 Proxy Authentication Required")
        await proxy.start()
        try:
            status, body = await _through(
                monkeypatch,
                origin,
                proxy,
                value=f"http://ann:hunter2@127.0.0.1:{proxy.port}",
            )
        finally:
            await proxy.close()

        assert status == 502
        assert "407" in body.decode()
        assert "hunter2" not in body.decode()
