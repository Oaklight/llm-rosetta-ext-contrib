"""The antigravity_acp transport, driven against a fake agy ACP agent."""

from __future__ import annotations

import asyncio
import json
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from llm_rosetta.contracts.transport import LaneSaturatedError

from llm_rosetta_ext.antigravity.transport import AgyAcpTransport
from llm_rosetta_ext.antigravity.transport.client import AcpConnection
from llm_rosetta_ext.antigravity.transport.mcp import ToolBridge
from llm_rosetta_ext.antigravity.transport.profile import (
    MCP_SERVER_NAME,
    ensure_profile,
    harden_argv,
    neutralise_slash_commands,
    parse_options,
    parse_version,
    version_problem,
)
from llm_rosetta_ext.antigravity.transport.transport import _offered_models

FAKE_AGY = textwrap.dedent(
    r"""
    import json, os, sys, threading, urllib.request

    LOG = os.environ.get("FAKE_AGY_LOG", "")
    VERSION = os.environ.get("FAKE_AGY_VERSION", "1.6.2")
    LOCK = threading.Lock()
    SESSIONS = {}

    def note(kind, **fields):
        if not LOG:
            return
        with open(LOG, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"kind": kind, **fields}) + "\n")

    def send(message):
        with LOCK:
            sys.stdout.write(json.dumps(message) + "\n")
            sys.stdout.flush()

    note("boot", argv=sys.argv[1:], home=os.environ.get("HOME"),
         xdg=os.environ.get("XDG_CONFIG_HOME"),
         ssh=bool(os.environ.get("SSH_CONNECTION")),
         file_token=os.environ.get("AGY_CLI_FORCE_FILE_TOKEN_STORAGE"))

    def reply(rpc_id, result):
        send({"jsonrpc": "2.0", "id": rpc_id, "result": result})

    def update(session_id, payload):
        send({"jsonrpc": "2.0", "method": "session/update",
              "params": {"sessionId": session_id, "update": payload}})

    def run_prompt(rpc_id, params):
        session_id = params.get("sessionId")
        text = "\n".join(
            str(block.get("text") or "")
            for block in params.get("prompt") or []
            if isinstance(block, dict)
        )
        note("prompt", session_id=session_id, text=text)
        if "USE_TOOL" in text:
            url = SESSIONS.get(session_id, {}).get("mcp_url")
            body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                               "params": {"name": "echo", "arguments": {"text": "hi"}}}).encode()
            request = urllib.request.Request(url, data=body,
                                             headers={"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(request, timeout=30) as response:
                    answer = json.loads(response.read().decode())
                result_text = answer["result"]["content"][0]["text"]
            except Exception as exc:
                result_text = f"mcp-error:{exc}"
            update(session_id, {"sessionUpdate": "agent_message_chunk",
                                "content": {"type": "text", "text": f"got:{result_text}"}})
        elif "NATIVE_TOOL" in text:
            update(session_id, {"sessionUpdate": "tool_call", "toolCallId": "tc1",
                                "name": "run_command", "rawInput": {"command": "ls"}})
        else:
            update(session_id, {"sessionUpdate": "agent_message_chunk",
                                "content": {"type": "text", "text": "OK"}})
        reply(rpc_id, {"stopReason": "end_turn"})

    def handle(message):
        method = message.get("method")
        rpc_id = message.get("id")
        params = message.get("params") or {}
        if rpc_id is None:
            return
        if method == "initialize":
            reply(rpc_id, {
                "protocolVersion": 1,
                "agentInfo": {"name": "agy", "version": VERSION},
                "agentCapabilities": {"sessionCapabilities": {"resume": True}},
            })
        elif method == "session/new":
            sid = f"sess-{len(SESSIONS) + 1}"
            servers = params.get("mcpServers") or []
            SESSIONS[sid] = {"mcp_url": servers[0]["url"] if servers else None}
            note("session_new", mcpServers=servers, meta=params.get("_meta"))
            reply(rpc_id, {
                "sessionId": sid,
                "configOptions": [{
                    "id": "model", "category": "model", "currentValue": "model-a",
                    "options": [{"value": "model-a"}, {"value": "model-b"}],
                }],
                "models": {
                    "availableModels": [{"modelId": "model-a"}, {"modelId": "model-b"}],
                    "currentModelId": "model-a",
                },
            })
        elif method in ("session/set_config_option", "session/set_model"):
            note("set_model", method=method, params=params)
            reply(rpc_id, {"configOptions": [{
                "id": "model", "category": "model",
                "currentValue": params.get("value") or params.get("modelId"),
                "options": [{"value": "model-a"}, {"value": "model-b"}],
            }]})
        elif method == "session/prompt":
            threading.Thread(target=run_prompt, args=(rpc_id, params), daemon=True).start()
        elif method == "session/close":
            reply(rpc_id, {})
        else:
            send({"jsonrpc": "2.0", "id": rpc_id,
                  "error": {"code": -32601, "message": "method not found"}})

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            continue
        handle(message)
    """
)


def _provider(tmp_path: Path, **options: Any) -> SimpleNamespace:
    home = tmp_path / "home"
    raw = {
        "argv": [sys.executable, str(tmp_path / "agy.py")],
        "home": str(home),
        "env": {"FAKE_AGY_LOG": str(tmp_path / "agy.log")},
    }
    raw.update(options)
    return SimpleNamespace(
        config_name="antigravity-test",
        base_url="http://agy.local",
        timeout=15.0,
        keyless=True,
        transport="antigravity_acp",
        transport_options=raw,
        acp_env={"AGY_CLI_DISABLE_AUTO_UPDATE": "true"},
        acp_env_unset=(),
        acp_state_dir=str(home),
        acp_argv=None,
        acp_processes=1,
        acp_max_sessions=None,
        acp_session_ttl=None,
        auth_exchange=None,
        auth_context=None,
        acp_conversation_id=None,
    )


def _write_fake(tmp_path: Path) -> None:
    (tmp_path / "agy.py").write_text(FAKE_AGY, encoding="utf-8")


def _log(tmp_path: Path) -> list[dict[str, Any]]:
    path = tmp_path / "agy.log"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def _body(
    prompt: str, *, tools: list[dict[str, Any]] | None = None, **extra: Any
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": "model-a",
        "system": "be brief",
        "prompt": [{"type": "text", "text": prompt}],
        "tools": tools or [],
        "tool_results": [],
    }
    body.update(extra)
    return body


def test_a_turn_reports_stage_timings(tmp_path: Path) -> None:
    _write_fake(tmp_path)
    provider = _provider(tmp_path)
    transport = AgyAcpTransport(timeout=15.0)

    async def run() -> tuple[Any, dict[str, Any]]:
        try:
            response = await transport.send(provider, "", _body("hello"))
            stream = await transport.send_streaming(
                provider, "", _body("hello again", stream=True)
            )
            async with stream:
                chunks = [chunk async for chunk in stream]
            return response, stream.lane_profile(), chunks
        finally:
            await transport.close()

    response, profile, chunks = asyncio.run(run())
    timing = response.meta["antigravity_acp_timing"]
    assert timing["total_ms"] >= 0
    assert "first_event_ms" in timing
    assert "session_new_ms" in timing
    assert "spawn_ms" in timing
    assert "model_switch_ms" in timing
    local_timing = profile["antigravity_acp_timing"]
    assert local_timing["total_ms"] >= 0
    assert any(chunk.get("type") == "text" for chunk in chunks)


def test_admission_options_default_and_validate(tmp_path: Path) -> None:
    _write_fake(tmp_path)
    provider = _provider(tmp_path)
    options = parse_options(provider)
    assert options["elastic"] is True
    assert options["processes"] is None
    assert options["max_pending"] == 8
    assert options["global_max_pending"] == 64
    assert options["global_processes"] == 0
    assert options["queue_timeout"] is None

    tuned = _provider(
        tmp_path,
        elastic=False,
        processes=2,
        max_pending=1,
        global_max_pending=4,
        global_processes=3,
        queue_timeout=2.5,
    )
    options = parse_options(tuned)
    assert options["elastic"] is False
    assert options["processes"] == 2
    assert options["max_pending"] == 1
    assert options["global_max_pending"] == 4
    assert options["global_processes"] == 3
    assert options["queue_timeout"] == 2.5

    with pytest.raises(Exception, match="elastic"):
        parse_options(_provider(tmp_path, elastic="yes"))
    with pytest.raises(Exception, match="processes"):
        parse_options(_provider(tmp_path, processes=0))
    with pytest.raises(Exception, match="queue_timeout"):
        parse_options(_provider(tmp_path, queue_timeout=-1))


def test_a_saturated_lane_refuses_before_starting_a_turn(tmp_path: Path) -> None:
    _write_fake(tmp_path)
    provider = _provider(
        tmp_path,
        processes=1,
        max_pending=0,
        elastic=False,
    )
    transport = AgyAcpTransport(timeout=15.0)

    async def run() -> None:
        first = await transport.send_streaming(provider, "", _body("one"))
        try:
            with pytest.raises(LaneSaturatedError) as raised:
                await transport.send_streaming(provider, "", _body("two"))
            assert raised.value.reason == "local_capacity"
            assert raised.value.scope == "provider"
            assert raised.value.limit == 1
            assert raised.value.active == 1
        finally:
            await first.close()
        after = await transport.send(provider, "", _body("three"))
        assert after.status_code == 200
        snapshot = transport.capacity_snapshot()
        assert snapshot["counters"]["admitted"] >= 2
        assert snapshot["counters"]["rejected"] >= 1
        assert "total_ms" in snapshot["stages"]
        await transport.close()

    asyncio.run(run())


def test_a_turn_runs_the_default_agent_and_returns_text(tmp_path: Path) -> None:
    _write_fake(tmp_path)
    provider = _provider(tmp_path)
    transport = AgyAcpTransport(timeout=15.0)

    async def run() -> Any:
        try:
            return await transport.send(provider, "", _body("hello"))
        finally:
            await transport.close()

    response = asyncio.run(run())
    assert response.status_code == 200
    updates = response.body["updates"]
    assert [u["type"] for u in updates] == ["session_start", "text", "stop"]
    assert updates[1]["text"] == "OK"
    assert response.body["model"] == "model-a"

    boot = _log(tmp_path)[0]
    argv = boot["argv"]
    assert "--process-per-session" in argv
    assert "--dangerously-skip-permissions=false" in argv
    assert "--disable-telemetry" in argv
    assert "--include-default-customizations=false" in argv
    assert "--agent" not in argv
    assert argv[argv.index("--gemini-dir") + 1] == str(tmp_path / "home")
    assert "--acp" not in argv
    home = tmp_path / "home"
    assert boot["home"] == str(home)
    assert boot["xdg"] == str(home / ".config")
    assert boot["ssh"] is True
    assert boot["file_token"] == "1"

    settings = json.loads((home / "antigravity-cli" / "settings.json").read_text())
    assert settings["toolPermission"] == "strict"
    assert "mcp(*)" in settings["permissions"]["allow"]
    assert (home / "config" / "hooks.json").exists()
    assert (home / "workspace" / "AGENTS.md").exists()


def test_model_listing_reads_the_session_surface(tmp_path: Path) -> None:
    _write_fake(tmp_path)
    provider = _provider(tmp_path)
    transport = AgyAcpTransport(timeout=15.0)

    async def run() -> Any:
        try:
            return await transport.list_models(provider, "/v1/models", timeout=10.0)
        finally:
            await transport.close()

    response = asyncio.run(run())
    assert response.status_code == 200
    assert [item["id"] for item in response.body["data"]] == ["model-a", "model-b"]


def test_tool_call_suspends_and_resumes_on_the_next_request(tmp_path: Path) -> None:
    _write_fake(tmp_path)
    provider = _provider(tmp_path)
    transport = AgyAcpTransport(timeout=15.0)
    tools = [
        {
            "name": "echo",
            "description": "echo text",
            "parameters": {
                "type": "object",
                "properties": {"text": {"type": "string"}},
            },
        }
    ]

    async def run() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        try:
            first = await transport.send(provider, "", _body("USE_TOOL", tools=tools))
            assert first.status_code == 200
            call = next(u for u in first.body["updates"] if u["type"] == "tool_call")
            assert call["name"] == "echo"
            second_body = _body("USE_TOOL", tools=tools)
            second_body["prompt"] = [
                {"type": "text", "text": "[User]\nUSE_TOOL"},
                {"type": "text", "text": "[Tool result]\ntool-output"},
            ]
            second_body["tool_results"] = [
                {
                    "tool_call_id": call["tool_call_id"],
                    "result": "tool-output",
                    "is_error": False,
                }
            ]
            second = await transport.send(provider, "", second_body)
            return first.body["updates"], second.body["updates"]
        finally:
            await transport.close()

    first_updates, second_updates = asyncio.run(run())
    assert any(
        u["type"] == "stop" and u["stop_reason"] == "tool_calls" for u in first_updates
    )
    assert any(
        u["type"] == "text" and "tool-output" in u["text"] for u in second_updates
    )

    session_new = next(e for e in _log(tmp_path) if e["kind"] == "session_new")
    assert session_new["mcpServers"][0]["name"] == MCP_SERVER_NAME
    meta = session_new["meta"]["antigravity"]
    assert "run_command" in meta["disabledTools"]
    assert meta["eagerMcpServers"] == [MCP_SERVER_NAME]


def test_a_built_in_tool_frame_aborts_the_turn(tmp_path: Path) -> None:
    _write_fake(tmp_path)
    provider = _provider(tmp_path)
    transport = AgyAcpTransport(timeout=15.0)

    async def run() -> Any:
        try:
            return await transport.send(provider, "", _body("NATIVE_TOOL"))
        finally:
            await transport.close()

    response = asyncio.run(run())
    assert response.status_code == 502
    assert b"run_command" in response.raw_content


def test_an_old_agy_version_is_refused(tmp_path: Path) -> None:
    _write_fake(tmp_path)
    provider = _provider(
        tmp_path,
        env={"FAKE_AGY_LOG": str(tmp_path / "agy.log"), "FAKE_AGY_VERSION": "1.5.29"},
    )
    transport = AgyAcpTransport(timeout=15.0)

    async def run() -> Any:
        try:
            return await transport.send(provider, "", _body("hello"))
        finally:
            await transport.close()

    response = asyncio.run(run())
    assert response.status_code == 503
    assert b"1.6.0" in response.raw_content


def test_an_unknown_transport_option_is_refused(tmp_path: Path) -> None:
    provider = _provider(tmp_path, bogus=True)
    with pytest.raises(Exception, match="unknown antigravity transport option"):
        parse_options(provider)


def test_profile_and_command_flags() -> None:
    argv = harden_argv(
        ("agy", "acp", "--agent", "other", "--dangerously-skip-permissions=true"),
        (),
        "/home/u/lane",
    )
    assert "--agent" not in argv
    assert "other" not in argv
    assert "--dangerously-skip-permissions=false" in argv
    assert "--dangerously-skip-permissions=true" not in argv
    assert "--process-per-session" in argv
    assert "--disable-telemetry" in argv
    assert argv[argv.index("--gemini-dir") + 1] == "/home/u/lane"


def test_profile_files_are_written(tmp_path: Path) -> None:
    home = tmp_path / "home"
    workspace = home / "workspace"
    ensure_profile(str(home), str(workspace))
    settings = json.loads((home / "antigravity-cli" / "settings.json").read_text())
    assert settings["toolPermission"] == "strict"
    hooks = json.loads((home / "config" / "hooks.json").read_text())
    assert "PreToolUse" in hooks["gateway-client-tools"]
    assert not (home / "config" / "agents").exists()
    assert "llm_rosetta_tools" in (workspace / "AGENTS.md").read_text()


def test_version_and_slash_helpers() -> None:
    assert parse_version("agy version 1.6.4") == (1, 6, 4)
    assert version_problem("1.5.29") is not None
    assert version_problem("1.6.2") is None
    assert neutralise_slash_commands("/compact now") == "/\u200bcompact now"
    assert neutralise_slash_commands("see /usr/bin/agy") == "see /usr/bin/agy"


def test_offered_models_merges_both_surfaces() -> None:
    result = {
        "configOptions": [{"id": "model", "options": [{"value": "a"}]}],
        "models": {"availableModels": [{"modelId": "a"}, {"modelId": "b"}]},
    }
    assert _offered_models(result) == ["a", "b"]


def test_bridge_permission_accepts_declared_mcp_tools_only() -> None:
    bridge = ToolBridge([{"name": "echo", "parameters": {"type": "object"}}])
    assert bridge.may_allow({"name": "echo"})
    assert bridge.may_allow({"name": f"mcp_{MCP_SERVER_NAME}_echo"})
    assert bridge.may_allow(
        {
            "name": "call_mcp_tool",
            "rawInput": {"ServerName": MCP_SERVER_NAME, "ToolName": "echo"},
        }
    )
    assert not bridge.may_allow({"name": "run_command"})
    assert not bridge.may_allow(
        {
            "name": "call_mcp_tool",
            "rawInput": {"ServerName": MCP_SERVER_NAME, "ToolName": "other"},
        }
    )


def test_client_round_trip_against_a_fake_agent(tmp_path: Path) -> None:
    _write_fake(tmp_path)

    async def run() -> dict[str, Any]:
        conn = AcpConnection(
            [sys.executable, str(tmp_path / "agy.py")],
            cwd=str(tmp_path),
            env={"FAKE_AGY_LOG": str(tmp_path / "agy.log")},
            on_update=lambda _sid, _update: None,
            on_request=lambda _method, _params: None,  # type: ignore[arg-type]
            client_info={"name": "test", "version": "0"},
        )
        await conn.start()
        try:
            await conn.initialize()
            return conn.agent_info
        finally:
            await conn.close()

    info = asyncio.run(run())
    assert info["version"] == "1.6.2"
