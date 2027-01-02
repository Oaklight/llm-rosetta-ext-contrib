"""The synthesized Responses events fold through the real conversion pipeline."""

from __future__ import annotations

import pytest
from llm_rosetta.api import ConversionPipeline

from llm_rosetta_ext.chatgpt_web.transport.wire import (
    WebResponsesTranslator,
    build_conversation_body,
)

SHIM = "chatgpt_web--open_responses"


@pytest.fixture(autouse=True)
def _loaded(register):
    register("chatgpt_web")


def test_web_stream_becomes_a_chat_completions_reply():
    pipeline = ConversionPipeline(
        "chat_completions", "open_responses", target_shim=SHIM
    )
    request = {
        "model": "gpt-5-6-instant",
        "messages": [{"role": "user", "content": "hi"}],
        "stream": True,
    }
    ir_request = pipeline.read_request(request)
    target_body = pipeline.write_request(ir_request)
    assert target_body["model"] == "gpt-5-6-instant"
    web_body, slug, effort = build_conversation_body(target_body)
    assert (slug, effort) == ("gpt-5-6-instant", "")
    assert web_body["messages"][0]["author"]["role"] == "user"
    assert web_body["messages"][0]["content"]["parts"] == ["hi"]

    translator = WebResponsesTranslator(
        slug, response_id="resp_1", item_id="msg_1", created_at=1
    )
    events = translator.start_events()
    events += translator.feed(
        {"p": "/message/content/parts/0", "o": "append", "v": "Hello"}
    )
    events += translator.finish()

    ir_events: list[dict] = []
    processor = pipeline.create_stream_processor(on_ir_event=ir_events.append)
    for event in events:
        processor.process_chunk(event)
    processor.process_chunk(None)

    reply = pipeline.convert_stream_events(
        ir_events, response={"id": "resp_1", "model": slug, "created": 1}
    )
    choice = reply["choices"][0]
    assert choice["message"]["content"] == "Hello"
    assert choice["finish_reason"] == "stop"


def test_failed_web_stream_becomes_a_failed_response():
    pipeline = ConversionPipeline("open_responses", "open_responses", target_shim=SHIM)
    ir_request = pipeline.read_request({"model": "gpt-5-6-instant", "input": "hi"})
    pipeline.write_request(ir_request)

    translator = WebResponsesTranslator("gpt-5-6-instant")
    events = translator.feed({"error": "moderation"})

    processor = pipeline.create_stream_processor(on_ir_event=lambda event: None)
    out: list[dict] = []
    for event in events:
        out.extend(processor.process_chunk(event))
    out.extend(processor.process_chunk(None))

    assert out[-1]["type"] == "response.failed"
    assert out[-1]["response"]["error"]["message"] == "moderation"
    assert any(event["type"] == "error" for event in out)
