"""The ``antigravity_acp`` transport: agy 1.6.x over the Agent Client Protocol.

The extension ships this transport itself so the lane does not depend on the
gateway's built-in ACP transport.  It keeps the gateway's ``acp`` turn body
and chunk shapes (the format converter is unchanged) and implements the
Antigravity-specific parts:

* starts ``agy acp --process-per-session`` in a gateway-owned profile with
  agy's default agent (no ``--agent``, which agy bills at ~4x quota);
* fences agy's built-in tools through the profile, ``_meta`` disabledTools,
  the ACP permission gate and a built-in-tool frame guard;
* bridges the request's tools over a loopback HTTP MCP server, parking each
  ``tools/call`` until the next API request brings its result;
* reads the model list from the ACP session (``models.availableModels`` and
  the ``model`` config option) and switches models in place;
* reuses an agent session when the next request extends the history it
  already saw, and replays into a fresh session otherwise.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import time
from collections import deque
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from typing import Any

from llm_rosetta.contracts.transport import (
    UpstreamConnectionError,
    UpstreamResponse,
    UpstreamStream,
)

from ._compat import (
    LaneSaturatedError,
    current_lane_request_context,
)
from .admission import _Admission
from .client import (
    AcpConnection,
    AcpError,
    AcpRpcError,
)
from .mcp import McpServer, PendingCall, ToolBridge
from .resources import ResourceController
from .profile import (
    MCP_SERVER_NAME,
    OptionsError,
    ensure_profile,
    harden_argv,
    isolation_env,
    neutralise_slash_commands,
    parse_options,
    session_meta,
    version_problem,
)

logger = logging.getLogger("llm_rosetta_ext.antigravity")

CHUNK_SESSION_START = "session_start"
CHUNK_TEXT = "text"
CHUNK_THOUGHT = "thought"
CHUNK_USAGE = "usage"
CHUNK_TOOL_CALL = "tool_call"
CHUNK_STOP = "stop"
CHUNK_ERROR = "error"

_SIGN_IN_HINTS = (
    "failed to start",
    "not signed in",
    "sign in",
    "sign-in",
    "authenticate",
    "login",
    "unauthenticated",
)

_CLEANUP_TIMEOUT = 5.0
_END = "__end__"
_ERROR = "__error__"
_MCP_CALL = "__mcp_call__"
_MODEL_CACHE_TTL = 300.0

#: Queue-wait and stage samples kept per transport.  Bounded: a live
#: distribution for diagnostics and the request-log profile, not a history.
_SAMPLE_LIMIT = 256


def _distribution(values: Any) -> dict[str, Any]:
    """Count/average/p50/p95/max over a bounded sample."""
    samples = sorted(float(value) for value in values)
    if not samples:
        return {
            "count": 0,
            "avg_ms": 0.0,
            "p50_ms": 0.0,
            "p95_ms": 0.0,
            "max_ms": 0.0,
        }

    def percentile(q: float) -> float:
        pos = (len(samples) - 1) * q
        low = int(pos)
        high = min(len(samples) - 1, low + 1)
        return samples[low] + (samples[high] - samples[low]) * (pos - low)

    return {
        "count": len(samples),
        "avg_ms": round(sum(samples) / len(samples), 2),
        "p50_ms": round(percentile(0.5), 2),
        "p95_ms": round(percentile(0.95), 2),
        "max_ms": round(samples[-1], 2),
    }


class TimingStats:
    """Bounded per-stage latency distributions for one transport."""

    STAGES = (
        "queue_ms",
        "spawn_ms",
        "session_new_ms",
        "model_switch_ms",
        "first_event_ms",
        "total_ms",
    )

    def __init__(self) -> None:
        self._samples: dict[str, deque[float]] = {
            stage: deque(maxlen=_SAMPLE_LIMIT) for stage in self.STAGES
        }

    def record(self, timings: Mapping[str, Any]) -> None:
        """Keep the numeric stages one finished turn reported."""
        for stage in self.STAGES:
            value = timings.get(stage)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                self._samples[stage].append(float(value))

    def snapshot(self) -> dict[str, Any]:
        """Per-stage distributions, keyed by the stage name."""
        return {
            stage: _distribution(self._samples[stage])
            for stage in self.STAGES
            if self._samples[stage]
        }


class TurnError(UpstreamConnectionError):
    """The lane refused or failed a turn."""

    def __init__(self, message: str, *, status_code: int = 502) -> None:
        super().__init__(message)
        self.status_code = status_code


def _looks_like_sign_in(message: str) -> bool:
    lowered = message.lower()
    return any(hint in lowered for hint in _SIGN_IN_HINTS)


def _blocks_of(body: dict[str, Any]) -> list[dict[str, Any]]:
    """The prompt blocks a turn sends: the system instruction first."""
    blocks: list[dict[str, Any]] = []
    system = body.get("system")
    if isinstance(system, str) and system.strip():
        blocks.append({"type": "text", "text": f"[System]\n{system}"})
    blocks.extend(
        block for block in body.get("prompt") or [] if isinstance(block, dict)
    )
    return blocks


def _tool_defs(body: dict[str, Any]) -> list[dict[str, Any]]:
    tools = body.get("tools")
    if not isinstance(tools, list):
        return []
    return [
        tool
        for tool in tools
        if isinstance(tool, dict) and isinstance(tool.get("name"), str) and tool["name"]
    ]


def _tools_digest(body: dict[str, Any]) -> str:
    tools = _tool_defs(body)
    if not tools:
        return ""
    canonical = json.dumps(
        tools, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _blocks_digest(blocks: list[dict[str, Any]]) -> str:
    canonical = json.dumps(
        blocks, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _conversation_key(body: dict[str, Any]) -> str:
    """A stable id for the conversation a turn belongs to.

    Two requests whose history starts with the same system text and first
    block are one conversation, so admission serializes them per provider.
    """
    blocks = _blocks_of(body)
    seed = json.dumps(
        {
            "system": body.get("system") if isinstance(body.get("system"), str) else "",
            "first": blocks[0] if blocks else None,
        },
        sort_keys=True,
        ensure_ascii=False,
        default=str,
    )
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()


def _is_prefix(prefix: list[dict[str, Any]], full: list[dict[str, Any]]) -> bool:
    if len(prefix) > len(full):
        return False
    return all(
        json.dumps(a, ensure_ascii=False, sort_keys=True)
        == json.dumps(b, ensure_ascii=False, sort_keys=True)
        for a, b in zip(prefix, full)
    )


def _neutralise_blocks(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for block in blocks:
        if block.get("type") == "text" and isinstance(block.get("text"), str):
            text = neutralise_slash_commands(block["text"])
            out.append({**block, "text": text} if text != block["text"] else block)
        else:
            out.append(block)
    return out


def _chunk_of(update: dict[str, Any]) -> dict[str, Any] | None:
    body = update.get("update") if isinstance(update.get("update"), dict) else update
    if not isinstance(body, dict):
        return None
    kind = body.get("sessionUpdate") or body.get("session_update") or ""
    if kind == "agent_message_chunk":
        content = body.get("content") or {}
        if isinstance(content, dict) and content.get("type") == "text":
            return {"type": CHUNK_TEXT, "text": str(content.get("text") or "")}
        return None
    if kind == "agent_thought_chunk":
        content = body.get("content") or {}
        if isinstance(content, dict) and content.get("type") == "text":
            return {"type": CHUNK_THOUGHT, "text": str(content.get("text") or "")}
        return None
    if kind == "usage_update":
        used = body.get("used")
        meta = body.get("_meta") or body.get("meta")
        if not isinstance(used, int) and meta is None:
            return None
        chunk: dict[str, Any] = {
            "type": CHUNK_USAGE,
            "used": used if isinstance(used, int) else None,
            "size": body.get("size"),
        }
        cost = body.get("cost")
        if isinstance(cost, dict):
            chunk["cost"] = cost
        if meta is not None:
            chunk["meta"] = meta
        return chunk
    return None


def _model_option(result: Mapping[str, Any]) -> dict[str, Any] | None:
    options = result.get("configOptions") or result.get("config_options") or []
    if not isinstance(options, list):
        return None
    for option in options:
        if not isinstance(option, dict):
            continue
        if "model" in (option.get("id"), option.get("category")):
            return option
    return None


def _reported_model(result: Mapping[str, Any]) -> str:
    option = _model_option(result)
    if option is not None:
        current = option.get("currentValue") or option.get("current_value")
        if isinstance(current, str) and current.strip():
            return current.strip()
    models = result.get("models")
    if isinstance(models, dict):
        current = models.get("currentModelId") or models.get("current_model_id")
        if isinstance(current, str) and current.strip():
            return current.strip()
    return ""


def _offered_models(result: Mapping[str, Any]) -> list[str]:
    offered: list[str] = []
    option = _model_option(result)
    if option is not None:
        for value in option.get("options") or []:
            if isinstance(value, dict):
                raw = value.get("value")
                if isinstance(raw, str) and raw and raw not in offered:
                    offered.append(raw)
    models = result.get("models")
    if isinstance(models, dict):
        for entry in (
            models.get("availableModels") or models.get("available_models") or []
        ):
            if isinstance(entry, dict):
                raw = entry.get("modelId") or entry.get("model_id") or entry.get("id")
                if isinstance(raw, str) and raw and raw not in offered:
                    offered.append(raw)
    return offered


@dataclass
class _Session:
    provider: str
    session_id: str
    connection: AcpConnection
    cwd: str
    surface: dict[str, Any]
    model: str
    bridge: ToolBridge | None = None
    mcp_url: str = ""
    blocks: list[dict[str, Any]] = field(default_factory=list)
    tools_digest: str = ""
    state: str = "idle"  # idle | active | suspended | closed
    chunks: asyncio.Queue[dict[str, Any]] = field(default_factory=asyncio.Queue)
    prompt_task: asyncio.Task[None] | None = None
    emitted_calls: set[str] = field(default_factory=set)
    created: float = field(default_factory=time.monotonic)
    last_used: float = field(default_factory=time.monotonic)
    native_violation: str = ""
    slash_commands: set[str] = field(default_factory=set)

    def on_update(self, update: dict[str, Any]) -> None:
        kind = update.get("sessionUpdate") or update.get("session_update") or ""
        if kind == "available_commands_update":
            for command in update.get("availableCommands") or []:
                if isinstance(command, dict) and isinstance(command.get("name"), str):
                    self.slash_commands.add(command["name"])
            return
        if kind in ("tool_call", "tool_call_update"):
            if kind == "tool_call":
                bridged = self.bridge is not None and self.bridge.may_allow(update)
                if not bridged:
                    name = update.get("name") or update.get("title") or "unknown"
                    self.native_violation = str(name)
                    self.chunks.put_nowait(
                        {
                            "type": _ERROR,
                            "message": (
                                "agy tried to use its built-in tool "
                                f"{self.native_violation!r}; the turn was stopped"
                            ),
                            "status": 502,
                        }
                    )
                    self.connection_abort()
            return
        if kind == "config_option_update":
            model = _reported_model({"configOptions": update.get("configOptions")})
            if model:
                self.model = model
            return
        chunk = _chunk_of(update)
        if chunk is not None:
            self.chunks.put_nowait(chunk)

    def connection_abort(self) -> None:
        """Cancel the running prompt after a built-in tool frame."""
        with contextlib.suppress(Exception):
            task = asyncio.create_task(self.connection.cancel_session(self.session_id))
            task.add_done_callback(lambda _t: None)

    def on_mcp_call(self, call: PendingCall) -> None:
        self.chunks.put_nowait({"type": _MCP_CALL, "call": call})

    async def start_prompt(self, blocks: list[dict[str, Any]]) -> None:
        wire = _neutralise_blocks(blocks)
        self.prompt_task = asyncio.create_task(self._run_prompt(wire))

    async def _run_prompt(self, wire: list[dict[str, Any]]) -> None:
        try:
            result = await self.connection.request(
                "session/prompt",
                {"sessionId": self.session_id, "prompt": wire},
                timeout=None,
            )
            stop = str(
                result.get("stopReason") or result.get("stop_reason") or "end_turn"
            )
            self.chunks.put_nowait({"type": _END, "stop_reason": stop})
        except asyncio.CancelledError:
            raise
        except AcpRpcError as exc:
            self.chunks.put_nowait(
                {"type": _ERROR, "message": exc.rpc_message, "status": 502}
            )
        except Exception as exc:  # noqa: BLE001 - the turn reports its failure
            self.chunks.put_nowait({"type": _ERROR, "message": str(exc), "status": 502})

    async def cancel_prompt(self) -> None:
        task = self.prompt_task
        if task is not None and not task.done():
            with contextlib.suppress(Exception):
                await self.connection.cancel_session(self.session_id)
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await asyncio.wait_for(task, timeout=_CLEANUP_TIMEOUT)
        self.prompt_task = None


@dataclass
class _Turn:
    lane: "_Lane"
    session: _Session
    blocks: list[dict[str, Any]]
    tools_digest: str
    deadline: float
    continuation: bool = False
    suspended: bool = False
    done: bool = False
    error: str = ""
    started: float = field(default_factory=time.monotonic)
    timings: dict[str, float] = field(default_factory=dict)
    first_event: bool = False
    recorded: bool = False
    permit: Any | None = None
    permit_released: bool = False

    def release_permit(self) -> None:
        """Return the admission slot this turn holds, once."""
        if self.permit is not None and not self.permit_released:
            self.permit_released = True
            self.permit.release()

    def timing_snapshot(self) -> dict[str, float]:
        """The turn's stage timings in milliseconds, total included."""
        snapshot = dict(self.timings)
        snapshot["total_ms"] = round((time.monotonic() - self.started) * 1000.0, 2)
        return snapshot

    def record_first_event(self) -> None:
        """Stamp the first event of the turn once."""
        if self.first_event:
            return
        self.first_event = True
        self.timings["first_event_ms"] = round(
            (time.monotonic() - self.started) * 1000.0, 2
        )

    def record_stats(self) -> None:
        """Publish the turn's stage timings to the transport once."""
        self.release_permit()
        if self.recorded:
            return
        self.recorded = True
        self.lane.transport.record_timings(self.timing_snapshot())

    async def iterate(self) -> AsyncIterator[dict[str, Any]]:
        session = self.session
        try:
            yield {
                "type": CHUNK_SESSION_START,
                "session_id": session.session_id,
                "model": session.model,
            }
            # Any pending call that was never emitted (for example a parallel
            # tool call) is handed to the client now.
            if session.bridge is not None:
                for call in session.bridge.pending():
                    if call.call_id not in session.emitted_calls:
                        session.emitted_calls.add(call.call_id)
                        yield {
                            "type": CHUNK_TOOL_CALL,
                            "tool_call_id": call.call_id,
                            "name": call.tool_name,
                            "rawInput": call.arguments,
                        }
                        yield {"type": CHUNK_STOP, "stop_reason": "tool_calls"}
                        self.suspended = True
                        session.state = "suspended"
                        session.blocks = self.blocks
                        session.last_used = time.monotonic()
                        return
            while True:
                remaining = self.deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    raise TurnError(
                        "the ACP turn ran past its deadline", status_code=502
                    )
                try:
                    item = await asyncio.wait_for(
                        session.chunks.get(), timeout=remaining
                    )
                except (TimeoutError, asyncio.TimeoutError):
                    raise TurnError(
                        "the ACP agent did not answer within the turn deadline",
                        status_code=502,
                    ) from None
                self.record_first_event()
                kind = item.get("type")
                if kind == _MCP_CALL:
                    call = item["call"]
                    if call.call_id in session.emitted_calls:
                        continue
                    session.emitted_calls.add(call.call_id)
                    yield {
                        "type": CHUNK_TOOL_CALL,
                        "tool_call_id": call.call_id,
                        "name": call.tool_name,
                        "rawInput": call.arguments,
                    }
                    yield {"type": CHUNK_STOP, "stop_reason": "tool_calls"}
                    self.suspended = True
                    session.state = "suspended"
                    session.blocks = self.blocks
                    session.last_used = time.monotonic()
                    return
                if kind == _END:
                    session.prompt_task = None
                    if not session.native_violation:
                        session.state = "idle"
                    yield {
                        "type": CHUNK_STOP,
                        "stop_reason": str(item.get("stop_reason") or "end_turn"),
                    }
                    return
                if kind == _ERROR:
                    message = str(item.get("message") or "the ACP turn failed")
                    self.error = message
                    session.state = "closed"
                    await self.lane.close_session(session)
                    yield {"type": CHUNK_ERROR, "message": message}
                    return
                if kind:
                    yield item
        except TurnError as exc:
            self.error = str(exc)
            session.state = "closed"
            await self.lane.close_session(session)
            yield {"type": CHUNK_ERROR, "message": str(exc)}
        finally:
            self.done = True
            if not self.suspended and session.state == "active":
                session.state = "idle"
            session.last_used = time.monotonic()
            self.record_stats()

    async def close(self) -> None:
        """Release the turn when the consumer stops early."""
        if self.done:
            self.record_stats()
            return
        self.done = True
        session = self.session
        if not self.suspended:
            await session.cancel_prompt()
            session.state = "closed"
            await self.lane.close_session(session)
        self.record_stats()


class _TurnStream(UpstreamStream):
    """One in-flight turn adapted to the gateway's stream contract."""

    def __init__(self, turn: _Turn) -> None:
        self.status_code = 200
        self._turn: _Turn | None = turn
        self._error = ""
        self._timing: dict[str, float] = {}

    @classmethod
    def refused(cls, status_code: int, message: str) -> "_TurnStream":
        stream = cls.__new__(cls)
        stream.status_code = status_code
        stream._turn = None
        stream._error = message
        stream._timing = {}
        return stream

    def __aiter__(self) -> AsyncIterator[dict[str, Any]]:
        return self._iter()

    async def _iter(self) -> AsyncIterator[dict[str, Any]]:
        turn = self._turn
        if turn is None:
            return
        try:
            async for chunk in turn.iterate():
                if chunk.get("type") == CHUNK_ERROR:
                    self._error = str(chunk.get("message") or "")
                    if _looks_like_sign_in(self._error):
                        self.status_code = 503
                yield chunk
        finally:
            await turn.close()

    def lane_profile(self) -> dict[str, Any]:
        """What this lane alone knows, for the request-log profile."""
        turn = self._turn
        timing = turn.timing_snapshot() if turn is not None else dict(self._timing)
        return {"antigravity_acp_timing": timing} if timing else {}

    async def read_error(self) -> str:
        return self._error

    async def close(self) -> None:
        turn = self._turn
        if turn is not None:
            self._timing = turn.timing_snapshot()
        self._turn = None
        if turn is not None:
            await turn.close()


class _Lane:
    """One provider's agent process and session table."""

    def __init__(self, transport: "AgyAcpTransport", provider_info: Any) -> None:
        self.transport = transport
        self.provider = str(getattr(provider_info, "config_name", "") or "antigravity")
        self.options = parse_options(provider_info)
        self.signature = (
            self.options["argv"],
            self.options["args"],
            self.options["home"],
            self.options["harden"],
            self.options["cwd"],
            tuple(sorted(self.options["env"].items())),
            self.options["elastic"],
            self.options["processes"],
            self.options["max_pending"],
            self.options["global_max_pending"],
            self.options["global_processes"],
            self.options["queue_timeout"],
        )
        self.connection: AcpConnection | None = None
        self.sessions: dict[str, _Session] = {}
        self.prepare_lock = asyncio.Lock()
        self.provider_info = provider_info

    # -- process ------------------------------------------------------------

    def _env(self, provider_info: Any) -> dict[str, str]:
        unset = set(getattr(provider_info, "acp_env_unset", ()) or ())
        env = {k: v for k, v in os.environ.items() if k not in unset}
        env.update(self.options["env"])
        if self.options["harden"]:
            env = isolation_env(self.options["home"], env)
            # One host request should not turn into a silent retry storm
            # while it holds a session worker and an admission slot.  An
            # explicit provider env value still wins.
            env.setdefault("AGY_CLI_MODEL_API_MAX_RETRIES", "0")
        else:
            env.setdefault("AGY_CLI_DISABLE_AUTO_UPDATE", "true")
        return env

    async def ensure_agent(self, provider_info: Any, deadline: float) -> AcpConnection:
        conn = self.connection
        if conn is not None and conn.alive:
            return conn
        if conn is not None:
            with contextlib.suppress(Exception):
                await conn.close()
            self.connection = None
            await self._drop_all_sessions()
        ensure_profile(self.options["home"], self.options["cwd"])
        argv = harden_argv(
            self.options["argv"],
            self.options["args"],
            self.options["home"],
            harden=self.options["harden"],
        )
        from .. import __version__

        new = AcpConnection(
            argv,
            cwd=self.options["cwd"],
            env=self._env(provider_info),
            on_update=self._on_update,
            on_request=self._on_request,
            client_info={
                "name": "llm-rosetta-antigravity",
                "title": "llm-rosetta Antigravity",
                "version": str(__version__),
            },
        )
        await self._bounded(new.start(), deadline)
        try:
            init = await new.initialize(timeout=self._remaining(deadline))
        except Exception:
            await new.close()
            raise
        info = init.get("agentInfo") or init.get("agent_info") or {}
        problem = version_problem(info.get("version"))
        if problem:
            await new.close()
            raise TurnError(problem, status_code=503)
        self.connection = new
        return new

    def _remaining(self, deadline: float) -> float:
        return max(0.05, deadline - asyncio.get_running_loop().time())

    async def _bounded(self, coro: Any, deadline: float) -> Any:
        try:
            return await asyncio.wait_for(coro, timeout=self._remaining(deadline))
        except (TimeoutError, asyncio.TimeoutError):
            raise TurnError(
                "the ACP agent did not answer in time", status_code=503
            ) from None

    async def close_session(self, session: _Session) -> None:
        if session.state == "closed":
            return
        session.state = "closed"
        self.sessions.pop(session.session_id, None)
        if session.bridge is not None:
            session.bridge.close()
        if session.mcp_url:
            self.transport.mcp.unregister(session.mcp_url)
            session.mcp_url = ""
        await session.cancel_prompt()
        conn = self.connection
        if conn is not None and conn.alive:
            await conn.close_session(session.session_id)

    async def _drop_all_sessions(self) -> None:
        for session in list(self.sessions.values()):
            await self.close_session(session)
        self.sessions.clear()

    async def close(self) -> None:
        await self._drop_all_sessions()
        conn, self.connection = self.connection, None
        if conn is not None:
            await conn.close()

    # -- ACP callbacks ------------------------------------------------------

    def _session_of(self, params: dict[str, Any]) -> _Session | None:
        sid = str(params.get("sessionId") or params.get("session_id") or "")
        return self.sessions.get(sid)

    def _on_update(self, session_id: str, update: dict[str, Any]) -> None:
        session = self.sessions.get(session_id)
        if session is not None:
            session.on_update(update)

    async def _on_request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method != "session/request_permission":
            raise AcpRpcError(-32601, f"method {method!r} is not supported")
        session = self._session_of(params)
        tool_call = params.get("toolCall") or params.get("tool_call") or {}
        if not isinstance(tool_call, dict):
            tool_call = {}
        bridge = session.bridge if session is not None else None
        if bridge is not None and bridge.may_allow(tool_call):
            options = params.get("options") or []
            chosen = None
            if isinstance(options, list):
                for option in options:
                    if isinstance(option, dict) and option.get("kind") == "allow_once":
                        chosen = option
                        break
                if chosen is None:
                    for option in options:
                        if (
                            isinstance(option, dict)
                            and option.get("kind") == "allow_always"
                        ):
                            chosen = option
                            break
            if chosen is not None and chosen.get("optionId"):
                return {
                    "outcome": {
                        "outcome": "selected",
                        "optionId": chosen["optionId"],
                    }
                }
        return {"outcome": {"outcome": "cancelled"}}

    # -- session selection --------------------------------------------------

    async def prepare_turn(
        self,
        provider_info: Any,
        body: dict[str, Any],
        deadline: float,
        *,
        started: float | None = None,
        permit: Any | None = None,
    ) -> _Turn:
        prompt = body.get("prompt")
        if not isinstance(prompt, list) or not prompt:
            raise TurnError("the acp turn carries no prompt", status_code=400)
        blocks = _blocks_of(body)
        tools_digest = _tools_digest(body)
        tool_results = [
            result
            for result in body.get("tool_results") or []
            if isinstance(result, dict) and isinstance(result.get("tool_call_id"), str)
        ]
        turn_started = started if started is not None else time.monotonic()
        timings: dict[str, float] = {}
        if permit is not None and getattr(permit, "queue_wait_ms", 0.0) > 0:
            timings["queue_ms"] = round(float(permit.queue_wait_ms), 2)
        async with self.prepare_lock:
            await self._expire_sessions()
            # 1. A request carrying a pending tool result continues that turn.
            if tool_results:
                suspended = [
                    s
                    for s in self.sessions.values()
                    if s.state == "suspended"
                    and s.bridge is not None
                    and any(
                        result["tool_call_id"] in s.bridge.pending_ids()
                        for result in tool_results
                    )
                ]
                if suspended:
                    session = max(suspended, key=lambda s: s.last_used)
                    if session.tools_digest != tools_digest:
                        await self.close_session(session)
                    else:
                        for result in tool_results:
                            session.bridge.resolve(
                                result["tool_call_id"],
                                result.get("result", ""),
                                is_error=bool(result.get("is_error")),
                            )
                        session.state = "active"
                        session.blocks = blocks
                        session.last_used = time.monotonic()
                        return _Turn(
                            lane=self,
                            session=session,
                            blocks=blocks,
                            tools_digest=tools_digest,
                            deadline=deadline,
                            continuation=True,
                            started=turn_started,
                            timings=timings,
                            permit=permit,
                        )
            # 2. Extend the session that already saw this history.
            candidates = [
                s
                for s in self.sessions.values()
                if s.state == "idle"
                and s.tools_digest == tools_digest
                and _is_prefix(s.blocks, blocks)
            ]
            if candidates:
                session = max(candidates, key=lambda s: len(s.blocks))
                tail = blocks[len(session.blocks) :]
                if not tail:
                    tail = blocks[-1:]
                try:
                    switch_started = time.monotonic()
                    await self._select_model(
                        session, str(body.get("model") or ""), deadline
                    )
                    timings["model_switch_ms"] = round(
                        (time.monotonic() - switch_started) * 1000.0, 2
                    )
                    session.state = "active"
                    session.blocks = blocks
                    session.last_used = time.monotonic()
                    await session.start_prompt(tail)
                    return _Turn(
                        lane=self,
                        session=session,
                        blocks=blocks,
                        tools_digest=tools_digest,
                        deadline=deadline,
                        started=turn_started,
                        timings=timings,
                        permit=permit,
                    )
                except TurnError:
                    await self.close_session(session)
                    raise
                except AcpError:
                    await self.close_session(session)
            # 3. Otherwise open a fresh session and replay the whole history.
            for stale in list(self.sessions.values()):
                if stale.state == "idle" and _is_prefix(stale.blocks, blocks):
                    await self.close_session(stale)
            spawn_started = time.monotonic()
            conn = await self.ensure_agent(provider_info, deadline)
            timings["spawn_ms"] = round((time.monotonic() - spawn_started) * 1000.0, 2)
            tools = _tool_defs(body)
            bridge: ToolBridge | None = None
            mcp_url = ""
            mcp_servers: list[dict[str, Any]] = []
            if tools:
                bridge = ToolBridge(tools)
                mcp_url = await self.transport.mcp.register(bridge)
                mcp_servers = [
                    {
                        "name": MCP_SERVER_NAME,
                        "type": "http",
                        "url": mcp_url,
                        "headers": [],
                    }
                ]
            try:
                new_started = time.monotonic()
                result = await self._bounded(
                    conn.request(
                        "session/new",
                        {
                            "cwd": self.options["cwd"],
                            "mcpServers": mcp_servers,
                            "_meta": session_meta(bool(tools)),
                        },
                        timeout=None,
                    ),
                    deadline,
                )
                timings["session_new_ms"] = round(
                    (time.monotonic() - new_started) * 1000.0, 2
                )
            except Exception:
                if bridge is not None:
                    bridge.close()
                if mcp_url:
                    self.transport.mcp.unregister(mcp_url)
                raise
            session_id = str(result.get("sessionId") or result.get("session_id") or "")
            if not session_id:
                if bridge is not None:
                    bridge.close()
                if mcp_url:
                    self.transport.mcp.unregister(mcp_url)
                raise TurnError(
                    "the ACP agent returned no session id for session/new",
                    status_code=502,
                )
            session = _Session(
                provider=self.provider,
                session_id=session_id,
                connection=conn,
                cwd=self.options["cwd"],
                surface=result,
                model=_reported_model(result),
                bridge=bridge,
                mcp_url=mcp_url,
                blocks=blocks,
                tools_digest=tools_digest,
                state="active",
            )
            if bridge is not None:
                bridge.set_notifier(session.on_mcp_call)
            self.sessions[session_id] = session
            try:
                switch_started = time.monotonic()
                await self._select_model(
                    session, str(body.get("model") or ""), deadline
                )
                timings["model_switch_ms"] = round(
                    (time.monotonic() - switch_started) * 1000.0, 2
                )
                await session.start_prompt(blocks)
            except Exception:
                await self.close_session(session)
                raise
            return _Turn(
                lane=self,
                session=session,
                blocks=blocks,
                tools_digest=tools_digest,
                deadline=deadline,
                started=turn_started,
                timings=timings,
                permit=permit,
            )

    async def _expire_sessions(self) -> None:
        ttl = getattr(self.provider_info, "acp_session_ttl", None)
        if ttl is None:
            ttl = 1800.0
        limit = getattr(self.provider_info, "acp_max_sessions", None)
        if limit is None:
            limit = 32
        now = time.monotonic()
        for session in list(self.sessions.values()):
            if session.state == "idle" and now - session.last_used > float(ttl):
                await self.close_session(session)
        while len(self.sessions) > int(limit):
            idle = [s for s in self.sessions.values() if s.state == "idle"]
            if not idle:
                break
            await self.close_session(min(idle, key=lambda s: s.last_used))

    async def _select_model(
        self, session: _Session, model: str, deadline: float
    ) -> None:
        if not model:
            return
        result = session.surface
        offered = _offered_models(result)
        reported = _reported_model(result)
        current = session.model or reported
        if model == current:
            return
        if offered and model not in offered:
            # Fail closed on attribution: keep the model the session reports.
            if reported:
                session.model = reported
            return
        option = _model_option(result)
        try:
            if option is not None and model in [
                o.get("value")
                for o in option.get("options") or []
                if isinstance(o, dict)
            ]:
                settled = await self._bounded(
                    session.connection.request(
                        "session/set_config_option",
                        {
                            "sessionId": session.session_id,
                            "configId": option.get("id") or "model",
                            "value": model,
                        },
                        timeout=None,
                    ),
                    deadline,
                )
            else:
                settled = await self._bounded(
                    session.connection.request(
                        "session/set_model",
                        {"sessionId": session.session_id, "modelId": model},
                        timeout=None,
                    ),
                    deadline,
                )
        except AcpRpcError as exc:
            if exc.code == -32601 or "-32601" in str(exc.code):
                if reported:
                    session.model = reported
                return
            raise
        effective = ""
        if isinstance(settled, dict):
            if (
                isinstance(settled.get("configOptions"), list)
                and settled["configOptions"]
            ):
                session.surface = {**session.surface, **settled}
            effective = _reported_model(settled)
        session.model = effective or model
        session.surface = {
            **session.surface,
            "models": {"currentModelId": session.model},
        }


class AgyAcpTransport:
    """Drive the official Antigravity CLI (agy 1.6.x) over ACP."""

    def __init__(
        self,
        *,
        timeout: float = 300.0,
        global_processes: int = 0,
        global_max_pending: int = 0,
        queue_timeout: float | None = None,
    ) -> None:
        self._timeout = float(timeout or 300.0)
        self.mcp = McpServer()
        self._lanes: dict[str, _Lane] = {}
        self._resources = ResourceController()
        self._admission = _Admission(self._resources)
        self._resource_task: asyncio.Task[None] | None = None
        self._resource_errors = 0
        self._hard_global_processes = max(0, int(global_processes or 0))
        self._hard_global_pending = max(0, int(global_max_pending or 0))
        self._default_queue_timeout = (
            float(queue_timeout) if queue_timeout is not None else None
        )
        self._resources.configure(hard_cap=self._hard_global_processes)
        self._timings = TimingStats()

    def record_timings(self, timings: Mapping[str, Any]) -> None:
        """Keep one finished turn's stage timings for capacity snapshots."""
        self._timings.record(timings)

    def _ensure_resource_monitor(self) -> None:
        """Start the one sampler that can wake waiters without new arrivals."""
        if self._resource_task is None:
            self._resource_task = asyncio.create_task(self._monitor_resources())

    async def _monitor_resources(self) -> None:
        while True:
            await asyncio.sleep(self._resources.sample_seconds)
            try:
                limit = await asyncio.to_thread(self._admission.sample_resources)
                self._admission.apply_resource_limit(limit)
                self._resource_errors = 0
            except (OSError, ValueError):
                self._resource_errors += 1

    def capacity_snapshot(self) -> dict[str, Any]:
        """In-memory capacity for the host's metrics and capacity API.

        Counters, limits, active/pending counts, oldest pending age, the
        resource reading and the stage latency distributions.  No request
        body or credential is read.
        """
        snapshot = self._admission.snapshot()
        snapshot["resource_errors"] = self._resource_errors
        snapshot["stages"] = self._timings.snapshot()
        return snapshot

    async def _acquire_permit(
        self, provider_info: Any, lane: "_Lane", body: dict[str, Any]
    ) -> Any:
        """Wait for a turn slot within the host's deadline and disconnect."""
        return await self._acquire_permit_for(
            lane, session=_conversation_key(body), deadline=None
        )

    async def _acquire_permit_for(
        self,
        lane: "_Lane",
        *,
        session: str,
        deadline: float | None,
    ) -> Any:
        """Wait for a slot for one derived session within the request budget."""
        options = lane.options
        if options["elastic"]:
            self._ensure_resource_monitor()
        context = (
            current_lane_request_context()
            if callable(current_lane_request_context)
            else None
        )
        if deadline is None and context is not None:
            deadline = context.deadline
        is_disconnected = context.is_disconnected if context is not None else None
        global_limit = options["global_processes"]
        if self._hard_global_processes > 0:
            global_limit = (
                self._hard_global_processes
                if global_limit <= 0
                else min(global_limit, self._hard_global_processes)
            )
        global_pending = options["global_max_pending"]
        if self._hard_global_pending > 0:
            global_pending = (
                self._hard_global_pending
                if global_pending <= 0
                else min(global_pending, self._hard_global_pending)
            )
        queue_timeout = (
            self._default_queue_timeout
            if self._default_queue_timeout is not None
            else options["queue_timeout"]
        )
        return await self._admission.acquire(
            lane.provider,
            limit=options["processes"],
            global_limit=global_limit,
            max_pending=options["max_pending"],
            global_max_pending=global_pending,
            timeout=queue_timeout,
            deadline=deadline,
            is_disconnected=is_disconnected,
            session=session,
            elastic=options["elastic"],
        )

    def _lane(self, provider_info: Any) -> _Lane:
        name = str(getattr(provider_info, "config_name", "") or "antigravity")
        lane = self._lanes.get(name)
        try:
            options = parse_options(provider_info)
            signature = (
                options["argv"],
                options["args"],
                options["home"],
                options["harden"],
                options["cwd"],
                tuple(sorted(options["env"].items())),
                options["elastic"],
                options["processes"],
                options["max_pending"],
                options["global_max_pending"],
                options["global_processes"],
                options["queue_timeout"],
            )
        except OptionsError:
            raise
        if lane is None or lane.signature != signature:
            if lane is not None:
                asyncio.create_task(lane.close())
            lane = _Lane(self, provider_info)
            self._lanes[name] = lane
        else:
            lane.provider_info = provider_info
        return lane

    def _turn_timeout(self, provider_info: Any) -> float:
        value = getattr(provider_info, "timeout", None)
        return float(value) if value else self._timeout

    async def send(
        self,
        provider_info: Any,
        url: str,
        body: dict[str, Any],
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> UpstreamResponse:
        try:
            lane = self._lane(provider_info)
        except OptionsError as exc:
            return UpstreamResponse(400, None, str(exc).encode("utf-8"))
        started = time.monotonic()
        deadline = asyncio.get_running_loop().time() + self._turn_timeout(provider_info)
        permit = await self._acquire_permit(provider_info, lane, body)
        try:
            turn = await lane.prepare_turn(
                provider_info, body, deadline, started=started, permit=permit
            )
        except TurnError as exc:
            permit.release()
            return UpstreamResponse(
                status_code=exc.status_code,
                body=None,
                raw_content=str(exc).encode("utf-8"),
            )
        except AcpError as exc:
            permit.release()
            return UpstreamResponse(502, None, str(exc).encode("utf-8"))
        except BaseException:
            permit.release()
            raise
        updates: list[dict[str, Any]] = []
        error = ""
        try:
            async for chunk in turn.iterate():
                updates.append(chunk)
                if chunk.get("type") == CHUNK_ERROR:
                    error = str(chunk.get("message") or "")
        finally:
            await turn.close()
        if error:
            return UpstreamResponse(
                status_code=503 if _looks_like_sign_in(error) else 502,
                body=None,
                raw_content=error.encode("utf-8"),
            )
        stop_reason = "end_turn"
        for chunk in reversed(updates):
            if chunk.get("type") == CHUNK_STOP:
                stop_reason = str(chunk.get("stop_reason") or "end_turn")
                break
        start = next((c for c in updates if c.get("type") == CHUNK_SESSION_START), {})
        payload = {
            "updates": updates,
            "stop_reason": stop_reason,
            "session_id": str(start.get("session_id") or ""),
            "model": str(start.get("model") or ""),
            "created": int(time.time()),
        }
        return UpstreamResponse(
            status_code=200,
            body=payload,
            raw_content=b"",
            meta={"antigravity_acp_timing": turn.timing_snapshot()},
        )

    async def send_streaming(
        self,
        provider_info: Any,
        url: str,
        body: dict[str, Any],
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> UpstreamStream:
        try:
            lane = self._lane(provider_info)
        except OptionsError as exc:
            return _TurnStream.refused(400, str(exc))
        started = time.monotonic()
        deadline = asyncio.get_running_loop().time() + self._turn_timeout(provider_info)
        permit = await self._acquire_permit(provider_info, lane, body)
        try:
            turn = await lane.prepare_turn(
                provider_info, body, deadline, started=started, permit=permit
            )
        except TurnError as exc:
            permit.release()
            return _TurnStream.refused(exc.status_code, str(exc))
        except AcpError as exc:
            permit.release()
            return _TurnStream.refused(502, str(exc))
        except BaseException:
            permit.release()
            raise
        return _TurnStream(turn)

    async def list_models(
        self, provider_info: Any, path: str, *, timeout: float = 10.0
    ) -> UpstreamResponse:
        deadline = asyncio.get_running_loop().time() + max(1.0, float(timeout))
        session_id = ""
        conn: AcpConnection | None = None
        lane: _Lane | None = None
        permit: Any | None = None
        try:
            lane = self._lane(provider_info)
            permit = await self._acquire_permit_for(
                lane, session=f"models:{lane.provider}", deadline=deadline
            )
            conn = await lane.ensure_agent(provider_info, deadline)
            result = await lane._bounded(
                conn.request(
                    "session/new",
                    {
                        "cwd": lane.options["cwd"],
                        "mcpServers": [],
                        "_meta": session_meta(False),
                    },
                    timeout=None,
                ),
                deadline,
            )
            session_id = str(result.get("sessionId") or result.get("session_id") or "")
            models = _offered_models(result)
            if not models:
                raise TurnError(
                    "the ACP agent advertised no models in session/new",
                    status_code=502,
                )
            body = {"data": [{"id": model} for model in models]}
            return UpstreamResponse(200, body, b"")
        except (TurnError, AcpError, OptionsError) as exc:
            message = str(exc)
            detail = (
                message
                if message.startswith("ACP agent")
                else f"ACP agent for provider {getattr(lane, 'provider', 'antigravity')!r}: {message}"
            )
            return UpstreamResponse(
                503 if _looks_like_sign_in(message) else 502,
                None,
                detail.encode("utf-8"),
                meta={
                    "admin_error": {
                        "error": detail,
                        "needs_sign_in": _looks_like_sign_in(message),
                        "code": "discovery_failed",
                    }
                },
            )
        finally:
            if permit is not None:
                permit.release()
            if conn is not None and session_id and conn.alive:
                await conn.close_session(session_id)

    async def probe_provider(self, provider_info: Any) -> dict[str, Any]:
        started = time.monotonic()
        limit = min(self._turn_timeout(provider_info), 90.0)
        deadline = asyncio.get_running_loop().time() + limit
        result: dict[str, Any] = {
            "transport": "antigravity_acp",
            "reachable": False,
            "ok": False,
        }
        exchange = getattr(provider_info, "auth_exchange", None)
        context = getattr(provider_info, "auth_context", None)
        check = getattr(exchange, "needs_interactive_setup", None)
        if callable(check) and context is not None:
            try:
                waiting = bool(await asyncio.to_thread(check, context))
            except Exception:  # noqa: BLE001
                waiting = False
            if waiting:
                authoritative = getattr(exchange, "setup_state_is_authoritative", None)
                if callable(authoritative):
                    try:
                        waiting = bool(await asyncio.to_thread(authoritative, context))
                    except Exception:  # noqa: BLE001
                        waiting = False
            if waiting:
                result["needs_sign_in"] = True
                result["error"] = (
                    f"provider {getattr(provider_info, 'config_name', 'antigravity')!r} "
                    "is not signed in; use the credential panel's Sign in button"
                )
                result["elapsed_ms"] = int((time.monotonic() - started) * 1000)
                return result
        session_id = ""
        conn: AcpConnection | None = None
        lane: _Lane | None = None
        permit: Any | None = None
        try:
            lane = self._lane(provider_info)
            permit = await self._acquire_permit_for(
                lane, session=f"probe:{lane.provider}", deadline=deadline
            )
            conn = await lane.ensure_agent(provider_info, deadline)
            info = conn.agent_info
            result["agent"] = {
                "name": str(info.get("name") or ""),
                "version": str(info.get("version") or ""),
            }
            result["reachable"] = True
            created = await lane._bounded(
                conn.request(
                    "session/new",
                    {
                        "cwd": lane.options["cwd"],
                        "mcpServers": [],
                        "_meta": session_meta(False),
                    },
                    timeout=None,
                ),
                deadline,
            )
            session_id = str(
                created.get("sessionId") or created.get("session_id") or ""
            )
            answer = await lane._bounded(
                conn.request(
                    "session/prompt",
                    {
                        "sessionId": session_id,
                        "prompt": [
                            {"type": "text", "text": "Reply with the single word: OK"}
                        ],
                    },
                    timeout=None,
                ),
                deadline,
            )
            result["ok"] = True
            result["stop_reason"] = str(
                answer.get("stopReason") or answer.get("stop_reason") or ""
            )
            result["model"] = _reported_model(created)
        except (TurnError, AcpError, OptionsError, LaneSaturatedError) as exc:
            message = str(exc)
            result["error"] = message
            if _looks_like_sign_in(message):
                result["needs_sign_in"] = True
        finally:
            if permit is not None:
                permit.release()
            if conn is not None and session_id and conn.alive:
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(
                        conn.close_session(session_id), timeout=_CLEANUP_TIMEOUT
                    )
            result["elapsed_ms"] = int((time.monotonic() - started) * 1000)
        return result

    async def close(self) -> None:
        task = self._resource_task
        self._resource_task = None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        for lane in list(self._lanes.values()):
            await lane.close()
        self._lanes.clear()
        await self.mcp.close()
