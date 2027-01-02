"""A small ACP (Agent Client Protocol) client over a child's stdio.

The official Antigravity CLI speaks ACP as newline-delimited JSON-RPC 2.0.
This module owns only the wire: start the process, frame messages, match
responses to requests, route ``session/update`` notifications and answer the
agent's own requests (``session/request_permission``).  Session and turn
policy live in :mod:`.transport`.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import os
import signal
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any

#: Upper bound on one JSON-RPC message line.
_MESSAGE_LIMIT = 16 * 1024 * 1024

UpdateCallback = Callable[[str, dict[str, Any]], Awaitable[None] | None]
RequestCallback = Callable[[str, dict[str, Any]], Awaitable[dict[str, Any]]]


class AcpError(Exception):
    """The ACP process or protocol failed the call."""

    status_code = 502


class AcpTimeoutError(AcpError, TimeoutError):
    """The agent did not answer a request in time."""


class AcpRpcError(AcpError):
    """The agent answered a JSON-RPC error."""

    def __init__(self, code: Any, message: str) -> None:
        super().__init__(f"ACP error {code}: {message}")
        self.code = code
        self.rpc_message = message


class AcpProcessError(AcpError):
    """The agent process exited or its pipe broke."""


class AcpConnection:
    """One agent child process spoken to over ACP stdio."""

    def __init__(
        self,
        argv: Sequence[str],
        *,
        cwd: str,
        env: Mapping[str, str],
        on_update: UpdateCallback,
        on_request: RequestCallback,
        client_info: Mapping[str, str],
    ) -> None:
        self._argv = [str(part) for part in argv]
        self._cwd = cwd
        self._env = dict(env)
        self._on_update = on_update
        self._on_request = on_request
        self._client_info = dict(client_info)
        self._proc: asyncio.subprocess.Process | None = None
        self._ids = itertools.count(1)
        self._pending: dict[int, asyncio.Future[Any]] = {}
        self._write_lock = asyncio.Lock()
        self._tasks: set[asyncio.Task[Any]] = set()
        self._reader_task: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._stderr_tail = ""
        self._closed = False
        self.agent_info: dict[str, Any] = {}
        self.agent_capabilities: dict[str, Any] = {}
        self.protocol_version: Any = None

    # -- lifecycle ----------------------------------------------------------

    @property
    def pid(self) -> int | None:
        return self._proc.pid if self._proc is not None else None

    @property
    def alive(self) -> bool:
        return (
            not self._closed
            and self._proc is not None
            and self._proc.returncode is None
        )

    @property
    def stderr_tail(self) -> str:
        return self._stderr_tail[-2000:]

    async def start(self) -> None:
        """Spawn the child and start its readers."""
        if self.alive:
            return
        try:
            self._proc = await asyncio.create_subprocess_exec(
                *self._argv,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=self._cwd,
                env=self._env,
                limit=_MESSAGE_LIMIT,
                start_new_session=True,
            )
        except OSError as exc:
            raise AcpProcessError(f"cannot start {self._argv[0]!r}: {exc}") from exc
        self._closed = False
        self._reader_task = asyncio.create_task(self._read_stdout())
        self._stderr_task = asyncio.create_task(self._read_stderr())

    async def initialize(self, timeout: float = 60.0) -> dict[str, Any]:
        """Perform the ACP handshake."""
        result = await self.request(
            "initialize",
            {
                "protocolVersion": 1,
                "clientInfo": self._client_info,
                "clientCapabilities": {
                    "fs": {"readTextFile": False, "writeTextFile": False},
                    "terminal": False,
                },
            },
            timeout=timeout,
        )
        self.protocol_version = result.get("protocolVersion")
        self.agent_info = result.get("agentInfo") or result.get("agent_info") or {}
        self.agent_capabilities = (
            result.get("agentCapabilities") or result.get("agent_capabilities") or {}
        )
        return result

    def capability(self, name: str) -> Any:
        """Read one advertised ``agentCapabilities`` value (both spellings)."""
        caps = self.agent_capabilities
        if not isinstance(caps, dict):
            return None
        for key in (name, _snake_case(name)):
            value = caps.get(key)
            if value is not None:
                return value
        return None

    def session_capability(self, name: str) -> bool:
        """Whether the agent advertises a ``sessionCapabilities`` flag."""
        caps = self.capability("sessionCapabilities")
        if not isinstance(caps, dict):
            return False
        for key in (name, _snake_case(name)):
            if caps.get(key) is not None:
                return True
        return False

    async def close(self) -> None:
        """Stop the child and fail every pending request."""
        if self._closed and self._proc is None:
            return
        self._closed = True
        proc = self._proc
        self._proc = None
        for task in list(self._tasks):
            task.cancel()
        for future in list(self._pending.values()):
            if not future.done():
                future.set_exception(AcpProcessError("the ACP agent closed"))
        self._pending.clear()
        if proc is not None and proc.returncode is None:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(proc.pid, signal.SIGTERM)
            try:
                await asyncio.wait_for(proc.wait(), timeout=3.0)
            except (TimeoutError, asyncio.TimeoutError):
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(proc.pid, signal.SIGKILL)
                with contextlib.suppress(Exception):
                    await proc.wait()
        for task in (self._reader_task, self._stderr_task):
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
        self._reader_task = None
        self._stderr_task = None

    # -- requests -----------------------------------------------------------

    async def request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Send one request and wait for its result."""
        if not self.alive:
            raise AcpProcessError("the ACP agent is not running")
        rpc_id = next(self._ids)
        loop = asyncio.get_running_loop()
        future: asyncio.Future[Any] = loop.create_future()
        self._pending[rpc_id] = future
        try:
            await self._send(
                {
                    "jsonrpc": "2.0",
                    "id": rpc_id,
                    "method": method,
                    "params": params or {},
                }
            )
            try:
                answer = await asyncio.wait_for(future, timeout)
            except (TimeoutError, asyncio.TimeoutError):
                raise AcpTimeoutError(
                    f"the ACP agent did not answer {method!r} in time"
                ) from None
            if isinstance(answer, Exception):
                raise answer
            return answer if isinstance(answer, dict) else {}
        finally:
            self._pending.pop(rpc_id, None)

    async def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        """Send a JSON-RPC notification."""
        await self._send({"jsonrpc": "2.0", "method": method, "params": params or {}})

    async def cancel_session(self, session_id: str) -> None:
        """Ask the agent to cancel the turn on *session_id*."""
        with contextlib.suppress(AcpError, OSError):
            await self.notify("session/cancel", {"sessionId": session_id})

    async def close_session(self, session_id: str) -> None:
        """Best-effort ``session/close``."""
        if not self.alive:
            return
        with contextlib.suppress(AcpError, OSError, TimeoutError):
            await self.request("session/close", {"sessionId": session_id}, timeout=5.0)

    # -- wire ---------------------------------------------------------------

    async def _send(self, message: dict[str, Any]) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None or proc.returncode is not None:
            raise AcpProcessError("the ACP agent is not running")
        data = (json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8")
        async with self._write_lock:
            try:
                proc.stdin.write(data)
                await proc.stdin.drain()
            except (BrokenPipeError, ConnectionResetError, OSError) as exc:
                raise AcpProcessError(
                    f"writing to the ACP agent failed: {exc}"
                ) from exc

    async def _read_stdout(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        try:
            while True:
                line = await proc.stdout.readline()
                if not line:
                    break
                text = line.decode("utf-8", "replace").strip()
                if not text:
                    continue
                try:
                    message = json.loads(text)
                except ValueError:
                    continue
                if not isinstance(message, dict):
                    continue
                await self._dispatch(message)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - one bad read must not kill the loop unobserved
            pass
        finally:
            self._fail_pending(AcpProcessError("the ACP agent exited"))

    async def _read_stderr(self) -> None:
        proc = self._proc
        if proc is None or proc.stderr is None:
            return
        try:
            while True:
                chunk = await proc.stderr.read(4096)
                if not chunk:
                    break
                self._stderr_tail = (
                    self._stderr_tail + chunk.decode("utf-8", "replace")
                )[-8192:]
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            return

    def _fail_pending(self, error: Exception) -> None:
        for future in list(self._pending.values()):
            if not future.done():
                future.set_exception(error)

    async def _dispatch(self, message: dict[str, Any]) -> None:
        if "method" in message:
            rpc_id = message.get("id")
            method = str(message.get("method") or "")
            params = message.get("params") or {}
            if not isinstance(params, dict):
                params = {}
            if rpc_id is None:
                if method == "session/update":
                    session_id = str(
                        params.get("sessionId") or params.get("session_id") or ""
                    )
                    update = params.get("update") or {}
                    if isinstance(update, dict) and session_id:
                        result = self._on_update(session_id, update)
                        if asyncio.iscoroutine(result):
                            await result
                return
            task = asyncio.create_task(self._answer_request(rpc_id, method, params))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
            return
        rpc_id = message.get("id")
        if rpc_id is None:
            return
        future = self._pending.get(rpc_id)
        if future is None or future.done():
            return
        if "error" in message:
            error = message.get("error") or {}
            future.set_exception(
                AcpRpcError(error.get("code"), str(error.get("message") or "ACP error"))
            )
        else:
            future.set_result(message.get("result"))

    async def _answer_request(
        self, rpc_id: Any, method: str, params: dict[str, Any]
    ) -> None:
        try:
            result = await self._on_request(method, params)
        except AcpRpcError as exc:
            await self._reply(
                {
                    "jsonrpc": "2.0",
                    "id": rpc_id,
                    "error": {"code": exc.code or -32603, "message": exc.rpc_message},
                }
            )
            return
        except Exception as exc:  # noqa: BLE001 - a handler bug must answer the agent
            await self._reply(
                {
                    "jsonrpc": "2.0",
                    "id": rpc_id,
                    "error": {"code": -32603, "message": str(exc)},
                }
            )
            return
        await self._reply({"jsonrpc": "2.0", "id": rpc_id, "result": result})

    async def _reply(self, message: dict[str, Any]) -> None:
        with contextlib.suppress(AcpError, OSError):
            await self._send(message)


def _snake_case(name: str) -> str:
    out: list[str] = []
    for index, char in enumerate(name):
        if char.isupper() and index:
            out.append("_")
        out.append(char.lower())
    return "".join(out)
