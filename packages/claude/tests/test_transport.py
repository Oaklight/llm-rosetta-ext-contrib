"""The ``claude_cli`` transport, driven against a fake CLI.

No Claude install, no account and no network are needed: the "CLI" is a small
Python script that reads the gateway's NDJSON frames on stdin and writes the
events the real CLI writes on stdout.  What is under test is this gateway's
half — the frames it builds, the argv that keeps the CLI a model client, the
event mapping, the non-streaming fold, the error path and process cleanup.

The fake CLI appends what it saw to ``$FAKE_CLI_LOG`` as one JSON object per
line, so a test asserts the exact frames and argv the gateway sent rather than
inferring them from the reply.
"""

from __future__ import annotations

import asyncio
import copy
import json
import sys
import inspect
import textwrap
import time
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from llm_rosetta.contracts.transport import (
    UpstreamConnectionError,
    UpstreamTimeoutError,
)
from llm_rosetta_ext.claude.transport._compat import (
    SUPPORTS_LANE_ABANDONED,
    LaneAbandonedError,
    LaneRequestContext,
    LaneSaturatedError,
    use_lane_request_context,
)
from llm_rosetta_ext.claude.transport import ClaudeCliTransport
from llm_rosetta_ext.claude.transport import transport as claude_cli
from llm_rosetta_ext.claude.transport.relay import Relay, RelayError
from llm_rosetta_ext.claude.transport.transport import (
    ClaudeOptions,
    ClaudeOptionsError,
    InvalidRequestError,
    _quota_update,
    _response_body,
    _signal_tree,
    _with_system_reminder,
    build_frames,
    conversation_session_id,
    make_restorer,
    parse_options,
)

#: A minimal stand-in for ``claude``: it reads every frame, notes what it saw,
#: then answers according to ``FAKE_CLI_MODE``.
FAKE_CLI = textwrap.dedent(
    """
    import json, os, sys, time, urllib.error, urllib.request

    MODE = os.environ.get("FAKE_CLI_MODE", "stream")
    LOG = os.environ.get("FAKE_CLI_LOG", "")

    def note(kind, **fields):
        if not LOG:
            return
        with open(LOG, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"kind": kind, **fields}) + "\\n")

    note("boot", pid=os.getpid())

    def send(payload):
        sys.stdout.write(json.dumps(payload) + "\\n")
        sys.stdout.flush()

    frames = []

    def ack():
        send({"type": "result", "subtype": "success", "is_error": False,
              "num_turns": 0})

    def take(frame):
        \"\"\"Note one frame; answer a history turn.  True on the queried frame.\"\"\"
        frames.append(frame)
        note("frame", index=len(frames) - 1, at=time.monotonic())
        if frame.get("shouldQuery") is False:
            # The real CLI acknowledges a queued *user* frame and says nothing
            # about an appended assistant frame.
            if frame.get("type") == "user":
                ack()
                note("ack", index=len(frames) - 1, at=time.monotonic())
            return False
        return True

    if MODE == "chunks":
        # Read the raw pipe, one read at a time.  A transport that writes the
        # whole history at once puts several frames in a single read; one that
        # waits for the acknowledgment puts exactly one there.  The sleep lets
        # a bulk-writing transport finish before the first read.
        time.sleep(0.3)
        done = False
        while not done:
            data = os.read(0, 65536)
            if not data:
                break
            lines = [line for line in data.decode("utf-8").splitlines() if line.strip()]
            note("chunk", lines=len(lines))
            for line in lines:
                if take(json.loads(line)):
                    done = True
                    break
    else:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            if take(json.loads(line)):
                break

    system_path = None
    argv = sys.argv[1:]
    for flag in ("--system-prompt-file", "--append-system-prompt-file"):
        if flag in argv:
            system_path = argv[argv.index(flag) + 1]
    system = ""
    if system_path:
        with open(system_path, encoding="utf-8") as handle:
            system = handle.read()
    settings = {}
    if "--settings" in argv:
        with open(argv[argv.index("--settings") + 1], encoding="utf-8") as handle:
            settings = json.load(handle)

    note("start", argv=argv, frames=frames, system=system,
         settings=settings,
         env={name: os.environ.get(name) for name in (
             "CLAUDE_CODE_EXTRA_BODY",
             "CLAUDE_CODE_MAX_OUTPUT_TOKENS",
             "CLAUDE_CODE_TOTAL_TOKENS_REMINDER",
             "CLAUDE_CODE_DISABLE_FILE_MENTIONS",
             "CLAUDE_CODE_DISABLE_AUTO_MEMORY",
             "CLAUDE_CODE_DISABLE_CLAUDE_MDS",
             "CLAUDE_CODE_DISABLE_REFUSAL_FALLBACK",
             "CLAUDE_CODE_DISABLE_BUNDLED_SKILLS",
             "CLAUDE_CODE_DISABLE_POLICY_SKILLS",
             "DISABLE_AUTO_COMPACT",
             "DISABLE_COMPACT",
             "ENABLE_TOOL_SEARCH",
             "CLAUDE_CODE_MAX_RETRIES",
             "DISABLE_TELEMETRY",
             "DISABLE_AUTOUPDATER",
             "NONESSENTIAL_TRAFFIC",
             "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC",
             "ANTHROPIC_API_KEY",
             "ANTHROPIC_AUTH_TOKEN",
             "ANTHROPIC_BASE_URL",
             "ANTHROPIC_MODEL",
             "CLAUDE_CODE_ENTRYPOINT",
             "CLAUDE_CONFIG_DIR",
         )},
         removed=os.environ.get("FAKE_CLI_REMOVED"),
         kept=os.environ.get("FAKE_CLI_KEPT"),
         pid=os.getpid())

    ASSISTANT = {
        "id": "msg_test", "type": "message", "role": "assistant",
        "model": "claude-test",
        "content": [{"type": "text", "text": "Hello!"}],
        "stop_reason": None, "usage": {"input_tokens": 11, "output_tokens": 0},
    }
    RESULT = {
        "type": "result", "subtype": "success", "is_error": False,
        "num_turns": 1, "stop_reason": "end_turn",
        "usage": {"input_tokens": 11, "output_tokens": 3},
        "result": "Hello!",
        "total_cost_usd": 0.0123,
        "modelUsage": {
            "claude-test": {
                "inputTokens": 11,
                "outputTokens": 3,
                "cacheReadInputTokens": 0,
                "cacheCreationInputTokens": 0,
                "contextWindow": 200000,
                "maxOutputTokens": 32000,
                "costUSD": 0.0123,
            }
        },
    }

    if MODE == "refusal":
        # An upstream refusal: the API answers 200 with an empty message, the
        # refusal stop reason and the policy category in stop_details.
        details = {
            "type": "refusal",
            "category": "reasoning_extraction",
            "explanation": "This request was blocked as it seems to violate the terms.",
        }
        send({"type": "assistant", "message": {
            "id": "msg_refusal", "type": "message", "role": "assistant",
            "model": "claude-test", "content": [],
            "stop_reason": "refusal", "stop_details": details,
            "usage": {"input_tokens": 6, "output_tokens": 0},
        }})
        send({"type": "result", "subtype": "success", "is_error": False,
              "num_turns": 1, "stop_reason": "refusal",
              "stop_details": details,
              "usage": {"input_tokens": 6, "output_tokens": 0}})
        sys.exit(0)

    if MODE == "hang":
        time.sleep(60)
        sys.exit(0)

    if MODE in ("relay-once", "relay-twice"):
        base = os.environ.get("ANTHROPIC_BASE_URL", "")
        # The CLI rebuilds the conversation from the frames it replayed and
        # appends its own annotation message.
        payload = json.dumps({
            "model": "claude-test",
            "messages": [frame["message"] for frame in frames]
            + [{"role": "system", "content": "# Environment\\n/tmp/cli"}],
        }).encode()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        statuses = []
        attempts = 1 if MODE == "relay-once" else 2
        for _ in range(attempts):
            request = urllib.request.Request(
                base + "/v1/messages",
                data=payload,
                headers={"content-type": "application/json",
                         "authorization": "Bearer test-token",
                         "anthropic-version": "2023-06-01",
                         "anthropic-ratelimit-unified-status": "allowed"},
            )
            try:
                with opener.open(request, timeout=10) as response:
                    statuses.append(response.status)
                    response.read()
            except urllib.error.HTTPError as exc:
                statuses.append(exc.code)
                exc.read()
        note("relay", statuses=statuses, base=base)
        send({"type": "assistant", "message": ASSISTANT})
        send(RESULT)
        sys.exit(0)

    if MODE == "relay-refusal":
        # The CLI reports a refused upstream call as prose in one result
        # event; only the relay saw the status.
        base = os.environ.get("ANTHROPIC_BASE_URL", "")
        payload = json.dumps({
            "model": "claude-test",
            "messages": [frame["message"] for frame in frames],
        }).encode()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        request = urllib.request.Request(
            base + "/v1/messages",
            data=payload,
            headers={"content-type": "application/json",
                     "authorization": "Bearer test-token",
                     "anthropic-version": "2023-06-01"},
        )
        try:
            with opener.open(request, timeout=10) as response:
                status, text = response.status, response.read().decode()
        except urllib.error.HTTPError as exc:
            status, text = exc.code, exc.read().decode()
        note("relay", statuses=[status])
        try:
            message = json.loads(text)["error"]["message"]
        except (ValueError, KeyError, TypeError):
            message = text or "refused"
        send({"type": "result", "subtype": "error_during_execution",
              "is_error": True, "num_turns": 1,
              "result": message, "errors": [message]})
        sys.exit(0)

    if MODE == "relay-hang":
        # A refused call, then the CLI backs off instead of reporting it.
        base = os.environ.get("ANTHROPIC_BASE_URL", "")
        payload = json.dumps({
            "model": "claude-test",
            "messages": [frame["message"] for frame in frames],
        }).encode()
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        request = urllib.request.Request(
            base + "/v1/messages",
            data=payload,
            headers={"content-type": "application/json",
                     "authorization": "Bearer test-token",
                     "anthropic-version": "2023-06-01"},
        )
        try:
            with opener.open(request, timeout=10) as response:
                response.read()
        except urllib.error.HTTPError as exc:
            exc.read()
        time.sleep(60)
        sys.exit(0)

    if MODE in ("stream", "chunks"):
        send({"type": "stream_event", "event": {
            "type": "message_start",
            "message": {"id": "msg_test", "type": "message",
                        "role": "assistant", "model": "claude-test",
                        "content": [], "stop_reason": None,
                        "usage": {"input_tokens": 11, "output_tokens": 0}}}})
        send({"type": "stream_event", "event": {
            "type": "content_block_start", "index": 0,
            "content_block": {"type": "text", "text": ""}}})
        send({"type": "stream_event", "event": {
            "type": "content_block_delta", "index": 0,
            "delta": {"type": "text_delta", "text": "Hello"}}})
        send({"type": "stream_event", "event": {
            "type": "content_block_stop", "index": 0}})
        send({"type": "stream_event", "event": {
            "type": "message_delta",
            "delta": {"stop_reason": "end_turn", "stop_sequence": None},
            "usage": {"output_tokens": 3}}})
        send({"type": "stream_event", "event": {"type": "message_stop"}})
        send({"type": "assistant", "message": ASSISTANT})
        send(RESULT)
    elif MODE == "thinking":
        # The stream carries a thinking block and its signature; the whole
        # ``assistant`` event the CLI emits afterwards omits the block, as
        # 2.1.299 does.
        send({"type": "stream_event", "event": {
            "type": "message_start",
            "message": {"id": "msg_test", "type": "message",
                        "role": "assistant", "model": "claude-test",
                        "content": [], "stop_reason": None,
                        "usage": {"input_tokens": 11, "output_tokens": 0}}}})
        send({"type": "stream_event", "event": {
            "type": "content_block_start", "index": 0,
            "content_block": {"type": "thinking", "thinking": "",
                              "signature": ""}}})
        send({"type": "stream_event", "event": {
            "type": "content_block_delta", "index": 0,
            "delta": {"type": "thinking_delta", "thinking": "Think first."}}})
        send({"type": "stream_event", "event": {
            "type": "content_block_delta", "index": 0,
            "delta": {"type": "signature_delta", "signature": "sig-1"}}})
        send({"type": "stream_event", "event": {
            "type": "content_block_stop", "index": 0}})
        send({"type": "stream_event", "event": {
            "type": "content_block_start", "index": 1,
            "content_block": {"type": "text", "text": ""}}})
        send({"type": "stream_event", "event": {
            "type": "content_block_delta", "index": 1,
            "delta": {"type": "text_delta", "text": "Hello"}}})
        send({"type": "stream_event", "event": {
            "type": "content_block_stop", "index": 1}})
        send({"type": "stream_event", "event": {
            "type": "message_delta",
            "delta": {"stop_reason": "end_turn", "stop_sequence": None},
            "usage": {"output_tokens": 3}}})
        send({"type": "stream_event", "event": {"type": "message_stop"}})
        send({"type": "assistant", "message": ASSISTANT})
        send(RESULT)
    elif MODE == "synthetic-thinking":
        # A thinking-only response makes CLI 2.1.299 replace its whole
        # assistant event with a <synthetic> stub; the raw stream events
        # still carry the real message id, model, content and stop reason.
        send({"type": "stream_event", "event": {
            "type": "message_start",
            "message": {"id": "msg_real", "type": "message",
                        "role": "assistant", "model": "claude-test",
                        "content": [], "stop_reason": None,
                        "usage": {"input_tokens": 11, "output_tokens": 0}}}})
        send({"type": "stream_event", "event": {
            "type": "content_block_start", "index": 0,
            "content_block": {"type": "thinking", "thinking": "",
                              "signature": ""}}})
        send({"type": "stream_event", "event": {
            "type": "content_block_delta", "index": 0,
            "delta": {"type": "signature_delta", "signature": "sig-real"}}})
        send({"type": "stream_event", "event": {
            "type": "content_block_stop", "index": 0}})
        send({"type": "stream_event", "event": {
            "type": "message_delta",
            "delta": {"stop_reason": "max_tokens", "stop_sequence": None},
            "usage": {"output_tokens": 5}}})
        send({"type": "stream_event", "event": {"type": "message_stop"}})
        send({"type": "assistant", "message": {
            "id": "00000000-0000-0000-0000-000000000000",
            "type": "message", "role": "assistant", "model": "<synthetic>",
            "content": [{"type": "thinking", "thinking": "",
                         "signature": "sig-real"}],
            "stop_reason": "stop_sequence", "stop_sequence": None,
            "usage": {"input_tokens": 0, "output_tokens": 0},
        }})
        send({"type": "result", "subtype": "success", "is_error": False,
              "num_turns": 1, "stop_reason": "stop_sequence",
              "usage": {"input_tokens": 11, "output_tokens": 5}})
    elif MODE == "whole":
        send({"type": "assistant", "message": ASSISTANT})
        send(RESULT)
    elif MODE == "blocks":
        send({"type": "assistant", "message": {
            "id": "msg_blocks", "type": "message", "role": "assistant",
            "model": "claude-test",
            "content": [
                {"type": "thinking", "thinking": "let me look"},
                {"type": "text", "text": "Calling."},
                {"type": "tool_use", "id": "toolu_9", "name": "lookup",
                 "input": {"q": "x"}},
            ],
            "stop_reason": "tool_use",
            "usage": {"input_tokens": 5, "output_tokens": 7},
        }})
        send({"type": "result", "subtype": "success", "is_error": False,
              "num_turns": 1, "stop_reason": "tool_use",
              "usage": {"input_tokens": 5, "output_tokens": 7}})
    elif MODE == "error":
        send({"type": "result", "subtype": "error_during_execution",
              "is_error": True, "num_turns": 1,
              "errors": ["You've hit your 5-hour limit"]})
    """
)


def _write_cli(tmp_path: Path) -> tuple[str, ...]:
    """Write the fake CLI and return the argv that starts it."""
    script = tmp_path / "fake_claude.py"
    script.write_text(FAKE_CLI, encoding="utf-8")
    return (sys.executable, str(script))


@dataclass
class FakeProvider:
    """The provider view the direct-CLI lane reads, without the gateway."""

    config_name: str = "claude"
    transport: str = "claude_cli"
    keyless: bool = True
    base_url: str = "http://claude.local"
    timeout: float | None = None
    transport_options: Any = field(default_factory=dict)


def _provider(
    argv: tuple[str, ...],
    *,
    env: dict[str, str] | None = None,
    unset: tuple[str, ...] = (),
    args: tuple[str, ...] = (),
    upstream: str | None = None,
    processes: int | None = None,
    max_pending: int | None = None,
    global_max_pending: int | None = None,
    global_processes: int | None = None,
    queue_timeout: float | None = None,
    system_prompt: str | None = None,
    elastic: bool = False,
) -> FakeProvider:
    """A keyless lane whose CLI is the fake one; fixed cap unless requested."""
    options: dict[str, Any] = {"argv": list(argv), "elastic": elastic}
    if not elastic and processes is None:
        options["processes"] = 1
    if env:
        options["env"] = env
    if unset:
        options["env_unset"] = list(unset)
    if args:
        options["args"] = list(args)
    if upstream is not None:
        options["upstream"] = upstream
    if processes is not None:
        options["processes"] = processes
    if max_pending is not None:
        options["max_pending"] = max_pending
    if global_max_pending is not None:
        options["global_max_pending"] = global_max_pending
    if global_processes is not None:
        options["global_processes"] = global_processes
    if queue_timeout is not None:
        options["queue_timeout"] = queue_timeout
    if system_prompt is not None:
        options["system_prompt"] = system_prompt
    return FakeProvider(transport_options=options)


def _log(path: Path) -> list[dict]:
    """Every line the fake CLI noted."""
    if not path.exists():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


async def _wait_for(predicate, timeout: float = 10.0) -> None:
    """Poll *predicate* until it is true, or fail after *timeout* seconds.

    A loaded CI runner can take longer than a fixed sleep to spawn a child;
    the assertion stays exact, only the wait becomes condition-based.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.02)
    assert predicate()


def _start(path: Path) -> dict:
    """The fake CLI's ``start`` note: its argv, the frames and the system text."""
    return next(entry for entry in _log(path) if entry["kind"] == "start")


class FakeUpstream:
    """A scripted Anthropic-shaped upstream that records what it received."""

    def __init__(self, responses: list[tuple[int, bytes]]) -> None:
        self._responses = list(responses)
        self.requests: list[dict] = []
        self._server: asyncio.AbstractServer | None = None

    async def start(self) -> str:
        """Bind a loopback port and return the URL the relay should use."""
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        socket = (self._server.sockets or [None])[0]
        assert socket is not None
        return f"http://127.0.0.1:{socket.getsockname()[1]}"

    async def close(self) -> None:
        """Stop serving."""
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    async def _handle(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            await reader.readline()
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
            self.requests.append({"headers": headers, "body": body})
            status, payload = (
                self._responses.pop(0) if self._responses else (200, b'{"ok":true}')
            )
            head = (
                f"HTTP/1.1 {status} Scripted\r\n"
                "content-type: application/json\r\n"
                f"content-length: {len(payload)}\r\n"
                "anthropic-ratelimit-unified-status: allowed\r\n\r\n"
            )
            writer.write(head.encode("latin-1") + payload)
            await writer.drain()
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except (ConnectionError, OSError):
                pass


def _turn() -> dict:
    """A three-turn conversation, so replay frames are exercised."""
    return {
        "model": "claude-test",
        "max_tokens": 1024,
        "system": [{"type": "text", "text": "You are terse."}],
        "messages": [
            {"role": "user", "content": "name a fruit"},
            {
                "role": "assistant",
                "content": [
                    {"type": "text", "text": "Let me look."},
                    {
                        "type": "tool_use",
                        "id": "toolu_1",
                        "name": "lookup",
                        "input": {"q": "fruit"},
                    },
                ],
            },
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "toolu_1",
                        "content": [{"type": "text", "text": "apple"}],
                    },
                    {"type": "text", "text": "now answer"},
                ],
            },
        ],
    }


def _other_turn() -> dict:
    """A different opening, hence a different derived conversation id."""
    body = _turn()
    body["messages"][0]["content"] = "name a vegetable"
    return body


class TestFrames:
    """The Messages body → CLI frames mapping."""

    def test_system_blocks_are_joined(self) -> None:
        system, _frames = build_frames(
            {
                "system": [
                    {"type": "text", "text": "one"},
                    {"type": "text", "text": "two"},
                ],
                "messages": [{"role": "user", "content": "hi"}],
            }
        )

        assert system == "one\n\ntwo"

    def test_roles_and_tool_ids_survive(self) -> None:
        _system, frames = build_frames(_turn())

        assert [frame["type"] for frame in frames] == ["user", "assistant", "user"]
        call = frames[1]["message"]["content"][1]
        assert call["type"] == "tool_use"
        assert call["id"] == "toolu_1"
        result = frames[2]["message"]["content"][0]
        assert result["type"] == "tool_result"
        assert result["tool_use_id"] == "toolu_1"

    def test_consecutive_user_turns_are_merged(self) -> None:
        _system, frames = build_frames(
            {
                "messages": [
                    {"role": "user", "content": "one"},
                    {
                        "role": "user",
                        "content": [{"type": "text", "text": "two"}],
                    },
                ]
            }
        )

        assert [frame["type"] for frame in frames] == ["user"]
        assert [block["text"] for block in frames[0]["message"]["content"]] == [
            "one",
            "two",
        ]

    def test_a_mid_conversation_system_turn_keeps_its_place(self) -> None:
        # The Messages API keeps a ``system`` role inline on current models,
        # and a same-format request reaches the lane verbatim; the CLI's stdin
        # cannot replay that role, so the turn travels as a user envelope.
        _system, frames = build_frames(
            {
                "messages": [
                    {"role": "user", "content": "start"},
                    {"role": "assistant", "content": "ok"},
                    {"role": "system", "content": "be terse"},
                    {"role": "user", "content": "next"},
                ]
            }
        )

        assert [frame["type"] for frame in frames] == ["user", "assistant", "user"]
        assert [
            block["text"]
            for block in frames[2]["message"]["content"]
            if block.get("type") == "text"
        ] == ["<system>\nbe terse\n</system>", "next"]

    def test_a_system_turn_wraps_its_text_beside_other_parts(self) -> None:
        image = {
            "type": "image",
            "source": {"type": "base64", "media_type": "image/png", "data": "eA=="},
        }
        _system, frames = build_frames(
            {
                "messages": [
                    {"role": "user", "content": "start"},
                    {"role": "assistant", "content": "ok"},
                    {
                        "role": "system",
                        "content": [image, {"type": "text", "text": "look"}],
                    },
                ]
            }
        )

        assert frames[2]["message"]["content"] == [
            image,
            {"type": "text", "text": "<system>\nlook\n</system>"},
        ]

    def test_a_system_turn_without_text_gets_envelope_sentinels(self) -> None:
        image = {
            "type": "image",
            "source": {"type": "base64", "media_type": "image/png", "data": "eA=="},
        }
        _system, frames = build_frames(
            {
                "messages": [
                    {"role": "user", "content": "start"},
                    {"role": "assistant", "content": "ok"},
                    {"role": "system", "content": [image]},
                ]
            }
        )

        assert frames[2]["message"]["content"] == [
            {"type": "text", "text": "<system>"},
            image,
            {"type": "text", "text": "</system>"},
        ]

    def test_signed_assistant_blocks_survive_verbatim(self) -> None:
        thinking = {
            "type": "thinking",
            "thinking": "let me look",
            "signature": "sig-123",
        }
        redacted = {"type": "redacted_thinking", "data": "opaque"}
        call = {
            "type": "tool_use",
            "id": "toolu_1",
            "name": "lookup",
            "input": {"q": "x"},
        }
        _system, frames = build_frames(
            {
                "messages": [
                    {"role": "user", "content": "go"},
                    {
                        "role": "assistant",
                        "content": [thinking, redacted, call],
                        "usage": {"input_tokens": 1},
                    },
                    {"role": "user", "content": "continue"},
                ]
            }
        )

        # The blocks keep their signatures and the local usage metadata does
        # not ride into the replay.
        assert frames[1]["message"] == {
            "role": "assistant",
            "content": [thinking, redacted, call],
        }

    def test_history_frames_do_not_query(self) -> None:
        _system, frames = build_frames(_turn())

        assert frames[0]["shouldQuery"] is False
        assert frames[1]["shouldQuery"] is False
        assert "shouldQuery" not in frames[2]

    def test_assistant_prefill_is_refused(self) -> None:
        with pytest.raises(InvalidRequestError, match="assistant prefill"):
            build_frames(
                {
                    "messages": [
                        {"role": "user", "content": "hi"},
                        {"role": "assistant", "content": "sure"},
                    ]
                }
            )

    def test_session_id_is_stable_for_the_same_start(self) -> None:
        first = build_frames(_turn())
        second = build_frames(_turn())

        assert conversation_session_id(*first) == conversation_session_id(*second)

    def test_a_different_conversation_gets_another_session(self) -> None:
        first = conversation_session_id(*build_frames(_turn()))
        other = build_frames(
            {"messages": [{"role": "user", "content": "a different question"}]}
        )

        assert conversation_session_id(*other) != first


class TestRestore:
    """Putting the host's conversation back over the CLI's annotations."""

    @staticmethod
    def _cli_body(host: dict) -> dict:
        """The conversation as the CLI rebuilds it: an annotation per user turn."""
        messages: list[dict] = []
        for message in copy.deepcopy(host["messages"]):
            # The CLI rewrites string content as a text block.
            if isinstance(message["content"], str):
                message["content"] = [{"type": "text", "text": message["content"]}]
            messages.append(message)
            if message["role"] == "user":
                messages.append(
                    {"role": "system", "content": "# Environment\n/tmp/claude-cli-x"}
                )
        return {"model": "claude-test", "messages": messages}

    @staticmethod
    def _markers(body: dict) -> int:
        total = sum(
            1
            for block in body.get("system") or []
            if isinstance(block, dict) and block.get("cache_control")
        )
        for message in body["messages"]:
            content = message.get("content")
            if isinstance(content, list):
                total += sum(
                    1
                    for block in content
                    if isinstance(block, dict) and block.get("cache_control")
                )
        return total

    def test_the_annotation_messages_are_dropped(self) -> None:
        host = _turn()
        restore = make_restorer(host)

        body = restore(self._cli_body(host))

        assert [message["role"] for message in body["messages"]] == [
            "user",
            "assistant",
            "user",
        ]
        assert "# Environment" not in json.dumps(body)

    def test_a_reshaped_history_still_drops_the_annotations(self) -> None:
        host = _turn()
        restore = make_restorer(host)
        cli_body = self._cli_body(host)
        # The CLI dropped a message (or merged two): the rewrite cannot put the
        # host's conversation back, but the CLI's own annotations must still
        # not reach the API.
        cli_body["messages"] = [
            message
            for message in cli_body["messages"]
            if message["role"] != "assistant"
        ]

        body = restore(cli_body)

        assert [message["role"] for message in body["messages"]] == [
            "user",
            "user",
        ]
        assert "# Environment" not in json.dumps(body)

    def test_a_merged_conversation_drops_the_ttl_annotation(self) -> None:
        """Two consecutive user turns are merged by the CLI.

        The CLI's annotation on the merged turn carries a one-hour breakpoint
        after the host's five-minute one; the API answers 400 for that order.
        """
        host = {
            "model": "claude-test",
            "system": [
                {
                    "type": "text",
                    "text": "a",
                    "cache_control": {"type": "ephemeral"},
                },
                {
                    "type": "text",
                    "text": "b",
                    "cache_control": {"type": "ephemeral"},
                },
            ],
            "messages": [
                {"role": "user", "content": [{"type": "text", "text": "one"}]},
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": "two",
                            "cache_control": {"type": "ephemeral"},
                        }
                    ],
                },
            ],
        }
        restore = make_restorer(host)
        cli_body = {
            "model": "claude-test",
            "system": [
                {
                    "type": "text",
                    "text": "a",
                    "cache_control": {"type": "ephemeral", "ttl": "1h"},
                }
            ],
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "one"},
                        {
                            "type": "text",
                            "text": "two",
                            "cache_control": {"type": "ephemeral"},
                        },
                    ],
                },
                {
                    "role": "system",
                    "content": [
                        {
                            "type": "text",
                            "text": "# Environment",
                            "cache_control": {"type": "ephemeral", "ttl": "1h"},
                        }
                    ],
                },
            ],
        }

        body = restore(cli_body)

        assert [message["role"] for message in body["messages"]] == ["user"]
        assert "# Environment" not in json.dumps(body)
        assert self._markers(body) <= 4
        # The one-hour message marker the API refused is gone with the
        # annotation; the CLI's own system marker keeps its one-hour TTL,
        # which the API accepts before the messages.
        assert all(
            "ttl" not in (block.get("cache_control") or {})
            for message in body["messages"]
            for block in message["content"]
        )

    def test_the_cli_context_before_the_queried_frame_is_dropped(self) -> None:
        host = {
            "model": "claude-test",
            "messages": [
                {"role": "user", "content": [{"type": "text", "text": "one"}]}
            ],
        }
        queried = [{"type": "text", "text": "one"}]
        restore = make_restorer(host, queried=queried)
        cli_body = {
            "model": "claude-test",
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": "<system-reminder>\n# Environment\n/tmp/cli\n</system-reminder>",
                        },
                        {"type": "text", "text": "Today's date is 2026-12-09."},
                        {"type": "text", "text": "one"},
                    ],
                }
            ],
        }

        body = restore(cli_body)

        assert [block["text"] for block in body["messages"][0]["content"]] == ["one"]
        assert "Environment" not in json.dumps(body)

    def test_a_cache_marker_in_the_dropped_context_moves_forward(self) -> None:
        host = {
            "model": "claude-test",
            "messages": [
                {"role": "user", "content": [{"type": "text", "text": "one"}]}
            ],
        }
        queried = [{"type": "text", "text": "one"}]
        restore = make_restorer(host, queried=queried)
        cli_body = {
            "model": "claude-test",
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": "# Environment",
                            "cache_control": {"type": "ephemeral", "ttl": "1h"},
                        },
                        {"type": "text", "text": "one"},
                    ],
                }
            ],
        }

        body = restore(cli_body)

        block = body["messages"][0]["content"][0]
        assert block["text"] == "one"
        assert block["cache_control"] == {"type": "ephemeral", "ttl": "1h"}

    def test_a_tool_result_step_keeps_its_prefix(self) -> None:
        result = {
            "type": "tool_result",
            "tool_use_id": "toolu_1",
            "content": "apple",
        }
        host = {
            "model": "claude-test",
            "messages": [{"role": "user", "content": [result]}],
        }
        restore = make_restorer(host, queried=[result])
        cli_body = {
            "model": "claude-test",
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "# Environment"},
                        result,
                    ],
                }
            ],
        }

        body = restore(cli_body)

        assert len(body["messages"][0]["content"]) == 2
        assert body["messages"][0]["content"][0]["text"] == "# Environment"

    def test_a_tool_result_plus_text_still_drops_the_prefix(self) -> None:
        result = {
            "type": "tool_result",
            "tool_use_id": "toolu_1",
            "content": "apple",
        }
        queried = [result, {"type": "text", "text": "now answer"}]
        host = {
            "model": "claude-test",
            "messages": [{"role": "user", "content": queried}],
        }
        restore = make_restorer(host, queried=queried)
        cli_body = {
            "model": "claude-test",
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "# Environment"},
                        result,
                        {"type": "text", "text": "now answer"},
                    ],
                }
            ],
        }

        body = restore(cli_body)

        assert [block["type"] for block in body["messages"][0]["content"]] == [
            "tool_result",
            "text",
        ]
        assert body["messages"][0]["content"][1]["text"] == "now answer"

    def test_the_context_before_the_first_frame_is_dropped(self) -> None:
        first = [{"type": "text", "text": "one"}]
        queried = [{"type": "text", "text": "two"}]
        host = {
            "model": "claude-test",
            "messages": [
                {"role": "user", "content": first},
                {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "first"}],
                },
                {"role": "user", "content": queried},
            ],
        }
        restore = make_restorer(host, first=first, queried=queried)
        cli_body = {
            "model": "claude-test",
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "# Environment"},
                        {"type": "text", "text": "one"},
                    ],
                },
                {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "first"}],
                },
                {
                    "role": "user",
                    "content": [{"type": "text", "text": "two"}],
                },
            ],
        }

        body = restore(cli_body)

        assert [block["text"] for block in body["messages"][0]["content"]] == ["one"]
        assert [block["text"] for block in body["messages"][-1]["content"]] == ["two"]

    def test_the_expected_count_follows_the_merged_frames(self) -> None:
        host = {
            "model": "claude-test",
            "messages": [
                {"role": "user", "content": [{"type": "text", "text": "one"}]},
                {"role": "user", "content": [{"type": "text", "text": "two"}]},
            ],
        }
        restore = make_restorer(host, expected=1)
        cli_body = {
            "model": "claude-test",
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "one"},
                        {"type": "text", "text": "two"},
                    ],
                },
                {
                    "role": "system",
                    "content": [{"type": "text", "text": "# Environment"}],
                },
            ],
        }

        body = restore(cli_body)

        assert [message["role"] for message in body["messages"]] == ["user"]
        assert body["messages"][0]["content"][-1]["cache_control"] == {
            "type": "ephemeral"
        }

    def test_the_breakpoint_moves_to_the_last_block(self) -> None:
        host = _turn()
        restore = make_restorer(host)

        body = restore(self._cli_body(host))

        assert body["messages"][-1]["content"][-1]["cache_control"] == {
            "type": "ephemeral"
        }

    def test_an_existing_breakpoint_is_left_alone(self) -> None:
        host = _turn()
        host["messages"][-1]["content"][-1]["cache_control"] = {"type": "ephemeral"}
        restore = make_restorer(host)

        body = restore(self._cli_body(host))

        assert self._markers(body) == 1

    def test_the_breakpoint_budget_is_four(self) -> None:
        host = _turn()
        restore = make_restorer(host)
        cli_body = self._cli_body(host)
        # Four markers, the API's limit, so the rewrite has to make room.
        for index, block in ((0, 0), (2, 0), (2, 1), (3, 0)):
            cli_body["messages"][index]["content"][block]["cache_control"] = {
                "type": "ephemeral"
            }

        body = restore(cli_body)

        assert self._markers(body) == 4
        # The oldest message-level marker made room for the new one.
        assert "cache_control" not in body["messages"][0]["content"][0]
        assert body["messages"][-1]["content"][-1]["cache_control"] == {
            "type": "ephemeral"
        }

    def test_a_history_over_budget_still_ends_with_the_new_marker(self) -> None:
        host = _turn()
        restore = make_restorer(host)
        cli_body = self._cli_body(host)
        # Five markers: one more than the API accepts.  The rewrite must free
        # two slots, not one, or the request fails with a 400.
        for index, block in ((0, 0), (2, 0), (2, 1), (3, 0)):
            cli_body["messages"][index]["content"][block]["cache_control"] = {
                "type": "ephemeral"
            }
        cli_body["system"] = [
            {
                "type": "text",
                "text": "host system",
                "cache_control": {"type": "ephemeral"},
            }
        ]

        body = restore(cli_body)

        assert self._markers(body) == 4
        assert "cache_control" not in body["messages"][0]["content"][0]
        assert "cache_control" not in body["messages"][1]["content"][0]
        assert body["messages"][1]["content"][1]["cache_control"] == {
            "type": "ephemeral"
        }
        assert body["system"][0]["cache_control"] == {"type": "ephemeral"}
        assert body["messages"][-1]["content"][-1]["cache_control"] == {
            "type": "ephemeral"
        }

    def test_an_already_marked_last_block_still_trims_the_budget(self) -> None:
        host = _turn()
        restore = make_restorer(host)
        cli_body = self._cli_body(host)
        # The last block already carries the CLI's marker, and four others
        # push the history over the API's limit.  No marker may be added, but
        # the request still has to fit.
        for index, block in ((0, 0), (2, 0), (2, 1), (3, 1)):
            cli_body["messages"][index]["content"][block]["cache_control"] = {
                "type": "ephemeral"
            }
        cli_body["system"] = [
            {
                "type": "text",
                "text": "host system",
                "cache_control": {"type": "ephemeral"},
            }
        ]

        body = restore(cli_body)

        assert self._markers(body) == 4
        assert "cache_control" not in body["messages"][0]["content"][0]
        assert body["system"][0]["cache_control"] == {"type": "ephemeral"}
        assert body["messages"][-1]["content"][-1]["cache_control"] == {
            "type": "ephemeral"
        }


class TestRelay:
    """The loopback relay between the CLI and the upstream."""

    async def test_one_request_reaches_the_upstream(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FAKE_CLI_MODE", "relay-once")
        log = tmp_path / "cli.jsonl"
        monkeypatch.setenv("FAKE_CLI_LOG", str(log))
        upstream = FakeUpstream([(200, b'{"ok":true}')])
        url = await upstream.start()
        transport = ClaudeCliTransport(timeout=30)
        stream = None
        try:
            provider = _provider(_write_cli(tmp_path), upstream=url)
            stream = await transport.send_streaming(provider, "", _turn())
            try:
                [event async for event in stream]
            finally:
                await stream.close()
                await transport.close()
        finally:
            await upstream.close()

        assert len(upstream.requests) == 1
        request = upstream.requests[0]
        assert request["headers"]["authorization"] == "Bearer test-token"
        assert request["headers"]["anthropic-version"] == "2023-06-01"
        assert "anthropic-beta" not in request["headers"]
        body = json.loads(request["body"])
        assert body["model"] == "claude-test"
        # The CLI's own annotation message is dropped and the conversation
        # comes back as the host sent it, with the breakpoint moved last.
        assert [message["role"] for message in body["messages"]] == [
            "user",
            "assistant",
            "user",
        ]
        assert body["messages"][-1]["content"][-1]["cache_control"] == {
            "type": "ephemeral"
        }
        assert stream is not None
        assert [reading.status for reading in stream.readings] == [200]
        assert [reading.restored for reading in stream.readings] == [True]
        assert (
            stream.readings[0].rate_limit()["anthropic-ratelimit-unified-status"]
            == "allowed"
        )

    async def test_policy_fallbacks_ride_the_forwarded_turn(
        self, monkeypatch, tmp_path
    ):
        """A configured fallback list and its beta reach the upstream."""
        monkeypatch.setenv("FAKE_CLI_MODE", "relay-once")
        log = tmp_path / "cli.jsonl"
        monkeypatch.setenv("FAKE_CLI_LOG", str(log))
        upstream = FakeUpstream([(200, b'{"ok":true}')])
        url = await upstream.start()
        transport = ClaudeCliTransport(timeout=30)
        try:
            provider = FakeProvider(
                transport_options={
                    "argv": list(_write_cli(tmp_path)),
                    "upstream": url,
                    "fallbacks": ["claude-sonnet-5-5"],
                }
            )
            stream = await transport.send_streaming(provider, "", _turn())
            try:
                [event async for event in stream]
            finally:
                await stream.close()
                await transport.close()
        finally:
            await upstream.close()

        assert len(upstream.requests) == 1
        request = upstream.requests[0]
        assert request["headers"]["anthropic-beta"] == (
            "server-side-fallback-2026-06-01"
        )
        body = json.loads(request["body"])
        assert body["fallbacks"] == [{"model": "claude-sonnet-5-5"}]

    def test_a_callers_own_fallback_list_is_not_replaced(self):
        relay = Relay(fallbacks=("claude-sonnet-5-5",))

        body = relay._with_fallbacks(b'{"fallbacks":[{"model":"claude-opus-5-5"}]}')

        assert json.loads(body)["fallbacks"] == [{"model": "claude-opus-5-5"}]

    async def test_a_second_attempt_is_refused_locally(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FAKE_CLI_MODE", "relay-twice")
        log = tmp_path / "cli.jsonl"
        monkeypatch.setenv("FAKE_CLI_LOG", str(log))
        upstream = FakeUpstream([(200, b'{"ok":true}')])
        url = await upstream.start()
        transport = ClaudeCliTransport(timeout=30)
        try:
            provider = _provider(_write_cli(tmp_path), upstream=url)
            stream = await transport.send_streaming(provider, "", _turn())
            try:
                [event async for event in stream]
            finally:
                await stream.close()
                await transport.close()
            statuses = [entry for entry in _log(log) if entry["kind"] == "relay"][0][
                "statuses"
            ]
        finally:
            await upstream.close()

        assert statuses == [200, 429]
        assert len(upstream.requests) == 1

    async def test_a_401_lets_one_retry_through(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FAKE_CLI_MODE", "relay-twice")
        log = tmp_path / "cli.jsonl"
        monkeypatch.setenv("FAKE_CLI_LOG", str(log))
        upstream = FakeUpstream([(401, b'{"error":"expired"}'), (200, b'{"ok":true}')])
        url = await upstream.start()
        transport = ClaudeCliTransport(timeout=30)
        try:
            provider = _provider(_write_cli(tmp_path), upstream=url)
            stream = await transport.send_streaming(provider, "", _turn())
            try:
                [event async for event in stream]
            finally:
                await stream.close()
                await transport.close()
            statuses = [entry for entry in _log(log) if entry["kind"] == "relay"][0][
                "statuses"
            ]
        finally:
            await upstream.close()

        assert statuses == [401, 200]
        assert len(upstream.requests) == 2

    def test_a_plain_http_upstream_must_be_loopback(self):
        with pytest.raises(RelayError, match="loopback"):
            Relay("http://api.example.com")

    def test_a_hosted_upstream_must_be_a_url(self):
        with pytest.raises(RelayError, match="not a URL"):
            Relay("api.example.com")


class TestUpstreamRefusal:
    """A refused upstream keeps its status; the CLI only reports prose."""

    @pytest.mark.parametrize(
        ("status", "error_type"),
        [
            (401, "authentication_error"),
            (402, "billing_error"),
            (429, "rate_limit_error"),
            (503, "overloaded_error"),
            (529, "overloaded_error"),
        ],
    )
    async def test_the_upstream_status_reaches_the_caller(
        self, monkeypatch, tmp_path, status, error_type
    ):
        monkeypatch.setenv("FAKE_CLI_MODE", "relay-refusal")
        body = json.dumps(
            {"type": "error", "error": {"type": error_type, "message": "refused"}}
        ).encode()
        upstream = FakeUpstream([(status, body)])
        url = await upstream.start()
        transport = ClaudeCliTransport(timeout=30)
        try:
            provider = _provider(_write_cli(tmp_path), upstream=url)
            response = await transport.send(provider, "", _turn())
        finally:
            await transport.close()
            await upstream.close()

        assert response.status_code == status
        assert response.body is not None
        assert response.body["error"]["type"] == error_type
        assert "refused" in response.error_text

    async def test_a_cli_failure_without_a_status_still_raises(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.setenv("FAKE_CLI_MODE", "error")
        transport = ClaudeCliTransport(timeout=30)
        try:
            provider = _provider(_write_cli(tmp_path))
            with pytest.raises(UpstreamConnectionError):
                await transport.send(provider, "", _turn())
        finally:
            await transport.close()

    async def test_a_refused_probe_is_not_ok(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FAKE_CLI_MODE", "relay-refusal")
        body = json.dumps(
            {
                "type": "error",
                "error": {"type": "billing_error", "message": "credit is low"},
            }
        ).encode()
        upstream = FakeUpstream([(402, body)])
        url = await upstream.start()
        transport = ClaudeCliTransport(timeout=30)
        try:
            provider = _provider(_write_cli(tmp_path), upstream=url)
            result = await transport.probe_provider(provider)
        finally:
            await transport.close()
            await upstream.close()

        assert result["ok"] is False
        assert result["reachable"] is True
        assert "credit is low" in result["error"]

    async def test_a_cli_that_backs_off_does_not_hold_the_turn(
        self, monkeypatch, tmp_path
    ):
        """A retry cannot succeed, so the turn ends at the refusal, not later."""
        monkeypatch.setenv("FAKE_CLI_MODE", "relay-hang")
        body = json.dumps(
            {"type": "error", "error": {"type": "rate_limit_error", "message": "slow"}}
        ).encode()
        upstream = FakeUpstream([(429, body)])
        url = await upstream.start()
        transport = ClaudeCliTransport(timeout=120)
        try:
            provider = _provider(_write_cli(tmp_path), upstream=url)
            started = time.monotonic()
            response = await transport.send(provider, "", _turn())
            elapsed = time.monotonic() - started
        finally:
            await transport.close()
            await upstream.close()

        assert response.status_code == 429
        assert elapsed < 10


class TestTurn:
    """Driving one CLI process."""

    async def test_stream_events_are_forwarded(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FAKE_CLI_MODE", "stream")
        monkeypatch.setenv("FAKE_CLI_LOG", str(tmp_path / "cli.jsonl"))
        transport = ClaudeCliTransport(timeout=30)

        stream = await transport.send_streaming(
            _provider(_write_cli(tmp_path)), "", _turn()
        )
        try:
            events = [event async for event in stream]
        finally:
            await stream.close()
            await transport.close()

        kinds = [event["type"] for event in events]
        assert kinds == [
            "message_start",
            "content_block_start",
            "content_block_delta",
            "content_block_stop",
            "message_delta",
            "message_stop",
        ]
        assert events[2]["delta"] == {"type": "text_delta", "text": "Hello"}

    async def test_argv_keeps_the_cli_a_model_client(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FAKE_CLI_MODE", "stream")
        log = tmp_path / "cli.jsonl"
        monkeypatch.setenv("FAKE_CLI_LOG", str(log))
        transport = ClaudeCliTransport(timeout=30)

        stream = await transport.send_streaming(
            _provider(_write_cli(tmp_path), args=("--setting-sources", "user")),
            "",
            _turn(),
        )
        try:
            [event async for event in stream]
        finally:
            await stream.close()
            await transport.close()

        start = _start(log)
        argv = start["argv"]
        assert argv[0] == "-p"
        assert argv[argv.index("--input-format") + 1] == "stream-json"
        assert argv[argv.index("--output-format") + 1] == "stream-json"
        assert argv[argv.index("--tools") + 1] == ""
        assert argv[argv.index("--model") + 1] == "claude-test"
        assert argv[argv.index("--settings") + 1].endswith("settings.json")
        assert argv[-2:] == ["--setting-sources", "user"]
        assert "--include-partial-messages" in argv
        assert "--no-session-persistence" in argv
        assert "--strict-mcp-config" in argv
        assert argv[argv.index("--mcp-config") + 1] == '{"mcpServers":{}}'
        # The default mode keeps the CLI's own system prompt: neither the
        # replace flag nor an append file is passed, and the host's text
        # travels through the relay's reminder block instead.
        assert "--system-prompt-file" not in argv
        assert "--append-system-prompt-file" not in argv
        assert start["system"] == ""

    async def test_default_system_appends_the_host_prompt(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FAKE_CLI_MODE", "stream")
        log = tmp_path / "cli.jsonl"
        monkeypatch.setenv("FAKE_CLI_LOG", str(log))
        transport = ClaudeCliTransport(timeout=30)

        stream = await transport.send_streaming(
            _provider(_write_cli(tmp_path), system_prompt="default_system"),
            "",
            _turn(),
        )
        try:
            [event async for event in stream]
        finally:
            await stream.close()
            await transport.close()

        start = _start(log)
        argv = start["argv"]
        assert argv[argv.index("--append-system-prompt-file") + 1].endswith("system.md")
        assert "--system-prompt-file" not in argv
        assert start["system"] == "You are terse."

    async def test_system_reminder_keeps_the_cli_prompt_and_rides_the_user_turn(
        self, monkeypatch, tmp_path
    ):
        """The default mode leaves the CLI prompt alone and injects a reminder."""
        monkeypatch.setenv("FAKE_CLI_MODE", "relay-once")
        log = tmp_path / "cli.jsonl"
        monkeypatch.setenv("FAKE_CLI_LOG", str(log))
        upstream = FakeUpstream([(200, b'{"ok":true}')])
        url = await upstream.start()
        transport = ClaudeCliTransport(timeout=30)
        try:
            provider = _provider(_write_cli(tmp_path), upstream=url)
            stream = await transport.send_streaming(provider, "", _turn())
            try:
                [event async for event in stream]
            finally:
                await stream.close()
                await transport.close()
        finally:
            await upstream.close()

        request = upstream.requests[0]
        assert "--system-prompt-file" not in _start(log)["argv"]
        assert "--append-system-prompt-file" not in _start(log)["argv"]
        assert "anthropic-beta" not in request["headers"]
        body = json.loads(request["body"])
        assert all(message["role"] != "system" for message in body["messages"])
        first = body["messages"][0]
        assert first["role"] == "user"
        assert first["content"][0]["text"] == (
            "<system-reminder>\nYou are terse.\n</system-reminder>"
        )

    async def test_request_parameters_reach_the_cli(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FAKE_CLI_MODE", "stream")
        log = tmp_path / "cli.jsonl"
        monkeypatch.setenv("FAKE_CLI_LOG", str(log))
        transport = ClaudeCliTransport(timeout=30)
        turn = _turn()
        turn["max_tokens"] = 4096
        turn["thinking"] = {"type": "adaptive", "display": "summarized"}
        turn["output_config"] = {"effort": "high"}
        turn["context_management"] = {"edits": []}

        stream = await transport.send_streaming(
            _provider(_write_cli(tmp_path)), "", turn
        )
        try:
            [event async for event in stream]
        finally:
            await stream.close()
            await transport.close()

        start = _start(log)
        argv = start["argv"]
        assert argv[argv.index("--effort") + 1] == "high"
        settings_env = start["settings"]["env"]
        assert json.loads(settings_env["CLAUDE_CODE_EXTRA_BODY"]) == {
            "max_tokens": 4096,
            "thinking": {"type": "adaptive", "display": "summarized"},
            "output_config": {"effort": "high"},
            "context_management": {"edits": []},
        }
        assert settings_env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] == "4096"
        assert start["env"]["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] == "4096"

    async def test_cli_context_injection_is_suppressed(self, monkeypatch, tmp_path):
        names = (
            "CLAUDE_CODE_TOTAL_TOKENS_REMINDER",
            "CLAUDE_CODE_DISABLE_FILE_MENTIONS",
            "CLAUDE_CODE_DISABLE_AUTO_MEMORY",
            "CLAUDE_CODE_DISABLE_CLAUDE_MDS",
            "CLAUDE_CODE_DISABLE_REFUSAL_FALLBACK",
            "CLAUDE_CODE_DISABLE_BUNDLED_SKILLS",
            "CLAUDE_CODE_DISABLE_POLICY_SKILLS",
            "DISABLE_AUTO_COMPACT",
            "DISABLE_COMPACT",
            "ENABLE_TOOL_SEARCH",
            "CLAUDE_CODE_MAX_RETRIES",
        )
        for name in names:
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("FAKE_CLI_MODE", "stream")
        log = tmp_path / "cli.jsonl"
        monkeypatch.setenv("FAKE_CLI_LOG", str(log))
        monkeypatch.delenv("DISABLE_TELEMETRY", raising=False)
        monkeypatch.delenv("DISABLE_AUTOUPDATER", raising=False)
        transport = ClaudeCliTransport(timeout=30)

        stream = await transport.send_streaming(
            _provider(_write_cli(tmp_path)), "", _turn()
        )
        try:
            [event async for event in stream]
        finally:
            await stream.close()
            await transport.close()

        env = _start(log)["env"]
        assert env["CLAUDE_CODE_TOTAL_TOKENS_REMINDER"] == "off"
        assert env["CLAUDE_CODE_DISABLE_FILE_MENTIONS"] == "1"
        assert env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] == "1"
        assert env["CLAUDE_CODE_DISABLE_CLAUDE_MDS"] == "1"
        assert env["DISABLE_AUTO_COMPACT"] == "1"
        assert env["DISABLE_COMPACT"] == "1"
        assert env["ENABLE_TOOL_SEARCH"] == "false"
        assert env["CLAUDE_CODE_MAX_RETRIES"] == "0"
        assert env["CLAUDE_CODE_DISABLE_REFUSAL_FALLBACK"] == "1"
        assert env["CLAUDE_CODE_DISABLE_BUNDLED_SKILLS"] == "1"
        assert env["CLAUDE_CODE_DISABLE_POLICY_SKILLS"] == "1"

    async def test_an_empty_system_prompt_passes_no_system_flag(
        self, monkeypatch, tmp_path
    ):
        """No host system text means no flag: the CLI's own prompt stands."""
        monkeypatch.setenv("FAKE_CLI_MODE", "stream")
        log = tmp_path / "cli.jsonl"
        monkeypatch.setenv("FAKE_CLI_LOG", str(log))
        transport = ClaudeCliTransport(timeout=30)
        turn = _turn()
        del turn["system"]

        stream = await transport.send_streaming(
            _provider(_write_cli(tmp_path), system_prompt="default_system"),
            "",
            turn,
        )
        try:
            [event async for event in stream]
        finally:
            await stream.close()
            await transport.close()

        start = _start(log)
        argv = start["argv"]
        assert "--system-prompt-file" not in argv
        assert "--append-system-prompt-file" not in argv
        assert start["system"] == ""

    async def test_a_context_window_tag_reaches_the_cli_verbatim(
        self, monkeypatch, tmp_path
    ):
        """``[1m]`` is the CLI's own 1M opt-in; the gateway must not strip it.

        The CLI resolves the tag itself: a bare model id gets the model's
        normal window, an id with ``[1m]`` asks for one million tokens.  An
        unknown id falls back to the CLI's 200K default.  Rewriting the id
        here would silently pin every route to the wrong window.
        """
        monkeypatch.setenv("FAKE_CLI_MODE", "stream")
        log = tmp_path / "cli.jsonl"
        monkeypatch.setenv("FAKE_CLI_LOG", str(log))
        transport = ClaudeCliTransport(timeout=30)

        turn = _turn()
        turn["model"] = "claude-sonnet-5[1m]"
        stream = await transport.send_streaming(
            _provider(_write_cli(tmp_path)), "", turn
        )
        try:
            [event async for event in stream]
        finally:
            await stream.close()
            await transport.close()

        argv = _start(log)["argv"]
        assert argv[argv.index("--model") + 1] == "claude-sonnet-5[1m]"

    async def test_the_conversation_arrives_as_frames(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FAKE_CLI_MODE", "stream")
        log = tmp_path / "cli.jsonl"
        monkeypatch.setenv("FAKE_CLI_LOG", str(log))
        monkeypatch.delenv("DISABLE_TELEMETRY", raising=False)
        monkeypatch.delenv("DISABLE_AUTOUPDATER", raising=False)
        transport = ClaudeCliTransport(timeout=30)

        stream = await transport.send_streaming(
            _provider(_write_cli(tmp_path)), "", _turn()
        )
        try:
            [event async for event in stream]
        finally:
            await stream.close()
            await transport.close()

        frames = _start(log)["frames"]
        assert [frame["type"] for frame in frames] == ["user", "assistant", "user"]
        assert frames[0]["message"]["content"] == [
            {"type": "text", "text": "name a fruit"}
        ]

    async def test_the_history_is_written_one_frame_per_acknowledgment(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.setenv("FAKE_CLI_MODE", "chunks")
        log = tmp_path / "cli.jsonl"
        monkeypatch.setenv("FAKE_CLI_LOG", str(log))
        transport = ClaudeCliTransport(timeout=30)

        stream = await transport.send_streaming(
            _provider(_write_cli(tmp_path)), "", _turn()
        )
        try:
            [event async for event in stream]
        finally:
            await stream.close()
            await transport.close()

        chunks = [entry["lines"] for entry in _log(log) if entry["kind"] == "chunk"]
        # Writing the whole history at once makes the CLI fold the later user
        # frames into the turn's own message, and the model answers the first
        # question.  The first read must therefore hold the first history frame
        # alone: it is written only once the CLI has acknowledged the previous
        # queued turn.
        assert chunks[0] == 1
        assert len(_start(log)["frames"]) == 3

    async def test_a_whole_message_is_synthesised_into_events(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.setenv("FAKE_CLI_MODE", "whole")
        monkeypatch.setenv("FAKE_CLI_LOG", str(tmp_path / "cli.jsonl"))
        transport = ClaudeCliTransport(timeout=30)

        stream = await transport.send_streaming(
            _provider(_write_cli(tmp_path)), "", _turn()
        )
        try:
            events = [event async for event in stream]
        finally:
            await stream.close()
            await transport.close()

        kinds = [event["type"] for event in events]
        assert kinds[0] == "message_start"
        assert "content_block_delta" in kinds
        assert kinds[-2:] == ["message_delta", "message_stop"]
        delta = next(
            event for event in events if event["type"] == "content_block_delta"
        )
        assert delta["delta"]["text"] == "Hello!"

    async def test_a_refusal_is_synthesised_with_its_details(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.setenv("FAKE_CLI_MODE", "refusal")
        monkeypatch.setenv("FAKE_CLI_LOG", str(tmp_path / "cli.jsonl"))
        transport = ClaudeCliTransport(timeout=30)

        stream = await transport.send_streaming(
            _provider(_write_cli(tmp_path)), "", _turn()
        )
        try:
            events = [event async for event in stream]
        finally:
            await stream.close()
            await transport.close()

        delta = next(event for event in events if event["type"] == "message_delta")
        assert delta["delta"]["stop_reason"] == "refusal"
        assert delta["delta"]["stop_details"] == {
            "type": "refusal",
            "category": "reasoning_extraction",
            "explanation": "This request was blocked as it seems to violate the terms.",
        }

    async def test_a_folded_refusal_keeps_its_details(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FAKE_CLI_MODE", "refusal")
        monkeypatch.setenv("FAKE_CLI_LOG", str(tmp_path / "cli.jsonl"))
        transport = ClaudeCliTransport(timeout=30)

        response = await transport.send(_provider(_write_cli(tmp_path)), "", _turn())
        await transport.close()

        assert response.body is not None
        assert response.body["stop_reason"] == "refusal"
        assert response.body["content"] == []
        assert response.body["stop_details"]["category"] == "reasoning_extraction"

    async def test_thinking_and_tool_use_are_synthesised(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FAKE_CLI_MODE", "blocks")
        monkeypatch.setenv("FAKE_CLI_LOG", str(tmp_path / "cli.jsonl"))
        transport = ClaudeCliTransport(timeout=30)

        stream = await transport.send_streaming(
            _provider(_write_cli(tmp_path)), "", _turn()
        )
        try:
            events = [event async for event in stream]
        finally:
            await stream.close()
            await transport.close()

        starts = [
            event["content_block"]["type"]
            for event in events
            if event["type"] == "content_block_start"
        ]
        assert starts == ["thinking", "text", "tool_use"]
        tool = next(
            event["content_block"]
            for event in events
            if event["type"] == "content_block_start"
            and event["content_block"]["type"] == "tool_use"
        )
        assert tool["id"] == "toolu_9"
        assert tool["name"] == "lookup"
        delta = next(
            event
            for event in events
            if event["type"] == "content_block_delta"
            and event["delta"]["type"] == "input_json_delta"
        )
        assert json.loads(delta["delta"]["partial_json"]) == {"q": "x"}

    async def test_non_streaming_folds_the_turn(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FAKE_CLI_MODE", "whole")
        monkeypatch.setenv("FAKE_CLI_LOG", str(tmp_path / "cli.jsonl"))
        transport = ClaudeCliTransport(timeout=30)

        response = await transport.send(_provider(_write_cli(tmp_path)), "", _turn())
        await transport.close()

        assert response.status_code == 200
        assert response.body is not None
        assert response.body["content"] == [{"type": "text", "text": "Hello!"}]
        assert response.body["stop_reason"] == "end_turn"
        assert response.body["usage"]["input_tokens"] == 11
        assert response.body["usage"]["output_tokens"] == 3
        assert response.meta is not None
        facts = response.meta["claude_cli"]
        assert facts["usage"]["output_tokens"] == 3
        assert facts["total_cost_usd"] == 0.0123
        assert facts["model_usage"]["claude-test"]["contextWindow"] == 200000

    async def test_non_streaming_keeps_the_streams_thinking(
        self, monkeypatch, tmp_path
    ):
        """The CLI's whole ``assistant`` event omits thinking; the stream has it."""
        monkeypatch.setenv("FAKE_CLI_MODE", "thinking")
        monkeypatch.setenv("FAKE_CLI_LOG", str(tmp_path / "cli.jsonl"))
        transport = ClaudeCliTransport(timeout=30)

        response = await transport.send(_provider(_write_cli(tmp_path)), "", _turn())
        await transport.close()

        assert response.body is not None
        content = response.body["content"]
        assert [block["type"] for block in content] == ["thinking", "text"]
        assert content[0]["thinking"] == "Think first."
        assert content[0]["signature"] == "sig-1"
        assert content[1]["text"] == "Hello"

    async def test_non_streaming_uses_the_stream_over_a_synthetic_stub(
        self, monkeypatch, tmp_path
    ):
        """A CLI-built ``<synthetic>`` stub must not replace the model answer.

        A thinking-only turn (for example a small ``max_tokens`` spent on
        thinking) makes the CLI emit a synthetic assistant event with a random
        UUID, the ``<synthetic>`` model and ``stop_sequence``.  The raw stream
        events still carry the upstream message's id, model, content and stop
        reason, so the non-streaming fold uses them.
        """
        monkeypatch.setenv("FAKE_CLI_MODE", "synthetic-thinking")
        monkeypatch.setenv("FAKE_CLI_LOG", str(tmp_path / "cli.jsonl"))
        transport = ClaudeCliTransport(timeout=30)

        response = await transport.send(_provider(_write_cli(tmp_path)), "", _turn())
        await transport.close()

        assert response.status_code == 200
        body = response.body
        assert body is not None
        assert body["id"] == "msg_real"
        assert body["model"] == "claude-test"
        assert body["stop_reason"] == "max_tokens"
        assert body["content"] == [
            {"type": "thinking", "thinking": "", "signature": "sig-real"}
        ]
        assert body["usage"]["input_tokens"] == 11
        assert body["usage"]["output_tokens"] == 5

    async def test_the_stream_reports_the_lane_accounting(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FAKE_CLI_MODE", "stream")
        monkeypatch.setenv("FAKE_CLI_LOG", str(tmp_path / "cli.jsonl"))
        transport = ClaudeCliTransport(timeout=30)

        stream = await transport.send_streaming(
            _provider(_write_cli(tmp_path)), "", _turn()
        )
        try:
            [event async for event in stream]
            facts = stream.lane_profile()["claude_cli"]
        finally:
            await stream.close()
            await transport.close()

        assert facts["usage"] == {"input_tokens": 11, "output_tokens": 3}
        assert facts["total_cost_usd"] == 0.0123
        assert facts["model_usage"]["claude-test"]["maxOutputTokens"] == 32000

    async def test_a_turn_waits_for_the_providers_process_slot(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.setenv("FAKE_CLI_MODE", "stream")
        log = tmp_path / "cli.jsonl"
        monkeypatch.setenv("FAKE_CLI_LOG", str(log))
        transport = ClaudeCliTransport(timeout=30)
        provider = _provider(_write_cli(tmp_path))

        first = await transport.send_streaming(provider, "", _turn())
        second_task = asyncio.create_task(
            transport.send_streaming(provider, "", _turn())
        )
        second = None
        try:
            await _wait_for(
                lambda: len([e for e in _log(log) if e["kind"] == "boot"]) == 1
            )
            await first.close()
            second = await second_task
            await _wait_for(
                lambda: len([e for e in _log(log) if e["kind"] == "boot"]) == 2
            )
        finally:
            if not second_task.done():
                second_task.cancel()
                try:
                    await second_task
                except asyncio.CancelledError:
                    pass
            if second is not None:
                await second.close()
            await first.close()
            await transport.close()

    async def test_transport_level_hard_cap_cannot_be_raised_by_a_provider(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.setenv("FAKE_CLI_MODE", "stream")
        monkeypatch.setenv("FAKE_CLI_LOG", str(tmp_path / "cli.jsonl"))
        transport = ClaudeCliTransport(timeout=30, global_processes=1)
        first_provider = _provider(_write_cli(tmp_path), processes=4)
        second_provider = _provider(_write_cli(tmp_path), processes=4)
        second_provider.config_name = "claude-other"

        first = await transport.send_streaming(first_provider, "", _turn())
        second_task = asyncio.create_task(
            transport.send_streaming(second_provider, "", _turn())
        )
        second = None
        try:
            await asyncio.sleep(0.3)
            assert not second_task.done()
            await first.close()
            second = await asyncio.wait_for(second_task, timeout=5)
            assert second is not None
        finally:
            if not second_task.done():
                second_task.cancel()
                try:
                    await second_task
                except asyncio.CancelledError:
                    pass
            if second is not None:
                await second.close()
            await first.close()
            await transport.close()

    async def test_transport_level_pending_ceiling_applies(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FAKE_CLI_MODE", "stream")
        monkeypatch.setenv("FAKE_CLI_LOG", str(tmp_path / "cli.jsonl"))
        transport = ClaudeCliTransport(
            timeout=30, global_processes=1, global_max_pending=1
        )
        provider = _provider(_write_cli(tmp_path), max_pending=10)

        first = await transport.send_streaming(provider, "", _turn())
        queued = asyncio.create_task(transport.send_streaming(provider, "", _turn()))
        try:
            await asyncio.sleep(0.2)
            with pytest.raises(LaneSaturatedError) as caught:
                await transport.send_streaming(provider, "", _turn())
            assert caught.value.scope == "global"
            assert caught.value.pending == 1
        finally:
            queued.cancel()
            try:
                await queued
            except asyncio.CancelledError:
                pass
            await first.close()
            await transport.close()

    async def test_non_streaming_response_carries_stage_timings(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.setenv("FAKE_CLI_MODE", "stream")
        monkeypatch.setenv("FAKE_CLI_LOG", str(tmp_path / "cli.jsonl"))
        transport = ClaudeCliTransport(timeout=30)
        response = await transport.send(_provider(_write_cli(tmp_path)), "", _turn())
        assert response.status_code == 200
        timing = response.meta["claude_cli_timing"]
        assert timing["queue_ms"] >= 0
        assert timing["spawn_ms"] >= 0
        assert timing["replay_ms"] >= 0
        assert timing["first_event_ms"] >= 0
        assert timing["total_ms"] >= 0
        await transport.close()

    async def test_cancelling_close_waits_for_the_child_before_releasing(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.setenv("FAKE_CLI_MODE", "hang")
        monkeypatch.setenv("FAKE_CLI_LOG", str(tmp_path / "cli.jsonl"))
        transport = ClaudeCliTransport(timeout=30)
        provider = _provider(_write_cli(tmp_path))
        stream = await transport.send_streaming(provider, "", _turn())
        process = stream._cli.process

        closer = asyncio.create_task(stream.close())
        await asyncio.sleep(0.05)
        closer.cancel()
        try:
            await closer
        except asyncio.CancelledError:
            pass
        # The child must be gone before the slot is free again.
        assert process.returncode is not None
        snapshot = transport.capacity_snapshot()
        assert snapshot["providers"]["claude"]["active"] == 0
        assert snapshot["counters"]["released"] == 1
        await transport.close()

    async def test_a_full_lane_refuses_instead_of_queueing_past_the_bound(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.setenv("FAKE_CLI_MODE", "stream")
        monkeypatch.setenv("FAKE_CLI_LOG", str(tmp_path / "cli.jsonl"))
        transport = ClaudeCliTransport(timeout=30)
        provider = _provider(_write_cli(tmp_path), max_pending=0)

        first = await transport.send_streaming(provider, "", _turn())
        try:
            with pytest.raises(LaneSaturatedError) as caught:
                await transport.send_streaming(provider, "", _turn())
            assert caught.value.reason == "local_capacity"
            assert caught.value.scope == "provider"
            assert caught.value.active == 1
            assert caught.value.limit == 1
            assert caught.value.retry_after_header() == "1"
            assert caught.value.as_profile()["reason"] == "local_capacity"
            if hasattr(caught.value, "upstream_attempt"):
                assert caught.value.upstream_attempt == "unknown"
                assert caught.value.as_profile()["upstream_attempt"] == "unknown"
        finally:
            await first.close()
            await transport.close()

    async def test_a_queued_turn_times_out_and_frees_its_place(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.setenv("FAKE_CLI_MODE", "stream")
        monkeypatch.setenv("FAKE_CLI_LOG", str(tmp_path / "cli.jsonl"))
        transport = ClaudeCliTransport(timeout=30)
        provider = _provider(_write_cli(tmp_path), max_pending=1, queue_timeout=0.05)

        first = await transport.send_streaming(provider, "", _turn())
        try:
            with pytest.raises(LaneSaturatedError) as caught:
                await transport.send_streaming(provider, "", _turn())
            assert caught.value.timed_out is True
            assert caught.value.reason == "local_capacity"
            if hasattr(caught.value, "upstream_attempt"):
                assert caught.value.upstream_attempt == "unknown"
            snapshot = transport.capacity_snapshot()
            assert snapshot["global"]["pending"] == 0
            assert snapshot["counters"]["timed_out"] == 1
        finally:
            await first.close()
            await transport.close()

    async def test_a_queued_turn_runs_after_the_slot_is_released(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.setenv("FAKE_CLI_MODE", "stream")
        log = tmp_path / "cli.jsonl"
        monkeypatch.setenv("FAKE_CLI_LOG", str(log))
        transport = ClaudeCliTransport(timeout=30)
        provider = _provider(_write_cli(tmp_path), max_pending=1)

        first = await transport.send_streaming(provider, "", _turn())
        second_task = asyncio.create_task(
            transport.send_streaming(provider, "", _turn())
        )
        second = None
        try:
            await asyncio.sleep(0.3)
            snapshot = transport.capacity_snapshot()
            assert snapshot["providers"]["claude"]["active"] == 1
            assert snapshot["providers"]["claude"]["pending"] == 1
            await first.close()
            second = await asyncio.wait_for(second_task, timeout=5)
            assert second is not None
        finally:
            if not second_task.done():
                second_task.cancel()
                try:
                    await second_task
                except asyncio.CancelledError:
                    pass
            if second is not None:
                await second.close()
            await first.close()
            await transport.close()
        snapshot = transport.capacity_snapshot()
        assert snapshot["providers"]["claude"]["active"] == 0
        assert snapshot["providers"]["claude"]["pending"] == 0
        assert snapshot["counters"]["admitted"] == 2
        assert snapshot["counters"]["released"] == 2

    async def test_cancelling_a_queued_turn_does_not_leak_a_slot(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.setenv("FAKE_CLI_MODE", "stream")
        monkeypatch.setenv("FAKE_CLI_LOG", str(tmp_path / "cli.jsonl"))
        transport = ClaudeCliTransport(timeout=30)
        provider = _provider(_write_cli(tmp_path), max_pending=1)

        first = await transport.send_streaming(provider, "", _turn())
        waiter = asyncio.create_task(transport.send_streaming(provider, "", _turn()))
        try:
            await asyncio.sleep(0.2)
            waiter.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiter
            await first.close()
            # The cancelled waiter must not have consumed the released slot.
            again = await asyncio.wait_for(
                transport.send_streaming(provider, "", _turn()), timeout=5
            )
            try:
                snapshot = transport.capacity_snapshot()
                assert snapshot["providers"]["claude"]["active"] == 1
                assert snapshot["providers"]["claude"]["pending"] == 0
            finally:
                await again.close()
        finally:
            if not waiter.done():
                waiter.cancel()
            await first.close()
            await transport.close()
        assert transport.capacity_snapshot()["providers"]["claude"]["active"] == 0

    async def test_a_global_cap_spans_providers_and_is_fair(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.setenv("FAKE_CLI_MODE", "stream")
        monkeypatch.setenv("FAKE_CLI_LOG", str(tmp_path / "cli.jsonl"))
        transport = ClaudeCliTransport(timeout=30)
        first_provider = _provider(
            _write_cli(tmp_path), processes=2, global_processes=1
        )
        second_provider = _provider(
            _write_cli(tmp_path), processes=2, global_processes=1
        )
        second_provider.config_name = "claude-other"

        first = await transport.send_streaming(first_provider, "", _turn())
        second_task = asyncio.create_task(
            transport.send_streaming(second_provider, "", _turn())
        )
        second = None
        try:
            await asyncio.sleep(0.3)
            assert not second_task.done(), "the global cap must hold it"
            await first.close()
            second = await asyncio.wait_for(second_task, timeout=5)
            assert second is not None
            snapshot = transport.capacity_snapshot()
            assert snapshot["global"] == {
                "limit": 1,
                "active": 1,
                "pending": 0,
                "pending_oldest_ms": 0.0,
            }
        finally:
            if not second_task.done():
                second_task.cancel()
                try:
                    await second_task
                except asyncio.CancelledError:
                    pass
            if second is not None:
                await second.close()
            await first.close()
            await transport.close()

    async def test_a_queued_turn_for_one_provider_does_not_block_another(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.setenv("FAKE_CLI_MODE", "stream")
        monkeypatch.setenv("FAKE_CLI_LOG", str(tmp_path / "cli.jsonl"))
        transport = ClaudeCliTransport(timeout=30)
        first_provider = _provider(_write_cli(tmp_path), max_pending=1)
        second_provider = _provider(_write_cli(tmp_path), max_pending=1)
        second_provider.config_name = "claude-other"

        first = await transport.send_streaming(first_provider, "", _turn())
        queued = asyncio.create_task(
            transport.send_streaming(first_provider, "", _turn())
        )
        other = None
        try:
            await asyncio.sleep(0.2)
            # The other provider has its own slot and must not wait behind
            # the first provider's queue.
            other = await asyncio.wait_for(
                transport.send_streaming(second_provider, "", _turn()), timeout=2
            )
            assert other is not None
        finally:
            queued.cancel()
            try:
                await queued
            except asyncio.CancelledError:
                pass
            if other is not None:
                await other.close()
            await first.close()
            await transport.close()

    async def test_disconnect_before_admission_cancels_the_wait(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.setenv("FAKE_CLI_MODE", "stream")
        monkeypatch.setenv("FAKE_CLI_LOG", str(tmp_path / "cli.jsonl"))
        transport = ClaudeCliTransport(timeout=30)
        provider = _provider(_write_cli(tmp_path), max_pending=1)
        first = await transport.send_streaming(provider, "", _turn())
        try:
            with (
                use_lane_request_context(
                    LaneRequestContext(is_disconnected=lambda: True)
                ),
                pytest.raises(
                    LaneAbandonedError
                    if SUPPORTS_LANE_ABANDONED
                    else asyncio.CancelledError
                ),
            ):
                await transport.send_streaming(provider, "", _turn())
            snapshot = transport.capacity_snapshot()
            assert snapshot["providers"]["claude"]["pending"] == 0
            if SUPPORTS_LANE_ABANDONED:
                assert snapshot["counters"]["abandoned"] == 1
                assert snapshot["counters"]["cancelled"] == 0
            else:
                assert snapshot["counters"]["abandoned"] == 0
                assert snapshot["counters"]["cancelled"] == 1
            await first.close()
            again = await asyncio.wait_for(
                transport.send_streaming(provider, "", _turn()), timeout=5
            )
            await again.close()
        finally:
            await first.close()
            await transport.close()

    async def test_the_slot_is_not_released_before_the_child_has_stopped(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.setenv("FAKE_CLI_MODE", "hang")
        monkeypatch.setenv("FAKE_CLI_LOG", str(tmp_path / "cli.jsonl"))
        transport = ClaudeCliTransport(timeout=30)
        provider = _provider(_write_cli(tmp_path))

        stream = await transport.send_streaming(provider, "", _turn())
        await stream.close()
        snapshot = transport.capacity_snapshot()
        assert snapshot["providers"]["claude"]["active"] == 0
        assert snapshot["counters"]["released"] == 1
        await transport.close()

    async def test_closing_twice_releases_the_slot_once(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FAKE_CLI_MODE", "stream")
        monkeypatch.setenv("FAKE_CLI_LOG", str(tmp_path / "cli.jsonl"))
        transport = ClaudeCliTransport(timeout=30)
        provider = _provider(_write_cli(tmp_path))

        stream = await transport.send_streaming(provider, "", _turn())
        await stream.close()
        await stream.close()
        assert transport.capacity_snapshot()["counters"]["released"] == 1
        # One release means the next turn gets exactly one slot, not two.
        first = await transport.send_streaming(provider, "", _turn())
        second_task = asyncio.create_task(
            transport.send_streaming(provider, "", _turn())
        )
        try:
            await asyncio.sleep(0.3)
            assert not second_task.done()
        finally:
            second_task.cancel()
            try:
                await second_task
            except asyncio.CancelledError:
                pass
            await first.close()
            await transport.close()

    async def test_the_processes_option_raises_the_cap(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FAKE_CLI_MODE", "stream")
        log = tmp_path / "cli.jsonl"
        monkeypatch.setenv("FAKE_CLI_LOG", str(log))
        transport = ClaudeCliTransport(timeout=30)
        provider = _provider(_write_cli(tmp_path), processes=2)

        first = await asyncio.wait_for(
            transport.send_streaming(provider, "", _turn()), timeout=10
        )
        second = await asyncio.wait_for(
            transport.send_streaming(provider, "", _other_turn()), timeout=10
        )
        try:
            await _wait_for(
                lambda: len([e for e in _log(log) if e["kind"] == "boot"]) == 2
            )
        finally:
            await second.close()
            await first.close()
            await transport.close()

    async def test_two_providers_do_not_share_a_slot(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FAKE_CLI_MODE", "stream")
        log = tmp_path / "cli.jsonl"
        monkeypatch.setenv("FAKE_CLI_LOG", str(log))
        transport = ClaudeCliTransport(timeout=30)
        first_provider = _provider(_write_cli(tmp_path))
        second_provider = _provider(_write_cli(tmp_path))
        second_provider.config_name = "claude-other"

        first = await transport.send_streaming(first_provider, "", _turn())
        second = await transport.send_streaming(second_provider, "", _turn())
        try:
            await _wait_for(
                lambda: len([e for e in _log(log) if e["kind"] == "boot"]) == 2
            )
        finally:
            await first.close()
            await second.close()
            await transport.close()

    async def test_a_failed_start_releases_the_slot(self, tmp_path):
        transport = ClaudeCliTransport(timeout=5)
        provider = _provider((str(tmp_path / "does-not-exist"),))

        with pytest.raises(UpstreamConnectionError, match="cannot start"):
            await transport.send_streaming(provider, "", _turn())
        with pytest.raises(UpstreamConnectionError, match="cannot start"):
            await asyncio.wait_for(
                transport.send_streaming(provider, "", _turn()), timeout=5
            )

    async def test_an_unreplayable_request_is_a_400_not_a_502(self, tmp_path):
        transport = ClaudeCliTransport(timeout=5)
        provider = _provider((str(tmp_path / "never-started"),))
        body = {"model": "m", "max_tokens": 8, "messages": []}

        response = await transport.send(provider, "", body)

        assert response.status_code == 400
        assert response.body == {
            "type": "error",
            "error": {
                "type": "invalid_request_error",
                "message": response.body["error"]["message"],
            },
        }
        assert "non-empty user message" in response.body["error"]["message"]

        stream = await transport.send_streaming(provider, "", body)
        async with stream:
            assert stream.is_error
            assert stream.status_code == 400
            envelope = json.loads(await stream.read_error())
            assert envelope["error"]["type"] == "invalid_request_error"
            assert [event async for event in stream] == []
        await transport.close()

    async def test_a_400_request_releases_the_slot(self, tmp_path):
        transport = ClaudeCliTransport(timeout=5)
        provider = _provider((str(tmp_path / "never-started"),))
        body = {"model": "m", "max_tokens": 8, "messages": []}

        for _ in range(3):
            response = await asyncio.wait_for(
                transport.send(provider, "", body), timeout=5
            )
            assert response.status_code == 400
        await transport.close()

    async def test_an_error_result_raises(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FAKE_CLI_MODE", "error")
        monkeypatch.setenv("FAKE_CLI_LOG", str(tmp_path / "cli.jsonl"))
        transport = ClaudeCliTransport(timeout=30)

        stream = await transport.send_streaming(
            _provider(_write_cli(tmp_path)), "", _turn()
        )
        try:
            with pytest.raises(UpstreamConnectionError, match="5-hour limit"):
                [event async for event in stream]
        finally:
            await stream.close()
            await transport.close()

    async def test_close_stops_a_hung_turn(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FAKE_CLI_MODE", "hang")
        monkeypatch.setenv("FAKE_CLI_LOG", str(tmp_path / "cli.jsonl"))
        transport = ClaudeCliTransport(timeout=30)

        stream = await transport.send_streaming(
            _provider(_write_cli(tmp_path)), "", _turn()
        )
        started = time.monotonic()
        await stream.close()
        await transport.close()

        assert time.monotonic() - started < 10

    async def test_silence_times_out(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FAKE_CLI_MODE", "hang")
        monkeypatch.setenv("FAKE_CLI_LOG", str(tmp_path / "cli.jsonl"))
        transport = ClaudeCliTransport(timeout=0.2)

        stream = await transport.send_streaming(
            _provider(_write_cli(tmp_path)), "", _turn()
        )
        try:
            with pytest.raises(UpstreamTimeoutError, match="silent"):
                [event async for event in stream]
        finally:
            await stream.close()
            await transport.close()

    async def test_env_overrides_and_removals_reach_the_child(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.setenv("FAKE_CLI_MODE", "stream")
        log = tmp_path / "cli.jsonl"
        monkeypatch.setenv("FAKE_CLI_LOG", str(log))
        monkeypatch.setenv("FAKE_CLI_REMOVED", "inherited-secret")
        provider = _provider(
            _write_cli(tmp_path),
            env={"FAKE_CLI_KEPT": "yes"},
            unset=("FAKE_CLI_REMOVED",),
        )
        transport = ClaudeCliTransport(timeout=30)

        stream = await transport.send_streaming(provider, "", _turn())
        try:
            [event async for event in stream]
        finally:
            await stream.close()
            await transport.close()

        start = _start(log)
        assert start["removed"] is None
        assert start["kept"] == "yes"

    async def test_inference_defaults_disable_telemetry_and_self_update(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.setenv("FAKE_CLI_MODE", "stream")
        log = tmp_path / "cli.jsonl"
        monkeypatch.setenv("FAKE_CLI_LOG", str(log))
        monkeypatch.delenv("DISABLE_TELEMETRY", raising=False)
        monkeypatch.delenv("DISABLE_AUTOUPDATER", raising=False)
        transport = ClaudeCliTransport(timeout=30)

        stream = await transport.send_streaming(
            _provider(_write_cli(tmp_path)), "", _turn()
        )
        try:
            [event async for event in stream]
        finally:
            await stream.close()
            await transport.close()

        env = _start(log)["env"]
        assert env["DISABLE_TELEMETRY"] == "1"
        assert env["DISABLE_AUTOUPDATER"] == "1"

    async def test_shipped_auth_environment_is_preserved(self, monkeypatch, tmp_path):
        """The real shim config keeps its profile and auth scrubbing."""
        import yaml

        monkeypatch.setenv("FAKE_CLI_MODE", "stream")
        log = tmp_path / "cli.jsonl"
        monkeypatch.setenv("FAKE_CLI_LOG", str(log))
        monkeypatch.setenv("ANTHROPIC_API_KEY", "must-not-reach-child")
        monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "must-not-reach-child")
        monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://invalid.example")
        monkeypatch.setenv("ANTHROPIC_MODEL", "must-not-override-model")
        monkeypatch.delenv("DISABLE_TELEMETRY", raising=False)
        monkeypatch.delenv("DISABLE_AUTOUPDATER", raising=False)
        leaf = yaml.safe_load(
            (Path(__file__).resolve().parents[1] / "llm" / "provider.yaml").read_text(
                encoding="utf-8"
            )
        )
        connection = leaf["connection"]
        options = connection["transport_options"]
        provider = _provider(
            _write_cli(tmp_path),
            env=options["env"],
            unset=tuple(options["env_unset"]),
            args=tuple(options["args"]),
        )
        transport = ClaudeCliTransport(timeout=30)

        stream = await transport.send_streaming(provider, "", _turn())
        try:
            [event async for event in stream]
        finally:
            await stream.close()
            await transport.close()

        start = _start(log)
        env = start["env"]
        assert env["DISABLE_TELEMETRY"] == "1"
        assert env["DISABLE_AUTOUPDATER"] == "1"
        assert env["ANTHROPIC_API_KEY"] is None
        assert env["ANTHROPIC_AUTH_TOKEN"] is None
        assert env["ANTHROPIC_MODEL"] is None
        assert env["ANTHROPIC_BASE_URL"].startswith("http://127.0.0.1:")
        assert start["argv"][-2:] == ["--setting-sources", "user"]
        assert env["CLAUDE_CODE_ENTRYPOINT"] == "llm-rosetta"
        assert env["CLAUDE_CONFIG_DIR"].endswith("/claude")
        settings = start["settings"]["env"]
        assert settings["ANTHROPIC_BASE_URL"].startswith("http://127.0.0.1:")

    async def test_inference_disables_only_telemetry_and_self_update(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.setenv("FAKE_CLI_MODE", "stream")
        log = tmp_path / "cli.jsonl"
        monkeypatch.setenv("FAKE_CLI_LOG", str(log))
        monkeypatch.setenv("ANTHROPIC_API_KEY", "must-not-reach-child")
        monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "must-not-reach-child")
        monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://invalid.example")
        monkeypatch.setenv("ANTHROPIC_MODEL", "must-not-override-model")
        monkeypatch.setenv("NONESSENTIAL_TRAFFIC", "caller-value")
        monkeypatch.setenv("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "caller-value")
        monkeypatch.delenv("DISABLE_TELEMETRY", raising=False)
        monkeypatch.delenv("DISABLE_AUTOUPDATER", raising=False)
        provider = _provider(
            _write_cli(tmp_path),
            env={"DISABLE_TELEMETRY": "caller-override"},
            unset=(
                "ANTHROPIC_API_KEY",
                "ANTHROPIC_AUTH_TOKEN",
                "ANTHROPIC_BASE_URL",
                "ANTHROPIC_MODEL",
            ),
        )
        transport = ClaudeCliTransport(timeout=30)

        stream = await transport.send_streaming(provider, "", _turn())
        try:
            [event async for event in stream]
        finally:
            await stream.close()
            await transport.close()

        env = _start(log)["env"]
        assert env["DISABLE_TELEMETRY"] == "caller-override"
        assert env["DISABLE_AUTOUPDATER"] == "1"
        # Broad nonessential-traffic switches are deliberately not forced:
        # they can suppress plugin/model catalogue traffic as well as telemetry.
        assert env["NONESSENTIAL_TRAFFIC"] == "caller-value"
        assert env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] == "caller-value"
        assert env["ANTHROPIC_API_KEY"] is None
        assert env["ANTHROPIC_AUTH_TOKEN"] is None
        # The per-turn relay replaces the inherited upstream URL by design.
        assert env["ANTHROPIC_BASE_URL"].startswith("http://127.0.0.1:")
        assert env["ANTHROPIC_MODEL"] is None

    async def test_telemetry_and_updater_defaults_can_be_overridden(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.setenv("FAKE_CLI_MODE", "stream")
        log = tmp_path / "cli.jsonl"
        monkeypatch.setenv("FAKE_CLI_LOG", str(log))
        provider = _provider(
            _write_cli(tmp_path),
            env={"DISABLE_TELEMETRY": "0", "DISABLE_AUTOUPDATER": "0"},
        )
        transport = ClaudeCliTransport(timeout=30)

        stream = await transport.send_streaming(provider, "", _turn())
        try:
            [event async for event in stream]
        finally:
            await stream.close()
            await transport.close()

        env = _start(log)["env"]
        assert env["DISABLE_TELEMETRY"] == "0"
        assert env["DISABLE_AUTOUPDATER"] == "0"

    async def test_a_missing_cli_names_the_command(self, tmp_path):
        transport = ClaudeCliTransport(timeout=5)
        provider = _provider((str(tmp_path / "does-not-exist"),))

        with pytest.raises(UpstreamConnectionError, match="cannot start"):
            await transport.send_streaming(provider, "", _turn())


class TestTransportOptions:
    """The transport validates its own options; the host only passes them on."""

    def test_no_options_means_the_defaults(self):
        assert parse_options(FakeProvider()) == ClaudeOptions()
        assert ClaudeOptions().max_pending == 8
        assert ClaudeOptions().queue_timeout is None
        assert ClaudeOptions().elastic is True
        assert ClaudeOptions().processes is None

    def test_every_option_is_read(self):
        provider = FakeProvider(
            transport_options={
                "argv": ["claude"],
                "args": ["--setting-sources", "user"],
                "env": {"A": "1"},
                "env_unset": ["ANTHROPIC_API_KEY"],
                "upstream": "https://gw.example",
                "elastic": False,
                "processes": 3,
                "max_pending": 7,
                "global_max_pending": 9,
                "global_processes": 2,
                "queue_timeout": 12.5,
                "fallbacks": ["claude-sonnet-5-5"],
                "system_prompt": "default_system",
            }
        )

        assert parse_options(provider) == ClaudeOptions(
            argv=("claude",),
            args=("--setting-sources", "user"),
            env={"A": "1"},
            env_unset=("ANTHROPIC_API_KEY",),
            upstream="https://gw.example",
            elastic=False,
            processes=3,
            max_pending=7,
            global_max_pending=9,
            global_processes=2,
            queue_timeout=12.5,
            fallbacks=("claude-sonnet-5-5",),
            system_prompt="default_system",
        )

    @pytest.mark.parametrize("bad", ["x", ["argv"], 7])
    def test_non_object_options_are_refused(self, bad):
        with pytest.raises(ClaudeOptionsError, match="must be an object"):
            parse_options(FakeProvider(transport_options=bad))

    def test_an_unknown_option_is_refused(self):
        with pytest.raises(ClaudeOptionsError, match="unknown claude_cli"):
            parse_options(FakeProvider(transport_options={"argvv": ["claude"]}))

    @pytest.mark.parametrize(
        ("key", "bad", "message"),
        [
            ("argv", [], "argv must be a non-empty list"),
            ("argv", ["claude", 7], "argv must be a non-empty list"),
            ("argv", "claude", "argv must be a non-empty list"),
            ("args", "x", "args must be a list"),
            ("args", ["ok", 7], "args must be a list"),
            ("env", "A=1", "env must be a mapping"),
            ("env", ["A=1"], "env must be a mapping"),
            ("env", {"A": 7}, "env must map strings"),
            ("env", {7: "1"}, "env must map strings"),
            ("env_unset", "X", "env_unset must be a list"),
            ("env_unset", ["ok", 7], "env_unset must be a list"),
            ("upstream", "", "upstream must be a non-empty"),
            ("upstream", "   ", "upstream must be a non-empty"),
            ("upstream", 7, "upstream must be a non-empty"),
            ("processes", 0, "processes must be an integer >= 1"),
            ("processes", -1, "processes must be an integer >= 1"),
            ("processes", "2", "processes must be an integer >= 1"),
            ("processes", 1.5, "processes must be an integer >= 1"),
            ("processes", True, "processes must be an integer >= 1"),
            ("max_pending", -1, "max_pending must be an integer >= 0"),
            ("max_pending", "2", "max_pending must be an integer >= 0"),
            ("max_pending", True, "max_pending must be an integer >= 0"),
            ("global_max_pending", -1, "global_max_pending must be an integer >= 0"),
            ("global_max_pending", "2", "global_max_pending must be an integer >= 0"),
            ("global_max_pending", True, "global_max_pending must be an integer >= 0"),
            ("global_processes", -1, "global_processes must be an integer >= 0"),
            ("global_processes", "2", "global_processes must be an integer >= 0"),
            ("global_processes", True, "global_processes must be an integer >= 0"),
            ("queue_timeout", 0, "queue_timeout must be a number > 0"),
            ("queue_timeout", -1, "queue_timeout must be a number > 0"),
            ("queue_timeout", "2", "queue_timeout must be a number > 0"),
            ("queue_timeout", True, "queue_timeout must be a number > 0"),
            ("fallbacks", "claude-sonnet-5-5", "fallbacks must be a list"),
            ("fallbacks", [""], "fallbacks must be a list of non-empty"),
            ("fallbacks", [7], "fallbacks must be a list of non-empty"),
            ("system_prompt", "replace", "system_prompt must be one of"),
            ("system_prompt", "", "system_prompt must be one of"),
            ("system_prompt", 7, "system_prompt must be one of"),
            ("system_prompt", ["system_reminder"], "system_prompt must be one of"),
        ],
    )
    def test_a_malformed_value_is_refused(self, key, bad, message):
        provider = FakeProvider(transport_options={key: bad})

        with pytest.raises(ClaudeOptionsError, match=message):
            parse_options(provider)

    def test_zero_pending_is_an_immediate_refusal_policy(self):
        assert (
            parse_options(
                FakeProvider(transport_options={"max_pending": 0})
            ).max_pending
            == 0
        )
        assert (
            parse_options(
                FakeProvider(transport_options={"global_max_pending": 0})
            ).global_max_pending
            == 0
        )

    async def test_a_bad_option_fails_the_turn_and_frees_the_slot(self):
        transport = ClaudeCliTransport(timeout=5)
        provider = FakeProvider(transport_options={"argv": []})

        for _ in range(2):
            with pytest.raises(UpstreamConnectionError, match="argv must be"):
                await asyncio.wait_for(
                    transport.send_streaming(provider, "", _turn()), timeout=5
                )
        await transport.close()


class TestToolInjection:
    """The client's tool definitions reach the model through the relay."""

    TOOLS = [
        {
            "name": "lookup",
            "description": "Look something up.",
            "input_schema": {"type": "object", "properties": {"q": {"type": "string"}}},
        }
    ]

    def test_the_hosts_tools_and_choice_are_copied_onto_the_cli_body(self) -> None:
        host = _turn()
        host["tools"] = self.TOOLS
        host["tool_choice"] = {"type": "auto"}

        body = make_restorer(host)(TestRestore._cli_body(host))

        assert body["tools"] == self.TOOLS
        assert body["tool_choice"] == {"type": "auto"}

    def test_a_request_without_tools_stays_as_the_cli_sent_it(self) -> None:
        host = _turn()

        body = make_restorer(host)(TestRestore._cli_body(host))

        assert "tools" not in body
        assert "tool_choice" not in body

    def test_a_tool_breakpoint_is_not_forwarded(self) -> None:
        """The host's tool cache marker would collide with the CLI's own.

        The CLI marks ``system`` with a one-hour TTL; the API rejects a
        one-hour block after a five-minute one, and tool blocks come first.
        Measured on 2.1.299: forwarding the marker gave HTTP 400
        ``system.1.cache_control.ttl``.
        """
        host = _turn()
        host["tools"] = [
            {**self.TOOLS[0], "cache_control": {"type": "ephemeral"}},
        ]

        body = make_restorer(host)(TestRestore._cli_body(host))

        assert body["tools"] == self.TOOLS

    def test_tools_reach_the_upstream_even_when_the_history_cannot_be_restored(
        self,
    ) -> None:
        host = _turn()
        host["tools"] = self.TOOLS
        cli_body = TestRestore._cli_body(host)
        cli_body["messages"] = cli_body["messages"][:1]

        body = make_restorer(host)(cli_body)

        assert body["tools"] == self.TOOLS

    async def test_the_upstream_request_carries_the_tools(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FAKE_CLI_MODE", "relay-once")
        monkeypatch.setenv("FAKE_CLI_LOG", str(tmp_path / "cli.jsonl"))
        upstream = FakeUpstream([(200, b'{"ok":true}')])
        url = await upstream.start()
        transport = ClaudeCliTransport(timeout=30)
        turn = _turn()
        turn["tools"] = self.TOOLS
        try:
            stream = await transport.send_streaming(
                _provider(_write_cli(tmp_path), upstream=url), "", turn
            )
            try:
                [event async for event in stream]
            finally:
                await stream.close()
                await transport.close()
        finally:
            await upstream.close()

        body = json.loads(upstream.requests[0]["body"])
        assert body["tools"] == self.TOOLS

    def test_an_error_result_with_a_tool_use_still_yields_the_call(self) -> None:
        """``--max-turns 1`` ends a tool turn with ``error_max_turns``.

        The message the model produced is the answer; the exit status is the
        CLI complaining that it had nothing to execute.  Dropping the turn
        would turn every tool call into a false failure.
        """
        body = _response_body(
            {
                "id": "msg_tool",
                "content": [
                    {
                        "type": "tool_use",
                        "id": "toolu_1",
                        "name": "lookup",
                        "input": {"q": "x"},
                    }
                ],
                "stop_reason": "tool_use",
            },
            {
                "subtype": "error_max_turns",
                "is_error": True,
                "stop_reason": "tool_use",
                "num_turns": 2,
            },
            "claude-test",
        )

        assert body.body is not None
        assert body.body["content"][0]["type"] == "tool_use"
        assert body.body["stop_reason"] == "tool_use"


class TestSystemReminder:
    """``system_reminder`` rides the first user turn, not the system field."""

    def test_a_string_content_keeps_its_text_after_the_reminder(self) -> None:
        body = {"messages": [{"role": "user", "content": "hello"}]}

        result = _with_system_reminder(body, "HOST")

        content = result["messages"][0]["content"]
        assert content == [
            {"type": "text", "text": "<system-reminder>\nHOST\n</system-reminder>"},
            {"type": "text", "text": "hello"},
        ]

    def test_the_injection_lands_on_the_first_user_turn(self) -> None:
        body = {
            "messages": [
                {"role": "assistant", "content": [{"type": "text", "text": "ok"}]},
                {"role": "user", "content": [{"type": "text", "text": "go"}]},
            ]
        }

        result = _with_system_reminder(body, "HOST")

        assert result["messages"][0] == body["messages"][0]
        assert result["messages"][1]["content"][0]["text"].startswith(
            "<system-reminder>"
        )

    def test_a_body_without_a_user_turn_is_unchanged(self) -> None:
        body = {"messages": [{"role": "assistant", "content": "ok"}]}

        assert _with_system_reminder(body, "HOST") is body


class TestThinkingReplay:
    """The CLI drops thinking from a replay; the host's signed blocks go back."""

    @staticmethod
    def _host(blocks: list[dict]) -> dict:
        return {
            "model": "claude-test",
            "messages": [
                {"role": "user", "content": "What is 2+2?"},
                {"role": "assistant", "content": blocks},
                {"role": "user", "content": "And 3+3?"},
            ],
        }

    @staticmethod
    def _cli() -> dict:
        """The body the CLI builds: the assistant turn keeps only its text."""
        return {
            "model": "claude-test",
            "messages": [
                {"role": "user", "content": [{"type": "text", "text": "What is 2+2?"}]},
                {"role": "assistant", "content": [{"type": "text", "text": "4"}]},
                {"role": "user", "content": [{"type": "text", "text": "And 3+3?"}]},
            ],
        }

    def test_a_signed_thinking_block_is_put_back_first(self) -> None:
        host = self._host(
            [
                {"type": "thinking", "thinking": "Easy sum.", "signature": "sig"},
                {"type": "text", "text": "4"},
            ]
        )

        body = make_restorer(host)(self._cli())

        content = body["messages"][1]["content"]
        assert [block["type"] for block in content] == ["thinking", "text"]
        assert content[0]["signature"] == "sig"

    def test_a_signatureless_block_is_left_out(self) -> None:
        host = self._host(
            [
                {"type": "thinking", "thinking": "From another format."},
                {"type": "text", "text": "4"},
            ]
        )

        body = make_restorer(host)(self._cli())

        assert [block["type"] for block in body["messages"][1]["content"]] == ["text"]

    def test_a_redacted_block_is_put_back(self) -> None:
        host = self._host(
            [
                {"type": "redacted_thinking", "data": "b3BhcXVl"},
                {"type": "text", "text": "4"},
            ]
        )

        body = make_restorer(host)(self._cli())

        content = body["messages"][1]["content"]
        assert [block["type"] for block in content] == ["redacted_thinking", "text"]

    def test_a_turn_that_already_has_thinking_is_not_duplicated(self) -> None:
        host = self._host(
            [
                {"type": "thinking", "thinking": "Easy sum.", "signature": "sig"},
                {"type": "text", "text": "4"},
            ]
        )
        cli = self._cli()
        cli["messages"][1]["content"].insert(
            0, {"type": "thinking", "thinking": "Easy sum.", "signature": "sig"}
        )

        body = make_restorer(host)(cli)

        assert [block["type"] for block in body["messages"][1]["content"]] == [
            "thinking",
            "text",
        ]


class TestLaneQuota:
    """The allowance the upstream reported becomes the lane's reading."""

    def test_unified_rate_limit_headers_map_onto_the_acp_shape(self) -> None:
        update = _quota_update(
            {
                "anthropic-ratelimit-unified-status": "allowed",
                "anthropic-ratelimit-unified-5h-utilization": "0.02",
                "anthropic-ratelimit-unified-5h-reset": "1800000000",
                "anthropic-ratelimit-unified-7d-utilization": "0.31",
                "anthropic-ratelimit-unified-7d-reset": "1800600000",
                "anthropic-ratelimit-unified-representative-claim": "five_hour",
            }
        )

        assert update is not None
        limit = update["_meta"]["_claude/rateLimit"]
        assert limit["status"] == "allowed"
        assert limit["rateLimitType"] == "five_hour"
        assert limit["unifiedWindows"]["5h"] == {
            "utilization": 0.02,
            "resetsAt": 1800000000,
        }
        assert limit["unifiedWindows"]["7d"]["utilization"] == 0.31

    def test_headers_without_a_window_are_not_a_reading(self) -> None:
        assert _quota_update({"anthropic-ratelimit-unified-status": "allowed"}) is None


class TestProcessTree:
    """A turn's child is stopped together with anything it started."""

    async def test_windows_walks_the_tree_with_taskkill(self, monkeypatch) -> None:
        calls: list[tuple[Any, ...]] = []

        class Killer:
            async def wait(self) -> int:
                return 0

        async def fake_exec(*args: Any, **kwargs: Any) -> Killer:
            calls.append(args)
            return Killer()

        monkeypatch.setattr(claude_cli, "os", SimpleNamespace(name="nt"))
        monkeypatch.setattr(claude_cli.asyncio, "create_subprocess_exec", fake_exec)

        await _signal_tree(cast(Any, SimpleNamespace(pid=4321)), force=True)

        assert calls == [("taskkill", "/PID", "4321", "/T", "/F")]


class TestCompatFallback:
    """The released-core fallback has the merged contract's shape."""

    def test_attempt_fact_and_abandonment_are_available(self) -> None:
        from llm_rosetta_ext.claude.transport import _compat

        supports_attempt = (
            "upstream_attempt"
            in inspect.signature(_compat.LaneSaturatedError).parameters
        )
        if supports_attempt:
            error = _compat.LaneSaturatedError("full", upstream_attempt="not_started")
            assert error.upstream_attempt == "not_started"
            assert error.as_profile()["upstream_attempt"] == "not_started"
        else:
            error = _compat.LaneSaturatedError("full")
            assert not hasattr(error, "upstream_attempt")
        if _compat.SUPPORTS_LANE_ABANDONED:
            assert issubclass(_compat.LaneAbandonedError, Exception)
        else:
            assert _compat.LaneAbandonedError is None
        if supports_attempt:
            with pytest.raises(ValueError, match="invalid upstream_attempt"):
                _compat.LaneSaturatedError("full", upstream_attempt="perhaps")


class TestPartialContextContracts:
    """A partial native context contract is rejected without channel splits."""

    async def test_one_missing_context_function_disables_host_lending(self):
        import importlib
        import sys
        import llm_rosetta.contracts.transport as contract
        from llm_rosetta_ext.claude.transport import _compat as current

        names = (
            "LaneRequestContext",
            "current_lane_request_context",
            "use_lane_request_context",
        )
        existed = {name: hasattr(contract, name) for name in names}
        saved = {name: getattr(contract, name, None) for name in names}
        for name in names:
            if not existed[name]:
                setattr(contract, name, getattr(current, name))
        transport_package = sys.modules.get("llm_rosetta_ext.claude.transport")
        saved_module = sys.modules.get("llm_rosetta_ext.claude.transport._compat")
        saved_parent = (
            getattr(transport_package, "_compat", None)
            if transport_package is not None
            else None
        )
        try:
            for missing in ("current_lane_request_context", "use_lane_request_context"):
                for name in names:
                    setattr(contract, name, saved[name] or getattr(current, name))
                delattr(contract, missing)
                sys.modules.pop("llm_rosetta_ext.claude.transport._compat", None)
                with pytest.raises(ImportError, match="partial lane request context"):
                    importlib.import_module("llm_rosetta_ext.claude.transport._compat")
                sys.modules.pop("llm_rosetta_ext.claude.transport._compat", None)
                # The surviving native function may still be called by a host;
                # the extension must not read a different channel beside it.
                survivor_name = (
                    "use_lane_request_context"
                    if missing == "current_lane_request_context"
                    else "current_lane_request_context"
                )
                assert hasattr(contract, survivor_name)
        finally:
            for name in names:
                if existed[name]:
                    setattr(contract, name, saved[name])
                elif hasattr(contract, name):
                    delattr(contract, name)
            if saved_module is not None:
                sys.modules["llm_rosetta_ext.claude.transport._compat"] = saved_module
            if transport_package is not None and saved_parent is not None:
                transport_package._compat = saved_parent
            for name in names:
                assert hasattr(contract, name) is existed[name], name

    async def test_transport_handles_absent_context_getter(self, monkeypatch):
        from llm_rosetta_ext.claude.transport import transport as claude_cli

        monkeypatch.setattr(claude_cli, "current_lane_request_context", None)
        transport = claude_cli.ClaudeCliTransport(timeout=30)
        assert transport._request_context() == (None, None, None)


class TestMissingCoreContracts:
    """Missing imports execute the fallback, not just its class shape."""

    async def test_missing_saturation_and_context_use_working_fallbacks(self):
        import importlib
        import sys
        import llm_rosetta.contracts.transport as contract

        names = (
            "LaneSaturatedError",
            "LaneRequestContext",
            "current_lane_request_context",
            "use_lane_request_context",
        )
        saved = {name: getattr(contract, name, None) for name in names}
        transport_package = sys.modules.get("llm_rosetta_ext.claude.transport")
        saved_modules = {
            name: sys.modules.get(f"llm_rosetta_ext.claude.transport.{name}")
            for name in ("_compat", "admission")
        }
        saved_parents = {
            name: (
                getattr(transport_package, name)
                if transport_package is not None and hasattr(transport_package, name)
                else None
            )
            for name in ("_compat", "admission")
        }
        try:
            for name in names:
                if hasattr(contract, name):
                    delattr(contract, name)
            for name in ("_compat", "admission"):
                sys.modules.pop(f"llm_rosetta_ext.claude.transport.{name}", None)
            fallback = importlib.import_module(
                "llm_rosetta_ext.claude.transport._compat"
            )
            legacy = importlib.import_module(
                "llm_rosetta_ext.claude.transport.admission"
            )
            assert fallback.LaneSaturatedError is not saved["LaneSaturatedError"]
            error = fallback.LaneSaturatedError(
                "full", provider="claude", upstream_attempt="unknown"
            )
            assert error.reason == "local_capacity"
            assert error.retry_after_header() == "1"
            assert error.as_profile()["upstream_attempt"] == "unknown"
            context = fallback.LaneRequestContext(
                deadline=123.0, is_disconnected=lambda: True
            )
            with fallback.use_lane_request_context(context):
                assert fallback.current_lane_request_context() is context
            assert fallback.current_lane_request_context() is None

            instance = legacy._Admission()
            permit = await instance.acquire(
                "claude",
                limit=1,
                global_limit=0,
                max_pending=1,
                global_max_pending=1,
                timeout=1,
                deadline=None,
            )
            try:
                with pytest.raises(fallback.LaneSaturatedError) as caught:
                    await instance.acquire(
                        "claude",
                        limit=1,
                        global_limit=0,
                        max_pending=0,
                        global_max_pending=1,
                        timeout=1,
                        deadline=None,
                    )
                assert caught.value.reason == "local_capacity"
                with pytest.raises(fallback.LaneSaturatedError) as timed_out:
                    await instance.acquire(
                        "claude",
                        limit=1,
                        global_limit=0,
                        max_pending=1,
                        global_max_pending=1,
                        timeout=0.01,
                        deadline=None,
                    )
                assert timed_out.value.timed_out is True
                assert instance.snapshot()["providers"]["claude"]["pending"] == 0
            finally:
                permit.release()
        finally:
            for name, value in saved.items():
                if value is not None:
                    setattr(contract, name, value)
            for name, module in saved_modules.items():
                qualified = f"llm_rosetta_ext.claude.transport.{name}"
                if module is None:
                    sys.modules.pop(qualified, None)
                else:
                    sys.modules[qualified] = module
            if transport_package is not None:
                for name, value in saved_parents.items():
                    if value is None:
                        if hasattr(transport_package, name):
                            delattr(transport_package, name)
                    else:
                        setattr(transport_package, name, value)


class TestAdmissionResidualRaces:
    async def test_disconnect_after_grant_returns_the_permit(self):
        from llm_rosetta_ext.claude.transport.admission import _Admission

        admission = _Admission()
        first = await admission.acquire(
            "claude",
            limit=1,
            global_limit=0,
            max_pending=1,
            global_max_pending=1,
            timeout=1,
            deadline=None,
        )
        disconnected = False

        def predicate() -> bool:
            return disconnected

        waiting = asyncio.create_task(
            admission.acquire(
                "claude",
                limit=1,
                global_limit=0,
                max_pending=1,
                global_max_pending=1,
                timeout=1,
                deadline=None,
                is_disconnected=predicate,
            )
        )
        await asyncio.sleep(0)
        disconnected = True
        first.release()
        with pytest.raises((asyncio.CancelledError, Exception)) as caught:
            await waiting
        assert caught.value.__class__.__name__ in {
            "CancelledError",
            "LaneAbandonedError",
        }
        snapshot = admission.snapshot()
        assert snapshot["providers"]["claude"]["active"] == 0
        assert snapshot["providers"]["claude"]["pending"] == 0
        assert snapshot["counters"]["admitted"] == snapshot["counters"]["released"]

    async def test_stop_survives_repeated_cancellation(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FAKE_CLI_MODE", "hang")
        monkeypatch.setenv("FAKE_CLI_LOG", str(tmp_path / "cli.jsonl"))
        transport = ClaudeCliTransport(timeout=30)
        provider = _provider(_write_cli(tmp_path))
        stream = await transport.send_streaming(provider, "", _turn())
        process = stream._cli.process
        closer = asyncio.create_task(stream.close())
        await asyncio.sleep(0.01)
        for _ in range(3):
            closer.cancel()
            await asyncio.sleep(0.01)
        try:
            await closer
        except asyncio.CancelledError:
            pass
        assert process.returncode is not None
        snapshot = transport.capacity_snapshot()
        assert snapshot["providers"]["claude"]["active"] == 0
        assert snapshot["counters"]["released"] == 1
        await transport.close()

    async def test_queue_deadline_uses_elapsed_time(self):
        from llm_rosetta_ext.claude.transport.admission import _Admission

        admission = _Admission()
        first = await admission.acquire(
            "claude",
            limit=1,
            global_limit=0,
            max_pending=2,
            global_max_pending=2,
            timeout=10,
            deadline=None,
        )
        started = time.monotonic()
        with pytest.raises(LaneSaturatedError) as caught:
            await admission.acquire(
                "claude",
                limit=1,
                global_limit=0,
                max_pending=2,
                global_max_pending=2,
                timeout=0.05,
                deadline=None,
                is_disconnected=lambda: False,
            )
        elapsed = time.monotonic() - started
        assert caught.value.timed_out is True
        assert 0.02 <= elapsed < 0.5
        first.release()


class TestExceptionSafeCleanup:
    async def test_post_grant_predicate_error_returns_permit(self):
        from llm_rosetta_ext.claude.transport.admission import _Admission

        admission = _Admission()
        first = await admission.acquire(
            "claude",
            limit=1,
            global_limit=0,
            max_pending=1,
            global_max_pending=1,
            timeout=1,
            deadline=None,
        )
        calls = 0

        def predicate() -> bool:
            nonlocal calls
            calls += 1
            if calls >= 3:
                raise RuntimeError("post-grant predicate failed")
            return False

        waiting = asyncio.create_task(
            admission.acquire(
                "claude",
                limit=1,
                global_limit=0,
                max_pending=1,
                global_max_pending=1,
                timeout=1,
                deadline=None,
                is_disconnected=predicate,
            )
        )
        await asyncio.sleep(0)
        first.release()
        with pytest.raises(RuntimeError, match="post-grant predicate failed"):
            await waiting
        snapshot = admission.snapshot()
        assert snapshot["providers"]["claude"]["active"] == 0
        assert snapshot["providers"]["claude"]["pending"] == 0
        assert snapshot["counters"]["admitted"] == snapshot["counters"]["released"]

    async def test_stop_releases_permit_when_cleanup_raises(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.setenv("FAKE_CLI_MODE", "stream")
        monkeypatch.setenv("FAKE_CLI_LOG", str(tmp_path / "cli.jsonl"))
        transport = ClaudeCliTransport(timeout=30)
        provider = _provider(_write_cli(tmp_path))
        stream = await transport.send_streaming(provider, "", _turn())

        async def broken_close() -> None:
            raise RuntimeError("relay close failed")

        monkeypatch.setattr(stream._cli.relay, "close", broken_close)
        with pytest.raises(RuntimeError, match="relay close failed"):
            await stream.close()
        snapshot = transport.capacity_snapshot()
        assert snapshot["providers"]["claude"]["active"] == 0
        assert snapshot["counters"]["released"] == 1
        await transport.close()


class TestCancellationPrecedence:
    async def test_cancellation_wins_over_cleanup_failure(self, monkeypatch, tmp_path):
        monkeypatch.setenv("FAKE_CLI_MODE", "stream")
        monkeypatch.setenv("FAKE_CLI_LOG", str(tmp_path / "cli.jsonl"))
        transport = ClaudeCliTransport(timeout=30)
        provider = _provider(_write_cli(tmp_path))
        stream = await transport.send_streaming(provider, "", _turn())
        started = asyncio.Event()
        release = asyncio.Event()

        async def broken_close() -> None:
            started.set()
            await release.wait()
            raise RuntimeError("relay close failed")

        monkeypatch.setattr(stream._cli.relay, "close", broken_close)
        closer = asyncio.create_task(stream.close())
        await started.wait()
        closer.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await closer
        snapshot = transport.capacity_snapshot()
        assert snapshot["providers"]["claude"]["active"] == 0
        assert snapshot["counters"]["released"] == 1
        await transport.close()

    async def test_cleanup_failure_propagates_without_cancellation(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.setenv("FAKE_CLI_MODE", "stream")
        monkeypatch.setenv("FAKE_CLI_LOG", str(tmp_path / "cli.jsonl"))
        transport = ClaudeCliTransport(timeout=30)
        provider = _provider(_write_cli(tmp_path))
        stream = await transport.send_streaming(provider, "", _turn())

        async def broken_close() -> None:
            raise RuntimeError("relay close failed")

        monkeypatch.setattr(stream._cli.relay, "close", broken_close)
        with pytest.raises(RuntimeError, match="relay close failed"):
            await stream.close()
        snapshot = transport.capacity_snapshot()
        assert snapshot["providers"]["claude"]["active"] == 0
        assert snapshot["counters"]["released"] == 1
        await transport.close()


class TestLegacyHostAbandonment:
    async def test_old_contract_keeps_cancellation_behavior(self, monkeypatch):
        """Without native abandonment, disconnect retains CancelledError."""
        import importlib
        import sys
        import llm_rosetta.contracts.transport as contract

        if not hasattr(contract, "LaneAbandonedError"):
            pytest.skip("installed core predates LaneAbandonedError")
        saved_error = contract.LaneAbandonedError
        saved_compat = sys.modules.get("llm_rosetta_ext.claude.transport._compat")
        saved_admission = sys.modules.get("llm_rosetta_ext.claude.transport.admission")
        transport_package = sys.modules.get("llm_rosetta_ext.claude.transport")
        saved_parent_compat = getattr(transport_package, "_compat", None)
        saved_parent_admission = getattr(transport_package, "admission", None)
        try:
            del contract.LaneAbandonedError
            sys.modules.pop("llm_rosetta_ext.claude.transport._compat", None)
            sys.modules.pop("llm_rosetta_ext.claude.transport.admission", None)
            partial = importlib.import_module(
                "llm_rosetta_ext.claude.transport._compat"
            )
            legacy = importlib.import_module(
                "llm_rosetta_ext.claude.transport.admission"
            )
            assert partial.SUPPORTS_LANE_ABANDONED is False
            instance = legacy._Admission()
            with pytest.raises(asyncio.CancelledError):
                await instance.acquire(
                    "claude",
                    limit=1,
                    global_limit=0,
                    max_pending=1,
                    global_max_pending=1,
                    timeout=1,
                    deadline=None,
                    is_disconnected=lambda: True,
                )
            counters = instance.snapshot()["counters"]
            assert counters["cancelled"] == 1
            assert counters["abandoned"] == 0
        finally:
            contract.LaneAbandonedError = saved_error
            if saved_compat is not None:
                sys.modules["llm_rosetta_ext.claude.transport._compat"] = saved_compat
            if saved_admission is not None:
                sys.modules["llm_rosetta_ext.claude.transport.admission"] = (
                    saved_admission
                )
            if transport_package is not None:
                if saved_parent_compat is not None:
                    transport_package._compat = saved_parent_compat
                if saved_parent_admission is not None:
                    transport_package.admission = saved_parent_admission


class TestReviewContractEdges:
    def test_missing_abandonment_does_not_replace_native_saturation(self, monkeypatch):
        """A partial core keeps native saturation and host context imports."""
        import importlib
        import sys
        import llm_rosetta.contracts.transport as contract
        from llm_rosetta_ext.claude.transport import _compat

        names = (
            "LaneRequestContext",
            "LaneSaturatedError",
            "current_lane_request_context",
            "use_lane_request_context",
        )
        if not all(hasattr(contract, name) for name in names):
            pytest.skip("installed core lacks the base admission contract")
        saved = {name: getattr(contract, name) for name in names}
        abandoned = getattr(contract, "LaneAbandonedError", None)
        transport_package = sys.modules.get("llm_rosetta_ext.claude.transport")
        saved_parent_compat = getattr(transport_package, "_compat", None)
        try:
            if abandoned is not None:
                delattr(contract, "LaneAbandonedError")
            sys.modules.pop("llm_rosetta_ext.claude.transport._compat", None)
            partial = importlib.import_module(
                "llm_rosetta_ext.claude.transport._compat"
            )
            assert partial.LaneSaturatedError is saved["LaneSaturatedError"]
            assert (
                partial.current_lane_request_context
                is saved["current_lane_request_context"]
            )
            assert partial.SUPPORTS_LANE_ABANDONED is False
            assert partial.LaneAbandonedError is None
        finally:
            for name, value in saved.items():
                setattr(contract, name, value)
            if abandoned is not None:
                contract.LaneAbandonedError = abandoned
            sys.modules["llm_rosetta_ext.claude.transport._compat"] = _compat
            if transport_package is not None and saved_parent_compat is not None:
                transport_package._compat = saved_parent_compat

    async def test_predicate_error_is_not_counted_as_cancellation(
        self, monkeypatch, tmp_path
    ):
        from llm_rosetta_ext.claude.transport.admission import _Admission

        admission = _Admission()

        def broken() -> bool:
            raise RuntimeError("predicate failed")

        with pytest.raises(RuntimeError, match="predicate failed"):
            await admission.acquire(
                "claude",
                limit=1,
                global_limit=0,
                max_pending=1,
                global_max_pending=1,
                timeout=1,
                deadline=None,
                is_disconnected=broken,
            )
        snapshot = admission.snapshot()
        assert snapshot["counters"]["cancelled"] == 0
        assert snapshot["counters"]["abandoned"] == 0


class TestAttemptFactsAndDeadlines:
    async def test_pre_spawn_deadline_is_provably_not_started(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.setenv("FAKE_CLI_MODE", "hang")
        monkeypatch.setenv("FAKE_CLI_LOG", str(tmp_path / "cli.jsonl"))
        transport = ClaudeCliTransport(timeout=30)
        provider = _provider(_write_cli(tmp_path))
        started = time.monotonic() - 1

        with (
            use_lane_request_context(LaneRequestContext(deadline=started)),
            pytest.raises(LaneSaturatedError) as caught,
        ):
            await transport.send_streaming(provider, "", _turn())

        # The lane cannot prove request-wide state after a possible failover.
        if hasattr(caught.value, "upstream_attempt"):
            assert caught.value.upstream_attempt == "unknown"

    async def test_free_slot_after_deadline_is_a_conservative_local_timeout(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.setenv("FAKE_CLI_MODE", "stream")
        monkeypatch.setenv("FAKE_CLI_LOG", str(tmp_path / "cli.jsonl"))
        transport = ClaudeCliTransport(timeout=30)
        provider = _provider(_write_cli(tmp_path))
        deadline = time.monotonic() - 1

        with (
            use_lane_request_context(LaneRequestContext(deadline=deadline)),
            pytest.raises(LaneSaturatedError) as caught,
        ):
            await transport.send_streaming(provider, "", _turn())

        assert caught.value.timed_out is True
        if hasattr(caught.value, "upstream_attempt"):
            assert caught.value.upstream_attempt == "unknown"
        snapshot = transport.capacity_snapshot()
        assert snapshot["providers"]["claude"]["active"] == 0
        assert snapshot["providers"]["claude"]["pending"] == 0

    def test_saturation_rejects_invalid_attempt_fact(self):
        if "upstream_attempt" not in inspect.signature(LaneSaturatedError).parameters:
            pytest.skip("installed core predates upstream_attempt")
        with pytest.raises(ValueError, match="invalid upstream_attempt"):
            LaneSaturatedError("full", upstream_attempt="perhaps")

    async def test_a_held_slot_queues_until_the_request_deadline(self):
        from llm_rosetta_ext.claude.transport.admission import _Admission

        admission = _Admission()
        first = await admission.acquire(
            "claude",
            limit=1,
            global_limit=0,
            max_pending=1,
            global_max_pending=1,
            timeout=10,
            deadline=None,
        )
        started = time.monotonic()
        try:
            with pytest.raises(LaneSaturatedError) as caught:
                await admission.acquire(
                    "claude",
                    limit=1,
                    global_limit=0,
                    max_pending=1,
                    global_max_pending=1,
                    timeout=10,
                    deadline=started + 0.05,
                )
            assert caught.value.timed_out is True
            assert 0.02 <= time.monotonic() - started < 0.5
            snapshot = admission.snapshot()
            assert snapshot["providers"]["claude"]["active"] == 1
            assert snapshot["providers"]["claude"]["pending"] == 0
            assert snapshot["counters"]["timed_out"] == 1
            assert snapshot["counters"]["admitted"] == 1
            assert snapshot["counters"]["released"] == 0
            if hasattr(caught.value, "upstream_attempt"):
                assert caught.value.upstream_attempt == "unknown"
        finally:
            first.release()
        snapshot = admission.snapshot()
        assert snapshot["providers"]["claude"]["active"] == 0
        assert snapshot["counters"]["released"] == 1

    async def test_release_before_deadline_grants_and_after_it_times_out(self):
        from llm_rosetta_ext.claude.transport.admission import _Admission

        async def acquire_pair(admission):
            return await admission.acquire(
                "claude",
                limit=1,
                global_limit=0,
                max_pending=1,
                global_max_pending=1,
                timeout=10,
                deadline=None,
            )

        async def queued(admission, deadline):
            return await admission.acquire(
                "claude",
                limit=1,
                global_limit=0,
                max_pending=1,
                global_max_pending=1,
                timeout=10,
                deadline=deadline,
            )

        # Before expiry, release wins and ownership passes exactly once.
        admission = _Admission()
        first = await acquire_pair(admission)
        waiting = asyncio.create_task(queued(admission, time.monotonic() + 1))
        await asyncio.sleep(0)
        first.release()
        permit = await waiting
        permit.release()
        snapshot = admission.snapshot()
        assert snapshot["counters"]["admitted"] == 2
        assert snapshot["counters"]["released"] == 2
        assert snapshot["global"]["active"] == 0
        assert snapshot["global"]["pending"] == 0

        # After expiry, the waiter has already timed out.  A later release must
        # not strand a second permit or resurrect the abandoned waiter.
        admission = _Admission()
        first = await acquire_pair(admission)
        waiting = asyncio.create_task(queued(admission, time.monotonic() + 0.01))
        await asyncio.sleep(0.03)
        with pytest.raises(LaneSaturatedError) as caught:
            await waiting
        assert caught.value.timed_out is True
        first.release()
        await asyncio.sleep(0)
        snapshot = admission.snapshot()
        assert snapshot["counters"]["admitted"] == 1
        assert snapshot["counters"]["released"] == 1
        assert snapshot["counters"]["timed_out"] == 1
        assert snapshot["global"]["active"] == 0
        assert snapshot["global"]["pending"] == 0

    async def test_grant_racing_timeout_wakeup_has_one_owner(self, monkeypatch):
        from llm_rosetta_ext.claude.transport import admission as admission_module

        admission = admission_module._Admission()
        first = await admission.acquire(
            "claude",
            limit=1,
            global_limit=0,
            max_pending=1,
            global_max_pending=1,
            timeout=10,
            deadline=None,
        )
        original_abandon = admission._abandon
        injected = False
        boundary_waiter = None
        granted_at_boundary = False

        def abandon_at_boundary(waiter):
            nonlocal injected, boundary_waiter, granted_at_boundary
            if not injected:
                injected = True
                boundary_waiter = waiter
                # Release through the real drain at the timeout boundary.  The
                # normal post-wait granted check and _abandon must agree on one
                # owner; no clock or asyncio global is modified.
                first.release()
                granted_at_boundary = waiter.granted
            original_abandon(waiter)

        monkeypatch.setattr(admission, "_abandon", abandon_at_boundary)
        waiting = asyncio.create_task(
            admission.acquire(
                "claude",
                limit=1,
                global_limit=0,
                max_pending=1,
                global_max_pending=1,
                timeout=10,
                deadline=time.monotonic() + 0.01,
            )
        )
        try:
            permit = await asyncio.wait_for(waiting, timeout=2)
        except LaneSaturatedError as exc:
            assert exc.timed_out is True
            permit = None
        assert injected
        assert boundary_waiter is not None
        assert granted_at_boundary, "the injected release must really grant the waiter"
        # The actual instrumented path is a grant followed by timeout cleanup:
        # _abandon returns the newly granted permit before raising saturation.
        assert permit is None
        assert boundary_waiter.released
        snapshot = admission.snapshot()
        assert snapshot["global"]["active"] == 0
        assert snapshot["global"]["pending"] == 0
        assert snapshot["counters"]["admitted"] == 2
        assert snapshot["counters"]["released"] == 2
        assert snapshot["counters"]["timed_out"] == 1

    async def test_a_blocked_spawn_deadline_reaps_the_child_and_releases(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.setenv("FAKE_CLI_MODE", "stream")
        log = tmp_path / "cli.jsonl"
        monkeypatch.setenv("FAKE_CLI_LOG", str(log))
        transport = ClaudeCliTransport(timeout=30)
        provider = _provider(_write_cli(tmp_path))
        real_exec = asyncio.create_subprocess_exec
        spawn_started = asyncio.Event()
        process = None

        async def late_exec(*args, **kwargs):
            nonlocal process
            spawn_started.set()
            try:
                await asyncio.sleep(0.2)
            except asyncio.CancelledError:
                # Model a spawn that finishes despite timeout cancellation.
                # The transport must still reap the returned child.
                pass
            process = await real_exec(*args, **kwargs)
            return process

        monkeypatch.setattr(asyncio, "create_subprocess_exec", late_exec)
        deadline = time.monotonic() + 0.05
        with (
            use_lane_request_context(LaneRequestContext(deadline=deadline)),
            pytest.raises(LaneSaturatedError) as caught,
        ):
            await transport.send_streaming(provider, "", _turn())
        assert spawn_started.is_set()
        assert process is not None, "the late spawn must have returned a child"
        assert process.returncode is not None, "the late child must be reaped"
        assert caught.value.timed_out is True
        if hasattr(caught.value, "upstream_attempt"):
            assert caught.value.upstream_attempt == "unknown"
        snapshot = transport.capacity_snapshot()
        assert snapshot["providers"]["claude"]["active"] == 0
        assert snapshot["providers"]["claude"]["pending"] == 0
        assert snapshot["counters"]["admitted"] == 1
        assert snapshot["counters"]["released"] == 1
        await transport.close()
