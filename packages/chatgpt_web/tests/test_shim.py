"""The chatgpt_web shim: what it declares and how it lists models."""

from __future__ import annotations

import pytest
from llm_rosetta.api import get_model_list_transform, get_shim

SHIM = "chatgpt_web--open_responses"


@pytest.fixture(autouse=True)
def _loaded(register):
    register("chatgpt_web")


def test_shim_declares_the_web_lane():
    shim = get_shim(SHIM)
    assert shim is not None
    assert shim.name == SHIM
    assert shim.format == "open_responses"
    assert shim.model_type == "llm"
    assert shim.connection.base_url == "https://chatgpt.com"
    assert shim.connection.transport == "chatgpt_web"
    assert shim.connection.stream_required is True
    assert shim.auth is not None and shim.auth.kind == "web_session"
    assert shim.auth.consumes_key is True
    assert shim.store_default is False


def test_model_list_transform_keeps_selectable_slugs_in_order():
    transform = get_model_list_transform(SHIM)
    assert transform is not None
    entries = [
        {"slug": "gpt-5-6-instant", "title": "Instant"},
        {"slug": "hidden", "is_hidden": True},
        {"slug": "disabled", "enabled": False},
        {"slug": "gpt-5-6-thinking", "title": "Thinking"},
        {"id": "plain"},
        {"slug": "gpt-5-6-instant"},  # duplicate
    ]
    ids, mapping = transform(entries)
    assert ids == ["gpt-5-6-instant", "gpt-5-6-thinking", "plain"]
    assert mapping == {}


def test_transport_registers_under_its_id():
    from llm_rosetta_ext.chatgpt_web.transport import TRANSPORTS

    assert "chatgpt_web" in TRANSPORTS
    assert TRANSPORTS["chatgpt_web"](timeout=5.0).timeout == 5.0
