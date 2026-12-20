"""DigitalOcean Serverless Inference: registration facts and request/response shape."""

from __future__ import annotations

import pytest

from llm_rosetta.api import get_shim

SHIM = "digitalocean--chat_completions"


@pytest.fixture()
def _registered(register):
    register("digitalocean")


def test_registers_the_chat_lane(_registered):
    shim = get_shim(SHIM)
    assert shim is not None
    assert shim.model_type == "llm"
    assert shim.format == "chat_completions"


def test_connection_facts(_registered):
    shim = get_shim(SHIM)
    assert shim.connection.base_url == "https://inference.do-ai.run/v1"
    assert shim.connection.models_path == "/models"
    assert shim.connection.api_key_env == "MODEL_ACCESS_KEY"
    assert shim.group_label == "DigitalOcean"


def test_reasoning_effort_field(_registered):
    shim = get_shim(SHIM)
    assert shim.reasoning is not None
    assert shim.reasoning.effort_field == "reasoning_effort"
