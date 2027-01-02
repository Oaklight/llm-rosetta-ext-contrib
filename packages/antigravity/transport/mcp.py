"""Loopback HTTP MCP server that bridges a request's tools to agy.

An ACP agent receives tools through MCP, not the prompt.  ``session/new``
names an MCP server URL; this module serves the request's tools there and
parks every ``tools/call`` until the API client returns the tool result on a
later request.  Only loopback is bound and each session gets an unguessable
path token.

The implementation is self-contained (standard library only) so the
extension does not depend on the gateway's own ACP transport.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import secrets
import time
from dataclasses import dataclass, field
from typing import Any

from .profile import MCP_SERVER_NAME

#: How long one MCP ``tools/call`` may wait for the client's result.
DEFAULT_CALL_TIMEOUT = 3600.0

_MCP_PROTOCOL = "2025-11-25"
_MCP_DISCOVERY_PROTOCOL = "2026-07-28"

#: Agent meta-tools that address this bridge instead of a host tool.
_MCP_META_TOOLS = frozenset(
    {
        "call_mcp_tool",
        "list_resources",
        "read_resource",
        "list_prompts",
        "get_prompt",
    }
)

#: Ways agents spell one of this server's tools directly.
_BRIDGED_NAME_FORMS = (
    "mcp_{server}_{tool}",
    "mcp__{server}__{tool}",
    "mcp_{server}__{tool}",
    "mcp__{server}__{tool}",
    "{server}_{tool}",
    "{server}__{tool}",
    "{server}:{tool}",
    "{server}: {tool}",
    "{server}/{tool}",
)


def _text_of(value: Any) -> str:
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        return str(value)


@dataclass
class PendingCall:
    """One bridged tool call waiting for the API client's result."""

    call_id: str
    tool_name: str
    arguments: dict[str, Any]
    future: asyncio.Future[dict[str, Any]] = field(repr=False)
    rpc_id: Any = None
    created: float = field(default_factory=time.monotonic)


class ToolBridge:
    """One session's tools and its outstanding bridged calls."""

    def __init__(
        self,
        tools: list[dict[str, Any]],
        *,
        call_timeout: float = DEFAULT_CALL_TIMEOUT,
    ) -> None:
        self._tools: list[dict[str, Any]] = []
        for tool in tools:
            name = tool.get("name")
            if not isinstance(name, str) or not name:
                continue
            parameters = tool.get("parameters")
            if not isinstance(parameters, dict) or not parameters:
                parameters = {"type": "object", "properties": {}}
            self._tools.append(
                {
                    "name": name,
                    "description": str(tool.get("description") or ""),
                    "inputSchema": parameters,
                    "_meta": {"antigravity/alwaysLoad": True},
                }
            )
        self._by_name = {tool["name"]: tool for tool in self._tools}
        self._call_timeout = call_timeout
        self._pending: dict[str, PendingCall] = {}
        self._closed = False
        self._on_call: list[Any] = []

    @property
    def empty(self) -> bool:
        return not self._tools

    @property
    def closed(self) -> bool:
        return self._closed

    def tools(self) -> list[dict[str, Any]]:
        return list(self._tools)

    def names(self) -> set[str]:
        return set(self._by_name)

    def pending_ids(self) -> list[str]:
        return list(self._pending)

    def pending(self) -> list[PendingCall]:
        return list(self._pending.values())

    def set_notifier(self, callback: Any) -> None:
        """Register a callback invoked when a new bridged call arrives."""
        self._on_call.append(callback)

    def may_allow(self, tool_call: dict[str, Any]) -> bool:
        """Whether a permission request belongs to a declared bridged tool."""
        call_id = tool_call.get("toolCallId") or tool_call.get("tool_call_id")
        if isinstance(call_id, str) and any(
            call.call_id == call_id or call.rpc_id == call_id
            for call in self._pending.values()
        ):
            return True
        name = tool_call.get("name")
        if not isinstance(name, str):
            name = tool_call.get("title")
        args = tool_call.get("args")
        if not isinstance(args, dict):
            args = tool_call.get("rawInput") or tool_call.get("raw_input")
        if isinstance(name, str) and name in _MCP_META_TOOLS and isinstance(args, dict):
            server = (
                args.get("ServerName")
                or args.get("serverName")
                or args.get("server_name")
            )
            if isinstance(server, str) and server == MCP_SERVER_NAME:
                if name != "call_mcp_tool":
                    return True
                tool = (
                    args.get("ToolName")
                    or args.get("toolName")
                    or args.get("tool_name")
                )
                return isinstance(tool, str) and tool in self._by_name
        if not isinstance(name, str):
            return False
        for declared in self._by_name:
            if name == declared:
                return True
            for form in _BRIDGED_NAME_FORMS:
                if name == form.format(server=MCP_SERVER_NAME, tool=declared):
                    return True
        return False

    async def begin_call(
        self, tool_name: str, arguments: Any, *, rpc_id: Any = None
    ) -> dict[str, Any]:
        if self._closed:
            return _error_result("the ACP session closed before the tool could run")
        if tool_name not in self._by_name:
            return _error_result(f"unknown tool {tool_name!r} on this lane")
        args = arguments if isinstance(arguments, dict) else {}
        call_id = f"call_{secrets.token_hex(12)}"
        loop = asyncio.get_running_loop()
        future: asyncio.Future[dict[str, Any]] = loop.create_future()
        call = PendingCall(
            call_id=call_id,
            tool_name=tool_name,
            arguments=args,
            future=future,
            rpc_id=rpc_id,
        )
        self._pending[call_id] = call
        for callback in list(self._on_call):
            with contextlib.suppress(Exception):
                callback(call)
        try:
            return await asyncio.wait_for(future, self._call_timeout)
        except (TimeoutError, asyncio.TimeoutError):
            return _error_result("the client did not return a tool result in time")
        finally:
            self._pending.pop(call_id, None)

    def resolve(self, call_id: str, result: Any, *, is_error: bool = False) -> bool:
        call = self._pending.get(call_id)
        if call is None or call.future.done():
            return False
        call.future.set_result(_content_result(result, is_error=is_error))
        return True

    def fail(self, call_id: str, message: str) -> bool:
        call = self._pending.get(call_id)
        if call is None or call.future.done():
            return False
        call.future.set_result(_error_result(message))
        return True

    def close(self, message: str = "the ACP session closed") -> None:
        if self._closed:
            return
        self._closed = True
        for call in list(self._pending.values()):
            if not call.future.done():
                call.future.set_result(_error_result(message))


def _content_result(result: Any, *, is_error: bool = False) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": _text_of(result)}],
        "isError": bool(is_error),
    }


def _error_result(message: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": message}], "isError": True}


class McpServer:
    """The loopback HTTP endpoint serving every session's bridge."""

    def __init__(self) -> None:
        self._server: asyncio.AbstractServer | None = None
        self._port = 0
        self._bridges: dict[str, ToolBridge] = {}
        self._lock = asyncio.Lock()

    @property
    def port(self) -> int:
        return self._port

    async def register(self, bridge: ToolBridge) -> str:
        await self._ensure_started()
        token = secrets.token_urlsafe(24)
        self._bridges[token] = bridge
        return f"http://127.0.0.1:{self._port}/mcp/{token}"

    def unregister(self, url: str) -> None:
        token = url.rsplit("/", 1)[-1]
        bridge = self._bridges.pop(token, None)
        if bridge is not None:
            bridge.close()
        if not self._bridges and self._server is not None:
            server = self._server
            self._server = None
            self._port = 0
            server.close()

    async def close(self) -> None:
        for bridge in list(self._bridges.values()):
            bridge.close()
        self._bridges.clear()
        if self._server is not None:
            self._server.close()
            with contextlib.suppress(Exception):
                await self._server.wait_closed()
            self._server = None
            self._port = 0

    async def _ensure_started(self) -> None:
        async with self._lock:
            if self._server is not None:
                return
            self._server = await asyncio.start_server(
                self._handle_connection, "127.0.0.1", 0
            )
            sockets = self._server.sockets or []
            self._port = int(sockets[0].getsockname()[1]) if sockets else 0

    async def _handle_connection(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            while True:
                request = await _read_request(reader)
                if request is None:
                    return
                method, path, _headers, body = request
                await self._dispatch(method, path, body, writer)
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        except Exception:  # noqa: BLE001 - one connection must not kill the server
            pass
        finally:
            with contextlib.suppress(Exception):
                writer.close()
                await writer.wait_closed()

    async def _dispatch(
        self,
        method: str,
        path: str,
        body: bytes,
        writer: asyncio.StreamWriter,
    ) -> None:
        token = path.split("?", 1)[0].rsplit("/", 1)[-1]
        bridge = self._bridges.get(token)
        if bridge is None:
            await _send(writer, 404, b'{"error":"unknown session"}')
            return
        if method == "GET":
            await _send(writer, 405, b'{"error":"only POST is supported"}')
            return
        if method == "DELETE":
            await _send(writer, 200, b"")
            return
        if method != "POST":
            await _send(writer, 405, b'{"error":"method not allowed"}')
            return
        try:
            payload = json.loads(body or b"null")
        except ValueError:
            await _send(writer, 400, b'{"error":"invalid JSON"}')
            return
        if isinstance(payload, list):
            answers = [await self._answer(bridge, item) for item in payload]
            answers = [answer for answer in answers if answer is not None]
            if not answers:
                await _send(writer, 202, b"")
            else:
                await _send(writer, 200, json.dumps(answers).encode())
            return
        answer = await self._answer(bridge, payload)
        if answer is None:
            await _send(writer, 202, b"")
        else:
            await _send(writer, 200, json.dumps(answer).encode())

    async def _answer(self, bridge: ToolBridge, message: Any) -> dict[str, Any] | None:
        if not isinstance(message, dict):
            return _rpc_error(None, -32600, "invalid request")
        rpc_id = message.get("id")
        method = message.get("method")
        params = message.get("params") or {}
        if not isinstance(params, dict):
            params = {}
        if not isinstance(method, str):
            return _rpc_error(rpc_id, -32600, "missing method")
        if rpc_id is None:
            return None
        if method == "server/discover":
            return _rpc_result(
                rpc_id,
                {
                    "protocolVersions": [_MCP_DISCOVERY_PROTOCOL, _MCP_PROTOCOL],
                    "serverInfo": _server_info(),
                    "capabilities": {"tools": {"listChanged": False}},
                },
            )
        if method == "initialize":
            requested = params.get("protocolVersion")
            version = requested if isinstance(requested, str) else _MCP_PROTOCOL
            return _rpc_result(
                rpc_id,
                {
                    "protocolVersion": version,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": _server_info(),
                },
            )
        if method == "ping":
            return _rpc_result(rpc_id, {})
        if method in ("tools/list", "tools/list_changed"):
            return _rpc_result(rpc_id, {"tools": bridge.tools()})
        if method == "tools/call":
            name = params.get("name")
            if not isinstance(name, str):
                return _rpc_error(rpc_id, -32602, "tools/call needs a name")
            return _rpc_result(
                rpc_id,
                await bridge.begin_call(name, params.get("arguments"), rpc_id=rpc_id),
            )
        if method in ("resources/list", "resources/templates/list", "prompts/list"):
            key = "resourceTemplates" if "templates" in method else method.split("/")[0]
            return _rpc_result(rpc_id, {key: []})
        if method == "logging/setLevel":
            return _rpc_result(rpc_id, {})
        return _rpc_error(rpc_id, -32601, f"method {method!r} is not supported")


def _server_info() -> dict[str, Any]:
    return {"name": "llm-rosetta-antigravity", "version": ""}


def _rpc_result(rpc_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": rpc_id, "result": result}


def _rpc_error(rpc_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": code, "message": message}}


async def _read_request(
    reader: asyncio.StreamReader,
) -> tuple[str, str, dict[str, str], bytes] | None:
    try:
        line = await reader.readline()
    except (asyncio.IncompleteReadError, ConnectionError):
        return None
    if not line:
        return None
    while line in (b"\r\n", b"\n"):
        line = await reader.readline()
        if not line:
            return None
    parts = line.decode("latin-1").strip().split(" ")
    if len(parts) < 2:
        return None
    method, path = parts[0], parts[1]
    headers: dict[str, str] = {}
    while True:
        raw = await reader.readline()
        if not raw or raw in (b"\r\n", b"\n"):
            break
        name, _, value = raw.decode("latin-1").partition(":")
        headers[name.strip().lower()] = value.strip()
    length = int(headers.get("content-length") or 0)
    body = await reader.readexactly(length) if length else b""
    return method, path, headers, body


async def _send(
    writer: asyncio.StreamWriter,
    status: int,
    body: bytes,
    *,
    content_type: str = "application/json",
) -> None:
    reason = {
        200: "OK",
        202: "Accepted",
        204: "No Content",
        400: "Bad Request",
        404: "Not Found",
        405: "Method Not Allowed",
    }.get(status, "Error")
    head = (
        f"HTTP/1.1 {status} {reason}\r\n"
        f"Content-Type: {content_type}\r\n"
        f"Content-Length: {len(body)}\r\n"
        "Connection: keep-alive\r\n\r\n"
    ).encode("latin-1")
    writer.write(head + body)
    await writer.drain()
