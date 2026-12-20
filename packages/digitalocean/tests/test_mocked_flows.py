"""Mocked flows for the shim: discovery, request/response, streaming, tools, errors, quota.

No network.  The shim carries no custom code, so these tests drive the shared
Chat Completions converter with DigitalOcean-shaped payloads and assert the
declarations the shim makes (no model-list transform, no soft-error or
error-class rules, no quota probe).
"""

from __future__ import annotations

import json

import pytest

from llm_rosetta import get_converter_for_provider
from llm_rosetta.api import get_model_list_transform, get_shim

SHIM = "digitalocean--chat_completions"

# Shape of GET /v1/models (OpenAPI ``list_models_response``): object=list, data=[model].
MODELS_PAYLOAD = {
    "object": "list",
    "data": [
        {"id": "llama3.3-70b-instruct", "object": "model", "owned_by": "digitalocean"},
        {"id": "openai-gpt-oss-120b", "object": "model", "owned_by": "openai"},
    ],
}

TOOL = {
    "type": "function",
    "function": {
        "name": "get_weather",
        "description": "Weather by city",
        "parameters": {"type": "object", "properties": {"city": {"type": "string"}}},
    },
}


@pytest.fixture()
def _registered(register):
    register("digitalocean")


@pytest.fixture()
def conv():
    return get_converter_for_provider("chat_completions")


# --- model discovery -------------------------------------------------------


def test_discovery_uses_the_openai_models_listing(_registered):
    shim = get_shim(SHIM)
    assert shim.connection.models_path == "/models"
    # No vendor transform: the default OpenAI ``data[].id`` reading applies.
    assert get_model_list_transform(SHIM) is None
    ids = [m["id"] for m in MODELS_PAYLOAD["data"]]
    assert ids == ["llama3.3-70b-instruct", "openai-gpt-oss-120b"]


# --- request / response ----------------------------------------------------


def test_request_round_trips_reasoning_and_tools(_registered, conv):
    body = {
        "model": "openai-gpt-oss-120b",
        "messages": [{"role": "user", "content": "hi"}],
        "tools": [TOOL],
        "reasoning_effort": "high",
        "max_completion_tokens": 256,
    }
    out, warnings = conv.request_to_provider(conv.request_from_provider(body))
    assert out["model"] == "openai-gpt-oss-120b"
    assert out["reasoning_effort"] == "high"
    assert out["tools"][0]["function"]["name"] == "get_weather"
    assert warnings == []


def test_non_stream_response_with_reasoning_and_tool_call(_registered, conv):
    resp = {
        "id": "c1",
        "object": "chat.completion",
        "model": "m",
        "choices": [
            {
                "index": 0,
                "finish_reason": "tool_calls",
                "message": {
                    "role": "assistant",
                    "content": None,
                    "reasoning_content": "thinking",
                    "tool_calls": [
                        {
                            "id": "t1",
                            "type": "function",
                            "function": {
                                "name": "get_weather",
                                "arguments": json.dumps({"city": "Lisbon"}),
                            },
                        }
                    ],
                },
            }
        ],
        "usage": {"prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7},
    }
    ir = conv.response_from_provider(resp)
    parts = ir["choices"][0]["message"]["content"]
    assert parts[0] == {"type": "reasoning", "reasoning": "thinking"}
    call = parts[1]
    assert (call["tool_call_id"], call["tool_name"]) == ("t1", "get_weather")
    assert call["tool_input"] == {"city": "Lisbon"}
    assert ir["choices"][0]["finish_reason"] == {"reason": "tool_calls"}
    assert ir["usage"]["total_tokens"] == 7


# --- streaming -------------------------------------------------------------


def _chunk(delta, finish=None, **extra):
    return {
        "id": "c",
        "model": "m",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        **extra,
    }


def test_stream_text_reasoning_and_tool_call_events(_registered, conv):
    ctx = conv.create_stream_context()
    chunks = [
        _chunk({"role": "assistant", "reasoning_content": "th"}),
        _chunk({"content": "Hi"}),
        _chunk(
            {
                "tool_calls": [
                    {
                        "index": 0,
                        "id": "t1",
                        "type": "function",
                        "function": {"name": "get_weather", "arguments": '{"city"'},
                    }
                ]
            }
        ),
        _chunk({"tool_calls": [{"index": 0, "function": {"arguments": ':"Lisbon"}'}}]}),
        _chunk(
            {},
            "tool_calls",
            usage={"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3},
        ),
    ]
    events = [e for ch in chunks for e in conv.stream_response_from_provider(ch, ctx)]
    types = [e["type"] for e in events]
    assert types[0] == "stream_start" and types[-1] == "stream_end"
    assert "reasoning_delta" in types and "text_delta" in types
    args = "".join(
        e["arguments_delta"] for e in events if e["type"] == "tool_call_delta"
    )
    assert json.loads(args) == {"city": "Lisbon"}
    start = next(e for e in events if e["type"] == "tool_call_start")
    assert (start["tool_call_id"], start["tool_name"]) == ("t1", "get_weather")
    finish = next(e for e in events if e["type"] == "finish")
    assert finish["finish_reason"] == {"reason": "tool_calls"}
    usage = next(e for e in events if e["type"] == "usage")
    assert usage["usage"]["total_tokens"] == 3


# --- errors ----------------------------------------------------------------


def test_status_mapping_is_left_to_the_gateway_defaults(_registered):
    """The shim declares no soft-error or error-class rule.

    Real HTTP errors (401, 429, 5xx) carry a non-2xx status that the gateway
    maps itself; a vendor rule exists only for a 200-with-error or an
    ambiguous 403, and DigitalOcean documents neither.
    """
    shim = get_shim(SHIM)
    assert shim.soft_error_patterns == ()
    assert shim.error_class_rules == ()


# --- quota -----------------------------------------------------------------


def test_quota_is_unsupported(_registered):
    shim = get_shim(SHIM)
    assert shim.quota is None
    assert shim.quota_probes == ()
