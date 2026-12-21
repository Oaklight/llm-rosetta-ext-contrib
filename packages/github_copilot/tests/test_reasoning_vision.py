"""Reasoning and vision support for the native Copilot chat lane."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

import pytest
import yaml
from llm_rosetta.api import get_shim
from llm_rosetta.pipeline import ConversionPipeline

from llm_rosetta_ext.github_copilot.chat.llm.transforms import (
    map_thinking_to_budget,
    normalize_reasoning_fields,
)
from llm_rosetta_ext.github_copilot.transport import (
    TRANSPORTS,
    CopilotHTTPTransport,
)
from llm_rosetta_ext.github_copilot.transport import transport as transport_module

CHAT = "github_copilot--chat_completions"
ROOT = Path(__file__).resolve().parents[1]

_IMAGE_URL = "data:image/png;base64,AAAA"


class _Provider:
    extra_headers = {
        "openai-intent": "conversation-panel",
        "copilot-integration-id": "vscode-chat",
        "editor-version": "vscode/1.104.3",
        "user-agent": "GitHubCopilotChat/0.26.7",
    }
    timeout = None
    session_header = "x-session-id"

    def auth_headers(self):
        return {"authorization": "Bearer super-secret-token"}

    def session_headers(self):
        return {"x-session-id": "session-1"}

    def request_headers(self):
        return {"x-request-id": "fresh-request-id"}


class _FakeResponse:
    def __init__(self, lines: list[bytes], error: Exception | None = None):
        self._lines = lines
        self._error = error
        self.closed = False

    def __iter__(self):
        for line in self._lines:
            yield line
        if self._error is not None:
            raise self._error

    def close(self) -> None:
        self.closed = True


def _collect(stream):
    async def collect():
        async with stream:
            return [chunk async for chunk in stream]

    return asyncio.run(collect())


def _sse(*objects: dict) -> list[bytes]:
    lines = []
    for obj in objects:
        lines.append(f"data: {json.dumps(obj)}\n".encode())
    lines.append(b"data: [DONE]\n")
    return lines


# ---------------------------------------------------------------------------
# Manifest / registration
# ---------------------------------------------------------------------------


class TestTheNativeLaneDeclaration:
    def test_chat_leaf_declares_vision_reasoning_and_transport(self, register):
        register("github_copilot")
        shim = get_shim(CHAT)
        assert shim is not None
        assert shim.default_capabilities == (
            "text",
            "vision",
            "tools",
            "reasoning",
        )
        assert shim.connection.transport == "copilot_http"
        assert shim.reasoning is not None
        assert shim.reasoning.effort_field == "reasoning_effort"
        assert shim.reasoning.effort_range == ("low", "max")
        assert shim.reasoning.thinking_modes == {
            "enabled": "enabled",
            "auto": "adaptive",
        }
        assert [repr(t) for t in shim.post_ir_transforms] == [
            "map_thinking_to_budget()"
        ]
        assert [repr(t) for t in shim.response_body_transforms] == [
            "normalize_reasoning_fields()"
        ]

    def test_factory_and_manifest_list_both_transports(self):
        assert set(TRANSPORTS) == {"fim_bridge", "copilot_http"}
        instance = TRANSPORTS["copilot_http"](timeout=12.5)
        assert isinstance(instance, CopilotHTTPTransport)
        assert instance.timeout == 12.5
        plugin = yaml.safe_load((ROOT / "plugin.yaml").read_text(encoding="utf-8"))
        assert plugin["provides"]["transports"] == ["fim_bridge", "copilot_http"]


# ---------------------------------------------------------------------------
# Request/response body transforms
# ---------------------------------------------------------------------------


class TestReasoningTransforms:
    @pytest.mark.parametrize(
        "source_key",
        ["reasoning_text", "reasoning_content", "reasoning"],
    )
    def test_response_alias_is_normalized_on_message_and_delta(self, source_key):
        body = {
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": "pong",
                        source_key: "step",
                    },
                    "delta": {"content": "delta", source_key: "step delta"},
                }
            ]
        }
        out = normalize_reasoning_fields(body)
        choice = out["choices"][0]
        assert choice["message"]["reasoning_content"] == "step"
        assert choice["delta"]["reasoning_content"] == "step delta"

    def test_reasoning_text_wins_and_empty_alias_does_not_hide_content(self):
        body = {
            "choices": [
                {
                    "message": {
                        "reasoning_text": "first",
                        "reasoning_content": "second",
                        "reasoning": "third",
                    }
                },
                {
                    "message": {
                        "reasoning_text": "",
                        "reasoning_content": "kept",
                    }
                },
                {"delta": {"reasoning_text": "", "reasoning": "also kept"}},
            ]
        }
        out = normalize_reasoning_fields(body)
        assert out["choices"][0]["message"]["reasoning_content"] == "first"
        assert out["choices"][1]["message"]["reasoning_content"] == "kept"
        assert out["choices"][2]["delta"]["reasoning_content"] == "also kept"

    def test_transform_is_a_noop_without_reasoning_or_on_malformed_body(self):
        no_reasoning = {"choices": [{"message": {"content": "hi"}}]}
        assert normalize_reasoning_fields(no_reasoning) is no_reasoning
        assert normalize_reasoning_fields({"choices": "nope"}) == {
            "choices": "nope"
        }
        assert normalize_reasoning_fields({"choices": [None, {"message": 1}]}) == {
            "choices": [None, {"message": 1}]
        }

    def test_thinking_budget_becomes_scalar_and_thinking_is_removed(self):
        body = {"model": "claude-haiku-4.5", "thinking": {"budget_tokens": 2048}}
        out = map_thinking_to_budget(body)
        assert out["thinking_budget"] == 2048
        assert "thinking" not in out

    @pytest.mark.parametrize(
        "thinking",
        [{"type": "adaptive"}, {"budget_tokens": 0}, {"budget_tokens": True}],
    )
    def test_thinking_without_usable_budget_is_dropped_with_warning(
        self, thinking, caplog
    ):
        body = {"model": "m", "thinking": dict(thinking)}
        with caplog.at_level(logging.WARNING):
            out = map_thinking_to_budget(body)
        assert "thinking" not in out
        assert "thinking_budget" not in out
        assert "dropped thinking object" in caplog.text

    def test_transform_is_a_noop_without_thinking(self):
        body = {"model": "m", "reasoning_effort": "high"}
        assert map_thinking_to_budget(body) is body
        assert map_thinking_to_budget({"thinking": "not a dict"}) == {
            "thinking": "not a dict"
        }


# ---------------------------------------------------------------------------
# Pipeline: reasoning effort, thinking budget, response and vision
# ---------------------------------------------------------------------------


class TestPipelineReasoningAndVision:
    @pytest.mark.parametrize(
        ("requested", "wire"),
        [
            (None, None),
            ("minimal", "low"),
            ("low", "low"),
            ("medium", "medium"),
            ("high", "high"),
            ("xhigh", "xhigh"),
            ("max", "max"),
        ],
    )
    def test_reasoning_effort_preserves_the_copilot_range(self, register, requested, wire):
        register("github_copilot")
        body = {
            "model": "gpt-5.6-luna",
            "messages": [{"role": "user", "content": "hi"}],
        }
        if requested is not None:
            body["reasoning_effort"] = requested
        out = ConversionPipeline(
            "chat_completions", "chat_completions", target_shim=CHAT
        ).convert_request(body)
        assert out.get("reasoning_effort") == wire

    def test_anthropic_thinking_budget_maps_to_copilot_thinking_budget(self, register):
        register("github_copilot")
        out = ConversionPipeline(
            "messages", "chat_completions", target_shim=CHAT
        ).convert_request(
            {
                "model": "claude-haiku-4.5",
                "max_tokens": 4096,
                "thinking": {"type": "enabled", "budget_tokens": 2048},
                "messages": [{"role": "user", "content": "hi"}],
            }
        )
        assert out["thinking_budget"] == 2048
        assert "thinking" not in out

    def test_adaptive_thinking_without_budget_is_dropped_and_logged(
        self, register, caplog
    ):
        register("github_copilot")
        with caplog.at_level(logging.WARNING):
            out = ConversionPipeline(
                "messages", "chat_completions", target_shim=CHAT
            ).convert_request(
                {
                    "model": "claude-haiku-4.5",
                    "max_tokens": 4096,
                    "thinking": {"type": "adaptive"},
                    "messages": [{"role": "user", "content": "hi"}],
                }
            )
        assert "thinking" not in out
        assert "thinking_budget" not in out
        assert "dropped thinking object" in caplog.text

    def test_reasoning_text_response_reaches_chat_client_as_reasoning_content(
        self, register
    ):
        register("github_copilot")
        pipeline = ConversionPipeline(
            "chat_completions", "chat_completions", target_shim=CHAT
        )
        pipeline.convert_request(
            {"model": "gpt-5.6-luna", "messages": [{"role": "user", "content": "hi"}]}
        )
        response = pipeline.convert_response(
            {
                "id": "c1",
                "object": "chat.completion",
                "model": "gpt-5.6-luna",
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": "pong",
                            "reasoning_text": "plan",
                        },
                        "finish_reason": "stop",
                    }
                ],
            }
        )
        message = response["choices"][0]["message"]
        assert message["reasoning_content"] == "plan"
        assert message["content"] == "pong"

    def test_reasoning_text_response_reaches_messages_client_as_thinking_block(
        self, register
    ):
        register("github_copilot")
        pipeline = ConversionPipeline(
            "messages", "chat_completions", target_shim=CHAT
        )
        pipeline.convert_request(
            {
                "model": "gpt-5.6-luna",
                "max_tokens": 64,
                "messages": [{"role": "user", "content": "hi"}],
            }
        )
        response = pipeline.convert_response(
            {
                "id": "c1",
                "object": "chat.completion",
                "model": "gpt-5.6-luna",
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": "pong",
                            "reasoning_text": "plan",
                        },
                        "finish_reason": "stop",
                    }
                ],
            }
        )
        blocks = response["content"]
        assert blocks[0]["type"] == "thinking"
        assert blocks[0]["thinking"] == "plan"
        assert any(
            block.get("type") == "text" and block.get("text") == "pong"
            for block in blocks
        )

    def test_streaming_reasoning_delta_is_normalized(self, register):
        register("github_copilot")
        pipeline = ConversionPipeline(
            "chat_completions", "chat_completions", target_shim=CHAT
        )
        pipeline.convert_request(
            {
                "model": "gpt-5.6-luna",
                "stream": True,
                "messages": [{"role": "user", "content": "hi"}],
            }
        )
        processor = pipeline.create_stream_processor()
        events = []
        events += processor.process_chunk(
            {
                "id": "c1",
                "object": "chat.completion.chunk",
                "model": "gpt-5.6-luna",
                "choices": [
                    {
                        "index": 0,
                        "delta": {"role": "assistant", "reasoning_text": "plan"},
                        "finish_reason": None,
                    }
                ],
            }
        )
        events += processor.process_chunk(
            {
                "id": "c1",
                "object": "chat.completion.chunk",
                "model": "gpt-5.6-luna",
                "choices": [
                    {
                        "index": 0,
                        "delta": {"content": "pong"},
                        "finish_reason": "stop",
                    }
                ],
            }
        )
        events += processor.process_chunk(None)
        reasoning = "".join(
            event.get("choices", [{}])[0].get("delta", {}).get("reasoning_content", "")
            for event in events
            if event.get("choices")
        )
        text = "".join(
            event.get("choices", [{}])[0].get("delta", {}).get("content", "")
            for event in events
            if event.get("choices")
        )
        assert reasoning == "plan"
        assert text == "pong"

    def test_image_part_survives_messages_to_copilot_request(self, register):
        register("github_copilot")
        out = ConversionPipeline(
            "messages", "chat_completions", target_shim=CHAT
        ).convert_request(
            {
                "model": "gpt-4.1",
                "max_tokens": 16,
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "What colour?"},
                            {
                                "type": "image",
                                "source": {
                                    "type": "base64",
                                    "media_type": "image/png",
                                    "data": "AAAA",
                                },
                            },
                        ],
                    }
                ],
            }
        )
        parts = out["messages"][0]["content"]
        assert parts[0]["type"] == "text"
        assert parts[1]["type"] == "image_url"
        assert parts[1]["image_url"]["url"] == _IMAGE_URL

    def test_image_part_survives_chat_to_copilot_request(self, register):
        register("github_copilot")
        out = ConversionPipeline(
            "chat_completions", "chat_completions", target_shim=CHAT
        ).convert_request(
            {
                "model": "gpt-4.1",
                "max_tokens": 16,
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "What colour?"},
                            {
                                "type": "image_url",
                                "image_url": {"url": _IMAGE_URL, "detail": "low"},
                            },
                        ],
                    }
                ],
            }
        )
        image = out["messages"][0]["content"][1]
        assert image["type"] == "image_url"
        assert image["image_url"]["url"] == _IMAGE_URL


# ---------------------------------------------------------------------------
# Transport headers and streaming
# ---------------------------------------------------------------------------


class TestCopilotHTTPTransport:
    def _chat_body(self):
        return {
            "model": "gpt-4.1",
            "messages": [{"role": "user", "content": "hi"}],
        }

    def _image_body(self):
        return {
            "model": "gpt-4.1",
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "What colour?"},
                        {
                            "type": "image_url",
                            "image_url": {"url": _IMAGE_URL},
                        },
                    ],
                }
            ],
        }

    def _run_send(
        self, monkeypatch, body, response=(200, "application/json", b'{"choices":[]}')
    ):
        seen = {}

        def fake_post(url, request_body, headers, timeout):
            seen.update(
                url=url, body=request_body, headers=headers, timeout=timeout
            )
            return response

        monkeypatch.setattr(transport_module, "_chat_post_sync", fake_post)
        transport = CopilotHTTPTransport(timeout=12.0)
        result = asyncio.run(
            transport.send(
                _Provider(),
                "https://api.githubcopilot.com/chat/completions",
                body,
                extra_headers={"user-agent": "curl/8.0", "x-request-id": "client"},
            )
        )
        return result, seen

    def test_user_turn_has_no_vision_header_and_keeps_static_headers(self, monkeypatch):
        result, seen = self._run_send(monkeypatch, self._chat_body())
        headers = seen["headers"]
        assert result.status_code == 200
        assert result.body == {"choices": []}
        assert headers["X-Initiator"] == "user"
        assert "Copilot-Vision-Request" not in headers
        # Static fingerprint wins over a forwarded client user-agent.
        assert headers["user-agent"] == "GitHubCopilotChat/0.26.7"
        assert headers["authorization"] == "Bearer super-secret-token"
        assert headers["x-request-id"] == "fresh-request-id"
        assert headers["x-session-id"] == "session-1"
        assert headers["content-type"] == "application/json"
        assert seen["timeout"] == 12.0
        assert seen["body"] == self._chat_body()

    def test_image_turn_sets_vision_header(self, monkeypatch):
        _, seen = self._run_send(monkeypatch, self._image_body())
        headers = seen["headers"]
        assert headers["Copilot-Vision-Request"] == "true"
        assert headers["X-Initiator"] == "user"

    def test_last_message_role_decides_initiator(self, monkeypatch):
        body = {
            "model": "gpt-4.1",
            "messages": [
                {"role": "user", "content": "hi"},
                {"role": "assistant", "content": "hello"},
                {"role": "user", "content": "again"},
            ],
        }
        _, seen = self._run_send(monkeypatch, body)
        assert seen["headers"]["X-Initiator"] == "user"

        assistant_last = {
            "model": "gpt-4.1",
            "messages": [
                {"role": "user", "content": "hi"},
                {"role": "assistant", "content": "hello"},
            ],
        }
        _, seen = self._run_send(monkeypatch, assistant_last)
        assert seen["headers"]["X-Initiator"] == "agent"

        tool_last = {
            "model": "gpt-4.1",
            "messages": [
                {"role": "user", "content": "hi"},
                {"role": "tool", "tool_call_id": "call_1", "content": "ok"},
            ],
        }
        _, seen = self._run_send(monkeypatch, tool_last)
        assert seen["headers"]["X-Initiator"] == "agent"

    def test_error_status_scrubs_the_bearer_token(self, monkeypatch):
        result, _ = self._run_send(
            monkeypatch,
            self._chat_body(),
            response=(
                401,
                "application/json",
                b'{"message":"bad super-secret-token"}',
            ),
        )
        assert result.status_code == 401
        assert result.body is None
        assert "super-secret-token" not in result.error_text
        assert "<redacted>" in result.error_text

    def test_request_helpers_handle_odd_shapes(self):
        assert transport_module.request_has_image({}) is False
        assert transport_module.request_has_image({"messages": "bad"}) is False
        assert (
            transport_module.request_has_image(
                {"messages": [{"role": "user", "content": [{"type": ["bad"]}]}]}
            )
            is False
        )
        assert (
            transport_module.request_has_image(
                {"messages": [{"role": "user", "content": [{"type": "input_image"}]}]}
            )
            is True
        )
        assert transport_module.request_initiator({"messages": []}) == "user"
        assert transport_module.request_initiator({"messages": [{"role": "system"}]}) == "user"

    def test_streaming_parses_sse_and_adds_dynamic_headers(self, monkeypatch):
        seen = {}
        response = _FakeResponse(
            [
                b": keep-alive\n",
                b'data: {"id":"c1","choices":[{"index":0,"delta":{"reasoning_text":"plan"}}]}\n',
                b"data: not-json\n",
                b'data: {"id":"c1","choices":[{"index":0,"delta":{"content":"pong"},"finish_reason":"stop"}]}\n',
                b"data: [DONE]\n",
            ]
        )

        def fake_open(url, body, headers, timeout):
            seen.update(url=url, body=body, headers=headers, timeout=timeout)
            return 200, "text/event-stream", response, b""

        monkeypatch.setattr(transport_module, "_open_stream_sync", fake_open)
        transport = CopilotHTTPTransport(timeout=15.0)
        body = self._image_body()
        stream = asyncio.run(
            transport.send_streaming(
                _Provider(),
                "https://api.githubcopilot.com/chat/completions",
                body,
            )
        )
        assert stream.is_error is False
        assert stream.status_code == 200
        chunks = _collect(stream)
        assert [c["choices"][0]["delta"] for c in chunks] == [
            {"reasoning_text": "plan"},
            {"content": "pong"},
        ]
        assert seen["headers"]["Copilot-Vision-Request"] == "true"
        assert seen["headers"]["X-Initiator"] == "user"
        assert seen["timeout"] == 15.0

    def test_streaming_error_returns_status_and_scrubs_secret(self, monkeypatch):
        monkeypatch.setattr(
            transport_module,
            "_open_stream_sync",
            lambda url, body, headers, timeout: (
                401,
                "application/json",
                None,
                b'{"message":"rejected super-secret-token"}',
            ),
        )
        stream = asyncio.run(
            CopilotHTTPTransport().send_streaming(
                _Provider(),
                "https://api.githubcopilot.com/chat/completions",
                self._chat_body(),
            )
        )
        assert stream.is_error is True
        assert stream.status_code == 401
        error_text = asyncio.run(stream.read_error())
        assert "rejected" in error_text
        assert "super-secret-token" not in error_text
        assert "<redacted>" in error_text

    def test_streaming_read_timeout_raises_transport_timeout(self, monkeypatch):
        response = _FakeResponse([], error=TimeoutError("read timed out"))
        monkeypatch.setattr(
            transport_module,
            "_open_stream_sync",
            lambda url, body, headers, timeout: (
                200,
                "text/event-stream",
                response,
                b"",
            ),
        )
        stream = asyncio.run(
            CopilotHTTPTransport().send_streaming(
                _Provider(),
                "https://api.githubcopilot.com/chat/completions",
                self._chat_body(),
            )
        )
        with pytest.raises(transport_module.UpstreamTimeoutError):
            _collect(stream)

    def test_list_models_and_probe_use_the_lane_credential(self, monkeypatch):
        seen = []

        def fake_get(url, headers, timeout):
            seen.append((url, {k.lower(): v for k, v in headers.items()}))
            return 200, b'{"data":[{"id":"gpt-4.1"},{"id":"gpt-4o"}]}'

        monkeypatch.setattr(transport_module, "_get_sync", fake_get)
        result = asyncio.run(
            CopilotHTTPTransport().list_models(
                _Provider(), "https://api.githubcopilot.com/models"
            )
        )
        assert result.status_code == 200
        assert [m["id"] for m in result.body["data"]] == ["gpt-4.1", "gpt-4o"]
        url, headers = seen[0]
        assert url == "https://api.githubcopilot.com/models"
        assert headers["authorization"] == "Bearer super-secret-token"
        assert headers["accept"] == "application/json"
        assert "content-type" not in headers
        assert "x-initiator" not in headers

        probe = asyncio.run(CopilotHTTPTransport().probe_provider(_Provider()))
        assert probe["ok"] is True
        assert probe["transport"] == "copilot_http"
        assert probe["models"] == 2
