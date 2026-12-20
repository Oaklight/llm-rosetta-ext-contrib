"""DigitalOcean Serverless Inference: registration facts and request/response shape."""

from __future__ import annotations

import pytest

from llm_rosetta.api import get_shim

CHAT = "digitalocean--chat_completions"
OPEN_RESPONSES = "digitalocean--open_responses"
MESSAGES = "digitalocean--messages"
EMBEDDING = "digitalocean--embedding"
RERANK = "digitalocean--rerank"


@pytest.fixture()
def _registered(register):
    register("digitalocean")


def test_registers_all_lanes(_registered):
    assert get_shim(CHAT) is not None
    assert get_shim(OPEN_RESPONSES) is not None
    assert get_shim(MESSAGES) is not None
    assert get_shim(EMBEDDING) is not None
    assert get_shim(RERANK) is not None


def test_chat_connection_facts(_registered):
    shim = get_shim(CHAT)
    assert shim.model_type == "llm"
    assert shim.format == "chat_completions"
    assert shim.connection.base_url == "https://inference.do-ai.run/v1"
    assert shim.connection.models_path == "/models"
    assert shim.connection.api_key_env == "MODEL_ACCESS_KEY"
    assert shim.group_label == "DigitalOcean"


def test_reasoning_effort_field(_registered):
    shim = get_shim(CHAT)
    assert shim.reasoning is not None
    assert shim.reasoning.effort_field == "reasoning_effort"


def test_open_responses_lane_facts(_registered):
    shim = get_shim(OPEN_RESPONSES)
    assert shim.model_type == "llm"
    assert shim.format == "open_responses"
    assert shim.connection.base_url == "https://inference.do-ai.run/v1"
    assert shim.connection.models_path == "/models"
    assert shim.connection.api_key_env == "MODEL_ACCESS_KEY"


def test_messages_lane_facts(_registered):
    shim = get_shim(MESSAGES)
    assert shim.model_type == "llm"
    assert shim.format == "messages"
    assert shim.connection.base_url == "https://inference.do-ai.run/v1"
    assert shim.connection.models_path == "/models"
    assert shim.connection.api_key_env == "MODEL_ACCESS_KEY"


def test_messages_lane_reasoning_config(_registered):
    shim = get_shim(MESSAGES)
    assert shim.reasoning is not None
    assert shim.reasoning.effort_field == "output_config.effort"
    assert shim.reasoning.unsigned_blocks == "preserve"


def test_new_lanes_quota_is_in_band(_registered):
    for name in (OPEN_RESPONSES, MESSAGES):
        shim = get_shim(name)
        assert shim.quota is not None
        assert shim.quota.in_band is True
        assert shim.quota.probe == "digitalocean"


def test_embedding_lane_facts(_registered):
    shim = get_shim(EMBEDDING)
    assert shim.model_type == "embeddings"
    assert shim.format == "openai"
    assert shim.connection.base_url == "https://inference.do-ai.run/v1"
    assert shim.connection.default_path == "/embeddings"


def test_rerank_lane_facts(_registered):
    shim = get_shim(RERANK)
    assert shim.model_type == "rerank"
    assert shim.format == "cohere"
    assert shim.connection.default_path == "/rerank"
