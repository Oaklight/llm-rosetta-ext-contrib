"""Open Responses <-> ChatGPT web wire translation."""

from __future__ import annotations


import pytest

from llm_rosetta_ext.chatgpt_web.transport.wire import (
    RequestNotSupported,
    WebResponsesTranslator,
    build_conversation_body,
    delta_from_event,
    normalize_model_id,
    parse_sse_payload,
    resolve_model_effort,
)


def test_model_id_normalization_and_effort_resolution():
    assert normalize_model_id("GPT-5.6-Sol") == "gpt-5-6-sol"
    assert normalize_model_id("gpt-6.2-sol") == "gpt-6.2-sol"  # untouched slug

    assert resolve_model_effort("gpt-5-6-instant") == ("gpt-5-6-instant", "")
    assert resolve_model_effort("gpt-5.6-instant") == ("gpt-5-6-instant", "")
    assert resolve_model_effort("gpt-5.6-sol", "high") == (
        "gpt-5-6-thinking",
        "extended",
    )
    assert resolve_model_effort("gpt-5.6-sol", "none") == ("gpt-5-6-instant", "")
    assert resolve_model_effort("gpt-5.6-sol", "minimal") == ("gpt-5-6-instant", "")
    assert resolve_model_effort("gpt-5.6-sol", "medium") == (
        "gpt-5-6-thinking",
        "standard",
    )
    # An operator-supplied slug the table does not know passes through.
    assert resolve_model_effort("gpt-6.2-sol-instant", "none") == (
        "gpt-6.2-sol-instant",
        "",
    )


def test_build_body_maps_instructions_input_and_effort():
    body, slug, effort = build_conversation_body(
        {
            "model": "gpt-5.6-sol",
            "instructions": "be short",
            "reasoning": {"effort": "high"},
            "input": [
                {"role": "user", "content": "hi"},
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "hello"}],
                },
                {"role": "developer", "content": "late rule"},
                {"role": "user", "content": [{"type": "input_text", "text": "next"}]},
            ],
        }
    )
    assert slug == "gpt-5-6-thinking"
    assert effort == "extended"
    assert body["model"] == "gpt-5-6-thinking"
    assert body["effort"] == "extended"
    assert body["action"] == "next"
    assert body["force_use_sse"] is True
    assert body["history_and_training_disabled"] is True
    roles = [m["author"]["role"] for m in body["messages"]]
    assert roles == ["system", "user", "assistant", "system", "user"]
    assert body["messages"][0]["content"]["parts"] == ["be short"]
    assert body["messages"][-1]["content"]["parts"] == ["next"]
    # Effort rides on the latest user message as the web client stores it.
    assert body["messages"][-1]["metadata"]["effort"] == "extended"


def test_build_body_instant_mode_has_no_effort():
    body, slug, effort = build_conversation_body(
        {
            "model": "gpt-5.6-instant",
            "input": "quick question",
            "reasoning": {"effort": "low"},
        }
    )
    assert (slug, effort) == ("gpt-5-6-instant", "")
    assert "effort" not in body
    assert body["messages"][0]["metadata"] == {}


def test_build_body_save_history_flips_the_flag():
    body, _, _ = build_conversation_body(
        {"model": "gpt-5.6", "input": "hi"}, save_history=True
    )
    assert body["history_and_training_disabled"] is False


def test_build_body_refuses_tools_and_empty_requests():
    with pytest.raises(RequestNotSupported):
        build_conversation_body(
            {"model": "gpt-5.6", "input": "hi", "tools": [{"type": "function"}]}
        )
    with pytest.raises(RequestNotSupported):
        build_conversation_body({"model": "gpt-5.6", "input": []})
    with pytest.raises(RequestNotSupported):
        build_conversation_body({"input": "no model"})


def test_delta_extraction_handles_patch_envelopes_and_bare_frames():
    assert (
        delta_from_event({"p": "/message/content/parts/0", "o": "append", "v": "a"})
        == "a"
    )
    assert (
        delta_from_event(
            {
                "o": "patch",
                "v": [{"p": "/message/content/parts/0", "o": "append", "v": "b"}],
            }
        )
        == "b"
    )
    assert delta_from_event({"v": "bare", "o": "append"}) == "bare"
    # A whole-message envelope is returned by message_text, not as a patch.
    envelope = {
        "message": {
            "author": {"role": "assistant"},
            "content": {"content_type": "text", "parts": ["full"]},
        }
    }
    assert delta_from_event(envelope) == ""
    assert parse_sse_payload('data: {"v":"x"}') == {"v": "x"}
    assert parse_sse_payload("data: [DONE]") is None
    assert parse_sse_payload("event: ping") is None


def test_translator_emits_open_responses_event_sequence():
    translator = WebResponsesTranslator(
        "gpt-5-6-instant", response_id="resp_1", item_id="msg_1", created_at=1
    )
    events = translator.start_events()
    events += translator.feed(
        {"p": "/message/content/parts/0", "o": "append", "v": "Hel"}
    )
    events += translator.feed({"o": "append", "v": "lo"})
    events += translator.finish()
    types = [event["type"] for event in events]
    assert types[0] == "response.created"
    assert types[1] == "response.output_item.added"
    assert types[2] == "response.content_part.added"
    deltas = [e["delta"] for e in events if e["type"] == "response.output_text.delta"]
    assert deltas == ["Hel", "lo"]
    assert types[-1] == "response.completed"
    completed = events[-1]["response"]
    assert completed["status"] == "completed"
    assert completed["output"][0]["content"][0]["text"] == "Hello"


def test_translator_turns_a_full_snapshot_into_a_suffix():
    translator = WebResponsesTranslator("m", response_id="resp_1", item_id="msg_1")
    translator.start_events()
    first = translator.feed(
        {
            "message": {
                "author": {"role": "assistant"},
                "content": {"content_type": "text", "parts": ["Hel"]},
            }
        }
    )
    second = translator.feed(
        {
            "message": {
                "author": {"role": "assistant"},
                "content": {"content_type": "text", "parts": ["Hello"]},
            }
        }
    )
    assert [e["delta"] for e in first] == ["Hel"]
    assert [e["delta"] for e in second] == ["lo"]
    assert translator.text == "Hello"


def test_translator_skips_thought_channels_and_user_echoes():
    translator = WebResponsesTranslator("m")
    assert (
        translator.feed(
            {
                "message": {
                    "author": {"role": "assistant"},
                    "content": {"content_type": "thoughts", "parts": ["thinking"]},
                }
            }
        )
        == []
    )
    assert (
        translator.feed(
            {
                "message": {
                    "author": {"role": "user"},
                    "content": {"content_type": "text", "parts": ["hi"]},
                }
            }
        )
        == []
    )


def test_translator_failure_emits_error_and_failed():
    translator = WebResponsesTranslator("m")
    events = translator.feed({"error": "moderation"})
    types = [event["type"] for event in events]
    assert "error" in types
    assert types[-1] == "response.failed"
    assert events[-1]["response"]["error"]["message"] == "moderation"
    assert translator.finish() == []
