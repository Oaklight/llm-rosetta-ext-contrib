"""The opt-in lossy FIM Chat Completions prototype lane.

The lane is separate from the native chat shim: no automatic fallback, fixed
engine path, flattened prompt, empty suffix, no native tools or usage.
"""

from __future__ import annotations

import logging

import pytest
from llm_rosetta.api import get_model_list_transform, get_shim
from llm_rosetta.contracts.quota import resolve_probe
from llm_rosetta.pipeline import ConversionPipeline

from llm_rosetta_ext.github_copilot.fim2chat.llm.transforms import (
    FIM_DEFAULT_MAX_TOKENS,
    FIM_ENGINE_MODEL,
    chat_to_fim,
    fim_to_chat_chunk,
    model_list_transform,
    serialize_messages,
    serialize_tool_prompt,
    validate_prompt_tool_call,
)

CHAT = "github_copilot--chat_completions"
FIM = "github_copilot--fim_chat_completions"


def _fim_request(**overrides):
    body = {
        "model": "some-chat-model",
        "messages": [
            {"role": "system", "content": "Be brief."},
            {"role": "user", "content": "Write subtract."},
        ],
    }
    body.update(overrides)
    return body


class TestTheLaneDeclaration:
    def test_loads_as_a_separate_opt_in_lane_with_fim_connection(self, register):
        register("github_copilot")
        fim = get_shim(FIM)
        assert fim is not None
        assert fim.model_type == "llm"
        assert fim.format == "chat_completions"
        assert fim.connection.base_url == "https://copilot-proxy.githubusercontent.com"
        assert fim.connection.default_path == "/v1/engines/gpt-41-copilot/completions"
        assert fim.connection.stream_required is True
        headers = fim.connection.headers or {}
        assert headers["openai-intent"] == "copilot-ghost"
        # The rest of the vendor fingerprint is inherited, not replaced.
        assert headers["editor-version"] == "vscode/1.104.3"
        assert headers["user-agent"] == "GitHubCopilotChat/0.26.7"
        assert fim.auth is not None and fim.auth.kind == "device"
        assert [probe.id for probe in fim.quota_probes] == ["github_copilot"]
        match = resolve_probe(
            fim.connection.base_url,
            probes=fim.quota_probes,
            probe_id="github_copilot",
        )
        assert match is not None
        assert match.url == "https://api.github.com/copilot_internal/user"

    def test_native_chat_lane_is_separate_and_has_no_fim_fallback(self, register):
        register("github_copilot")
        chat = get_shim(CHAT)
        fim = get_shim(FIM)
        assert chat is not None and fim is not None
        assert chat is not fim
        assert chat.connection.base_url == "https://api.githubcopilot.com"
        assert chat.connection.stream_required is False
        assert (chat.connection.headers or {})["openai-intent"] == "conversation-panel"
        assert chat.connection.transport == "copilot_http"
        assert chat.default_capabilities == ("text", "vision", "tools", "reasoning")
        assert chat.pre_ir_transforms == ()
        assert [repr(t) for t in chat.post_ir_transforms] == [
            "map_thinking_to_budget()"
        ]
        assert [repr(t) for t in chat.response_body_transforms] == [
            "normalize_reasoning_fields()"
        ]
        assert get_model_list_transform(CHAT) is None

    def test_model_list_transform_keeps_only_completion_entries(self, register):
        register("github_copilot")
        hook = get_model_list_transform(FIM)
        assert hook is not None
        ids, renames = hook(
            [
                {"id": "gpt-4.1", "capabilities": {"type": "chat"}},
                {"id": "gpt-41-copilot", "capabilities": {"type": "completion"}},
                {
                    "id": "text-embedding-3-small",
                    "capabilities": {"type": "embeddings"},
                },
            ]
        )
        assert ids == ["gpt-41-copilot"]
        assert renames == {}


class TestTheMessageSerialization:
    def test_flattens_roles_and_tools_with_a_final_assistant_cue(self):
        prompt = serialize_messages(
            [
                {"role": "system", "content": "Be brief."},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "Code?"},
                        {"type": "image_url", "image_url": {"url": "data:..."}},
                    ],
                },
                {
                    "role": "assistant",
                    "content": "Checking",
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {"name": "read", "arguments": '{"p":"a"}'},
                        }
                    ],
                },
                {
                    "role": "tool",
                    "tool_call_id": "call_1",
                    "name": "read",
                    "content": "ok",
                },
            ],
            nonce="n1",
        )
        assert prompt == (
            "<|rosetta:n1:system|>\nBe brief.\n"
            "<|rosetta:n1:user|>\nCode?\n[image omitted: FIM prototype is text-only]\n"
            "<|rosetta:n1:assistant|>\nChecking\n"
            "[tool_call id='call_1' name='read'] {\"p\":\"a\"}\n"
            "<|rosetta:n1:tool|>\n[tool name='read' id='call_1']\nok\n"
            "<|rosetta:n1:assistant|>"
        )

    def test_plain_conversation_is_deterministic(self):
        messages = [
            {"role": "user", "content": "def subtract(a, b):\n    return "},
        ]
        first = serialize_messages(messages, nonce="fixed")
        assert first == (
            "<|rosetta:fixed:user|>\ndef subtract(a, b):\n    return \n"
            "<|rosetta:fixed:assistant|>"
        )
        assert serialize_messages(messages, nonce="fixed") == first
        # Without an explicit nonce each call uses a fresh unpredictable one.
        assert "<|rosetta:" in serialize_messages(messages)

    def test_image_omission_is_explicit_and_logged_without_content(self, caplog):
        url = "data:image/png;base64,AAAA_SECRET_PIXELS"
        with caplog.at_level(logging.WARNING):
            prompt = serialize_messages(
                [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "Describe this."},
                            {"type": "image_url", "image_url": {"url": url}},
                        ],
                    }
                ]
            )
        assert "[image omitted: FIM prototype is text-only]" in prompt
        assert "omitted" in caplog.text.lower()
        assert "AAAA_SECRET_PIXELS" not in caplog.text


class TestTheRequestRewrite:
    def test_maps_parameters_to_fim_and_keeps_suffix_empty(self):
        fim = chat_to_fim(
            _fim_request(
                max_tokens=64,
                temperature=0.2,
                top_p=0.9,
                n=2,
                stop=["\n"],
                stream=False,
            ),
            nonce="n1",
        )
        meta = fim.pop("_rosetta_fim")
        assert fim == {
            "prompt": (
                "<|rosetta:n1:system|>\nBe brief.\n"
                "<|rosetta:n1:user|>\nWrite subtract.\n"
                "<|rosetta:n1:assistant|>"
            ),
            "suffix": "",
            "stream": True,
            "max_tokens": 64,
            "temperature": 0.2,
            "top_p": 0.9,
            "n": 2,
            "stop": ["\n", "<|rosetta:n1:"],
        }
        assert meta["nonce"] == "n1"
        assert meta["engine"] == FIM_ENGINE_MODEL
        assert meta["model"] == "some-chat-model"
        assert meta["tools"] == []
        assert meta["tool_choice"] == {"mode": "auto"}
        assert "model" not in fim
        assert "messages" not in fim

    def test_prefers_max_completion_tokens_and_defaults_max_tokens(self):
        fim = chat_to_fim(_fim_request(max_completion_tokens=32, max_tokens=64))
        assert fim["max_tokens"] == 32
        fim = chat_to_fim(_fim_request())
        assert fim["max_tokens"] == FIM_DEFAULT_MAX_TOKENS
        assert fim["n"] == 1

    def test_drops_tools_and_logs_field_names_without_content(self, caplog):
        with caplog.at_level(logging.WARNING):
            fim = chat_to_fim(
                _fim_request(
                    tools=[
                        {
                            "type": "function",
                            "function": {"name": "secret_tool", "parameters": {}},
                        }
                    ],
                    tool_choice="auto",
                    response_format={"type": "json_object"},
                )
            )
        assert "tools" not in fim
        assert "tool_choice" not in fim
        assert "response_format" not in fim
        assert "secret_tool" not in caplog.text
        assert "tools" in caplog.text and "tool_choice" in caplog.text

    def test_tools_become_prompt_level_json_instructions_not_native_tools(self, caplog):
        tool = {
            "type": "function",
            "function": {
                "name": "get_weather",
                "description": "Get weather",
                "parameters": {
                    "type": "object",
                    "properties": {"city": {"type": "string"}},
                    "required": ["city"],
                    "additionalProperties": False,
                },
            },
        }
        with caplog.at_level(logging.WARNING):
            fim = chat_to_fim(_fim_request(tools=[tool], tool_choice="auto"))
        assert "tools" not in fim
        assert "get_weather" in fim["prompt"]
        assert "tool_call" in fim["prompt"]
        assert "prompt-level text emulation, not a native tool call" in fim["prompt"]
        assert "no native tool_calls" in caplog.text
        assert "tool_choice is enforced by the adapter" in caplog.text
        assert "get_weather" not in caplog.text
        assert fim["_rosetta_fim"]["tool_choice"] == {"mode": "auto"}
        assert fim["_rosetta_fim"]["tools"][0]["name"] == "get_weather"

    def test_is_idempotent_for_a_fim_shaped_body(self):
        body = {"prompt": "p", "suffix": "", "stream": True}
        assert chat_to_fim(body) is body

    def test_pipeline_request_conversion_uses_the_fim_body(self, register):
        register("github_copilot")
        pipeline = ConversionPipeline("messages", "chat_completions", target_shim=FIM)
        converted = pipeline.convert_request(
            {
                "model": "gpt-41-copilot",
                "max_tokens": 24,
                "stream": True,
                "messages": [{"role": "user", "content": "Say hi."}],
            }
        )
        nonce = converted["_rosetta_fim"].pop("nonce")
        assert isinstance(nonce, str) and len(nonce) >= 16
        assert converted["_rosetta_fim"]["engine"] == FIM_ENGINE_MODEL
        assert converted["prompt"] == (
            f"<|rosetta:{nonce}:user|>\nSay hi.\n<|rosetta:{nonce}:assistant|>"
        )
        assert converted["suffix"] == ""
        assert converted["stream"] is True
        assert converted["max_tokens"] == 24
        assert converted["n"] == 1
        assert converted["stop"] == [f"<|rosetta:{nonce}:"]


class TestTheResponseRewrite:
    def test_maps_text_and_finish_chunks_to_chat_chunks(self):
        text = fim_to_chat_chunk(
            {"choices": [{"text": "a - b", "index": 0, "finish_reason": None}]}
        )
        assert text == {
            "id": "chatcmpl-fim",
            "object": "chat.completion.chunk",
            "created": 0,
            "model": FIM_ENGINE_MODEL,
            "choices": [
                {
                    "index": 0,
                    "delta": {"content": "a - b"},
                    "finish_reason": None,
                }
            ],
        }
        finish = fim_to_chat_chunk(
            {"choices": [{"text": "", "index": 0, "finish_reason": "stop"}]}
        )
        assert finish["choices"][0] == {
            "index": 0,
            "delta": {},
            "finish_reason": "stop",
        }
        assert "usage" not in text
        assert "usage" not in finish

    def test_chat_shaped_chunk_passes_through_unchanged(self):
        chat = {
            "id": "c1",
            "object": "chat.completion.chunk",
            "model": "m",
            "choices": [{"index": 0, "delta": {"content": "x"}}],
        }
        assert fim_to_chat_chunk(chat) is chat

    def test_streaming_chat_client_gets_text_and_stop_only(self, register):
        register("github_copilot")
        pipeline = ConversionPipeline(
            "chat_completions", "chat_completions", target_shim=FIM
        )
        pipeline.convert_request(
            {
                "model": "gpt-41-copilot",
                "stream": True,
                "messages": [{"role": "user", "content": "Write subtract."}],
            }
        )
        processor = pipeline.create_stream_processor()
        events = []
        events += processor.process_chunk(
            {"choices": [{"text": "a - b", "index": 0, "finish_reason": None}]}
        )
        events += processor.process_chunk(
            {"choices": [{"text": "", "index": 0, "finish_reason": "stop"}]}
        )
        events += processor.process_chunk(None)
        assert events[0]["id"] == "chatcmpl-fim"
        assert events[0]["model"] == FIM_ENGINE_MODEL
        assert events[0]["choices"][0]["delta"]["content"] == "a - b"
        assert events[-1]["choices"][0]["finish_reason"] == "stop"
        joined = repr(events)
        assert "tool_calls" not in joined
        assert "usage" not in joined

    def test_streaming_messages_client_gets_text(self, register):
        register("github_copilot")
        pipeline = ConversionPipeline("messages", "chat_completions", target_shim=FIM)
        pipeline.convert_request(
            {
                "model": "gpt-41-copilot",
                "max_tokens": 24,
                "stream": True,
                "messages": [{"role": "user", "content": "Write subtract."}],
            }
        )
        processor = pipeline.create_stream_processor()
        events = []
        events += processor.process_chunk(
            {"choices": [{"text": "a - b", "index": 0, "finish_reason": None}]}
        )
        events += processor.process_chunk(
            {"choices": [{"text": "", "index": 0, "finish_reason": "stop"}]}
        )
        events += processor.process_chunk(None)
        types = [e["type"] for e in events]
        assert types[0] == "message_start"
        assert "content_block_delta" in types
        assert types[-1] == "message_stop"
        text = "".join(
            e["delta"]["text"] for e in events if e["type"] == "content_block_delta"
        )
        assert text == "a - b"
        assert not any(
            isinstance(e.get("content_block"), dict)
            and e["content_block"].get("type") == "tool_use"
            for e in events
        )
        assert not any(e.get("type", "").startswith("tool_call") for e in events)

    def test_nonstream_client_folds_the_fim_stream(self, register):
        register("github_copilot")
        pipeline = ConversionPipeline(
            "chat_completions", "chat_completions", target_shim=FIM
        )
        pipeline.convert_request(
            {
                "model": "gpt-41-copilot",
                "messages": [{"role": "user", "content": "Write subtract."}],
            }
        )
        ir_events: list[dict] = []
        processor = pipeline.create_stream_processor(on_ir_event=ir_events.append)
        processor.process_chunk(
            {"choices": [{"text": "a - b", "index": 0, "finish_reason": None}]}
        )
        processor.process_chunk(
            {"choices": [{"text": "", "index": 0, "finish_reason": "stop"}]}
        )
        processor.process_chunk(None)
        folded = pipeline.convert_stream_events(ir_events)
        assert folded["object"] == "chat.completion"
        assert folded["model"] == FIM_ENGINE_MODEL
        assert folded["choices"][0]["message"]["content"] == "a - b"
        assert folded["choices"][0]["finish_reason"] == "stop"
        assert "usage" not in folded


_TOOL = {
    "type": "function",
    "function": {
        "name": "get_weather",
        "description": "Get weather",
        "parameters": {
            "type": "object",
            "properties": {
                "city": {"type": "string", "minLength": 1},
                "unit": {"type": "string", "enum": ["c", "f"]},
                "days": {"type": "integer"},
                "tags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "minItems": 1,
                },
            },
            "required": ["city"],
            "additionalProperties": False,
        },
    },
}


class TestPromptToolEmulationValidator:
    def test_valid_strict_json_and_fenced_json(self):
        result = validate_prompt_tool_call(
            '{"tool_call":{"name":"get_weather","arguments":{"city":"Paris","unit":"c"}}}',
            [_TOOL],
        )
        assert result["valid"] is True
        assert result["strict_json"] is True
        assert result["name"] == "get_weather"
        assert result["arguments"] == {"city": "Paris", "unit": "c"}

        fenced = validate_prompt_tool_call(
            '```json\n{"tool_call":{"name":"get_weather","arguments":{"city":"Paris"}}}\n```',
            [_TOOL],
        )
        assert fenced["valid"] is True
        assert fenced["strict_json"] is False
        assert fenced["extracted_fence"] is True

    def test_prompt_rendering_includes_schema_and_explicit_non_native_language(self):
        rendered = serialize_tool_prompt([_TOOL])
        assert "get_weather" in rendered
        assert "minLength" in rendered
        assert "not a native tool call" in rendered
        assert serialize_tool_prompt([]) == ""

    @pytest.mark.parametrize(
        ("text", "needle"),
        [
            ("Hello there", "invalid JSON"),
            ("", "empty text"),
            ("[]", "top-level"),
            ("```json\nnot json\n```", "invalid JSON"),
            (
                '{"tool_call":{"name":"get_weather","arguments":{"city":"Paris"}},"extra":1}',
                "top-level",
            ),
            ('{"tool_call":{"name":"unknown","arguments":{}}}', "unknown tool"),
            (
                '{"tool_call":{"name":"get_weather","arguments":{}}}',
                "missing required property",
            ),
            (
                '{"tool_call":{"name":"get_weather","arguments":{"city":3}}}',
                "expected string",
            ),
            (
                '{"tool_call":{"name":"get_weather","arguments":{"city":""}}}',
                "expected length >= 1",
            ),
            (
                '{"tool_call":{"name":"get_weather","arguments":{"city":"Paris","unit":"k"}}}',
                "not in enum",
            ),
            (
                '{"tool_call":{"name":"get_weather","arguments":{"city":"Paris","country":"FR"}}}',
                "unexpected properties",
            ),
            (
                '{"tool_call":{"name":"get_weather","arguments":{"city":"Paris","days":true}}}',
                "expected integer",
            ),
            (
                '{"tool_call":{"name":"get_weather","arguments":{"city":"Paris","days":1.5}}}',
                "expected integer",
            ),
            (
                '{"tool_call":{"name":"get_weather","arguments":{"city":"Paris","tags":[]}}}',
                "expected at least 1 items",
            ),
            (
                '{"tool_call":{"name":"get_weather","arguments":{"city":"Paris","tags":[1]}}}',
                "expected string",
            ),
            (
                '{"tool_call":{"name":"get_weather","arguments":[]}}',
                "arguments must be an object",
            ),
            (
                '{"tool_call":{"name":"get_weather","arguments":{"city":"Paris"},"id":"x"}}',
                "exactly name and arguments",
            ),
            ('{"tool_calls":[]}', "non-empty array"),
        ],
    )
    def test_rejects_malformed_or_invalid_calls(self, text, needle):
        result = validate_prompt_tool_call(text, [_TOOL])
        assert result["valid"] is False
        assert needle in result["reason"]

    def test_rejects_when_no_function_tools_exist(self):
        result = validate_prompt_tool_call(
            '{"tool_call":{"name":"get_weather","arguments":{"city":"Paris"}}}',
            [{"type": "custom", "name": "get_weather"}],
        )
        assert result["valid"] is False
        assert "no function tools" in result["reason"]
