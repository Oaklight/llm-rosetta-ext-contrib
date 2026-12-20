"""Mocked flows for the shims: discovery, request/response, streaming, tools, errors, quota.

No network.  The chat lane carries a model-list transform (the catalogue
mixes chat with non-chat models) and an in-band quota probe; the lanes are
driven with DigitalOcean-shaped payloads captured in the live probe of
2026-12-20.
"""

from __future__ import annotations

import json

import pytest

from llm_rosetta import get_converter_for_provider
from llm_rosetta.api import get_model_list_transform, get_shim
from llm_rosetta.contracts.quota import QuotaProbeError

SHIM = "digitalocean--chat_completions"

# Shape of GET /v1/models (OpenAPI ``list_models_response``): object=list, data=[model].
# Includes the non-chat ids observed live on 2026-12-20.
MODELS_PAYLOAD = {
    "object": "list",
    "data": [
        {"id": "deepseek-v4.1-flash", "object": "model", "owned_by": "digitalocean"},
        {"id": "all-mini-lm-l6-v2", "object": "model", "owned_by": "digitalocean"},
        {"id": "bge-reranker-v2-m3", "object": "model", "owned_by": "digitalocean"},
        {"id": "qwen3-embedding-0.6b", "object": "model", "owned_by": "digitalocean"},
        {"id": "openai-gpt-image-2", "object": "model", "owned_by": "openai"},
        {"id": "router:general", "object": "model", "owned_by": "digitalocean"},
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


# --- model discovery --------------------------------------------------------


def test_discovery_uses_the_openai_models_listing(_registered):
    shim = get_shim(SHIM)
    assert shim.connection.models_path == "/models"


def test_model_list_transform_drops_known_non_chat_ids(_registered):
    transform = get_model_list_transform(SHIM)
    assert transform is not None
    ids, upstream = transform(MODELS_PAYLOAD["data"])
    assert ids == ["deepseek-v4.1-flash", "router:general"]
    assert upstream == {}


# --- request / response ------------------------------------------------------


def test_request_round_trips_reasoning_and_tools(_registered, conv):
    body = {
        "model": "deepseek-v4.1-flash",
        "messages": [{"role": "user", "content": "hi"}],
        "tools": [TOOL],
        "reasoning_effort": "high",
        "max_completion_tokens": 256,
    }
    out, warnings = conv.request_to_provider(conv.request_from_provider(body))
    assert out["model"] == "deepseek-v4.1-flash"
    assert out["reasoning_effort"] == "high"
    assert out["tools"][0]["function"]["name"] == "get_weather"
    assert warnings == []


def test_non_stream_response_with_reasoning_and_tool_call(_registered, conv):
    resp = {
        "id": "c1",
        "object": "chat.completion",
        "model": "deepseek-v4.1-flash",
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
                            "id": "zxe3xe3qc",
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
    assert (call["tool_call_id"], call["tool_name"]) == ("zxe3xe3qc", "get_weather")
    assert call["tool_input"] == {"city": "Lisbon"}
    assert ir["choices"][0]["finish_reason"] == {"reason": "tool_calls"}
    assert ir["usage"]["total_tokens"] == 7


# --- streaming ---------------------------------------------------------------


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
                        "id": "zxe3xe3qc",
                        "type": "function",
                        "function": {"name": "get_weather", "arguments": '{"city"'},
                    }
                ]
            }
        ),
        _chunk({"tool_calls": [{"index": 0, "function": {"arguments": ':"Lisbon"}'}}]}),
        _chunk({}, "tool_calls"),
        # DigitalOcean sends the usage on a final chunk with an empty choices
        # array, after the finish chunk (observed 2026-12-20).
        {
            "id": "c",
            "model": "m",
            "choices": [],
            "usage": {"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3},
        },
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
    assert (start["tool_call_id"], start["tool_name"]) == ("zxe3xe3qc", "get_weather")
    finish = next(e for e in events if e["type"] == "finish")
    assert finish["finish_reason"] == {"reason": "tool_calls"}
    usage = next(e for e in events if e["type"] == "usage")
    assert usage["usage"]["total_tokens"] == 3


# --- errors ------------------------------------------------------------------


def test_status_mapping_is_left_to_the_gateway_defaults(_registered):
    """The shim declares no soft-error or error-class rule.

    Real HTTP errors (401, 403, 404, 429, 5xx) carry a non-2xx status that
    the gateway maps itself.  A vendor rule exists only for a 200-with-error
    or an ambiguous status, and DigitalOcean does neither (verified live
    2026-12-20: 401/403/404 bodies, no 200-with-error observed).
    """
    shim = get_shim(SHIM)
    assert shim.soft_error_patterns == ()
    assert shim.error_class_rules == ()


# --- quota -------------------------------------------------------------------


def test_quota_is_in_band_only(_registered):
    shim = get_shim(SHIM)
    assert shim.quota is not None
    assert shim.quota.in_band is True
    assert shim.quota.probe == "digitalocean"


def test_quota_probe_classifies_429(_registered):
    from llm_rosetta.api import get_shim as _get

    shim = _get(SHIM)
    probe = next(p for p in shim.quota_probes if p.id == "digitalocean")
    signal = probe.inband(429, {"error": {"message": "rate limited"}})
    assert signal is not None
    assert signal.cooldown_seconds == 60
    assert probe.inband(403, {"error": {"message": "tier"}}) is None
    assert probe.inband(401, None) is None
    assert probe.match("https://inference.do-ai.run/v1") == ""
    assert probe.match("https://example.com") is None
    with pytest.raises(QuotaProbeError):
        probe.parse({"whatever": True})


# --- embeddings lane ----------------------------------------------------------


def test_embeddings_lane_registered(_registered):
    shim = get_shim("digitalocean--embedding")
    assert shim.model_type == "embeddings"
    assert shim.format == "openai"
    assert shim.connection.base_url == "https://inference.do-ai.run/v1"
    assert shim.connection.default_path == "/embeddings"


def test_embeddings_model_list_transform(_registered):
    transform = get_model_list_transform("digitalocean--embedding")
    ids, upstream = transform(MODELS_PAYLOAD["data"])
    assert ids == ["all-mini-lm-l6-v2", "qwen3-embedding-0.6b"]
    assert upstream == {}


# --- rerank lane --------------------------------------------------------------


def test_rerank_lane_registered(_registered):
    shim = get_shim("digitalocean--rerank")
    assert shim.model_type == "rerank"
    assert shim.format == "cohere"
    assert shim.connection.default_path == "/rerank"


def test_rerank_model_list_transform(_registered):
    transform = get_model_list_transform("digitalocean--rerank")
    ids, upstream = transform(MODELS_PAYLOAD["data"])
    assert ids == ["bge-reranker-v2-m3"]
    assert upstream == {}

# --- open_responses lane ------------------------------------------------------

OPEN_RESPONSES = "digitalocean--open_responses"
MESSAGES = "digitalocean--messages"


@pytest.fixture()
def responses_conv():
    return get_converter_for_provider("open_responses")


@pytest.fixture()
def messages_conv():
    return get_converter_for_provider("messages")


def test_open_responses_model_list_transform(_registered):
    transform = get_model_list_transform(OPEN_RESPONSES)
    assert transform is not None
    ids, upstream = transform(MODELS_PAYLOAD["data"])
    assert ids == ["deepseek-v4.1-flash", "router:general"]
    assert upstream == {}


def test_messages_model_list_transform(_registered):
    transform = get_model_list_transform(MESSAGES)
    assert transform is not None
    ids, upstream = transform(MODELS_PAYLOAD["data"])
    assert ids == ["deepseek-v4.1-flash", "router:general"]
    assert upstream == {}


def test_open_responses_response_with_reasoning(_registered, responses_conv):
    # Shape observed live 2026-12-20 (deepseek-v4.1-flash).
    resp = {
        "id": "resp_probe",
        "object": "response",
        "status": "completed",
        "model": "deepseek-v4.1-flash",
        "output": [
            {
                "type": "reasoning",
                "id": "rs_1",
                "status": "completed",
                "content": [{"type": "reasoning_text", "text": "17+25=42."}],
            },
            {
                "type": "message",
                "id": "msg_1",
                "role": "assistant",
                "status": "completed",
                "content": [
                    {"type": "output_text", "text": "42", "annotations": []}
                ],
            },
        ],
        "usage": {
            "input_tokens": 43,
            "output_tokens": 20,
            "input_tokens_details": {"cached_tokens": 0},
            "output_tokens_details": {"reasoning_tokens": 17},
            "total_tokens": 63,
        },
    }
    ir = responses_conv.response_from_provider(resp)
    parts = ir["choices"][0]["message"]["content"]
    assert parts[0]["type"] == "reasoning"
    # The responses converter keeps the raw reasoning items in
    # provider_metadata and stringifies them into `reasoning`.
    assert parts[0]["provider_metadata"]["responses_reasoning_content"][0]["text"] == "17+25=42."
    assert parts[1]["type"] == "text"
    assert parts[1]["text"] == "42"


def test_open_responses_function_call_output_round_trip(_registered, responses_conv):
    # The live tool round trip: function_call -> function_call_output.
    resp = {
        "id": "resp_tool",
        "object": "response",
        "status": "completed",
        "model": "mistral-3-14B",
        "output": [
            {
                "type": "function_call",
                "id": "fc_1",
                "call_id": "w8MeE2B4s",
                "name": "get_weather",
                "arguments": json.dumps({"city": "Lisbon"}),
                "status": "completed",
            }
        ],
        "usage": {"input_tokens": 30, "output_tokens": 12, "total_tokens": 42},
    }
    ir = responses_conv.response_from_provider(resp)
    parts = ir["choices"][0]["message"]["content"]
    call = parts[0]
    assert call["tool_name"] == "get_weather"
    assert call["tool_input"] == {"city": "Lisbon"}
    assert ir["choices"][0]["finish_reason"] == {"reason": "tool_calls"}


# --- messages lane ------------------------------------------------------------


def test_messages_response_with_thinking(_registered, messages_conv):
    # Shape observed live 2026-12-20 (deepseek-v4.1-flash); the thinking
    # block carries no signature.
    resp = {
        "id": "chatcmpl-probe",
        "model": "deepseek-v4.1-flash",
        "role": "assistant",
        "type": "message",
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "content": [
            {"type": "thinking", "thinking": "17+25=42."},
            {"type": "text", "text": "42"},
        ],
        "usage": {
            "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": 0,
            "input_tokens": 41,
            "output_tokens": 20,
        },
    }
    ir = messages_conv.response_from_provider(resp)
    parts = ir["choices"][0]["message"]["content"]
    assert parts[0] == {"type": "reasoning", "reasoning": "17+25=42."}
    assert parts[1]["type"] == "text"
    assert parts[1]["text"] == "42"
    assert ir["choices"][0]["finish_reason"] == {"reason": "stop"}


def test_messages_tool_use_response(_registered, messages_conv):
    # Shape observed live 2026-12-20 (mistral-3-14B).
    resp = {
        "id": "chatcmpl-probe",
        "model": "mistral-3-14B",
        "role": "assistant",
        "type": "message",
        "stop_reason": "tool_use",
        "stop_sequence": None,
        "content": [
            {
                "type": "tool_use",
                "id": "yKD2bE0CH",
                "name": "get_weather",
                "input": {"city": "Lisbon"},
            }
        ],
        "usage": {
            "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": 64,
            "input_tokens": 10,
            "output_tokens": 14,
        },
    }
    ir = messages_conv.response_from_provider(resp)
    call = ir["choices"][0]["message"]["content"][0]
    assert (call["tool_call_id"], call["tool_name"]) == ("yKD2bE0CH", "get_weather")
    assert call["tool_input"] == {"city": "Lisbon"}
    assert ir["choices"][0]["finish_reason"] == {"reason": "tool_calls"}
