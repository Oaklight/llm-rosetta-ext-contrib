"""The embeddings and decision lanes: loading, filtering and conversion."""

from __future__ import annotations

import pytest
from llm_rosetta.api import get_model_list_transform, get_shim
from llm_rosetta.pipeline import (
    DecisionConversionPipeline,
    EmbeddingConversionPipeline,
)

EMBEDDING = "github_copilot--embedding"
SYSTEMONE = "github_copilot--systemone"
OPENAI_DECISIONS = "github_copilot--openai_decisions"

#: Entries mirror the live ``/models`` response shape (2026-12-19): the
#: capability kind is under ``capabilities.type``; the served paths are in
#: ``supported_endpoints``.
_CATALOG = [
    {
        "id": "gpt-4.1",
        "capabilities": {"type": "chat"},
        "supported_endpoints": ["/chat/completions", "/responses"],
    },
    {
        "id": "text-embedding-3-small",
        "capabilities": {"type": "embeddings"},
        "supported_endpoints": [],
    },
    {
        "id": "text-embedding-3-small-inference",
        "capabilities": {"type": "embeddings"},
        "supported_endpoints": [],
    },
    {
        "id": "gpt-6-luna-decisions",
        "capabilities": {"type": "decisions"},
        "supported_endpoints": ["/v1/decisions"],
    },
    {
        "id": "microsoft-decision-1-1",
        "capabilities": {"type": "decisions"},
        "supported_endpoints": ["/v1/systemone"],
    },
]


def test_the_three_new_lanes_load_with_inherited_vendor_settings(register):
    register("github_copilot")

    embedding = get_shim(EMBEDDING)
    assert embedding is not None
    assert embedding.model_type == "embeddings"
    assert embedding.format == "openai"
    assert embedding.connection.base_url == "https://api.githubcopilot.com"
    assert embedding.connection.models_path == "https://api.githubcopilot.com/models"
    assert embedding.connection.api_key_env == "GITHUB_COPILOT_TOKEN"
    assert embedding.connection.default_path == "/embeddings"
    assert embedding.auth is not None and embedding.auth.kind == "device"
    assert [probe.id for probe in embedding.quota_probes] == ["github_copilot"]

    systemone = get_shim(SYSTEMONE)
    assert systemone is not None
    assert systemone.model_type == "decisions"
    assert systemone.format == "systemone"
    assert systemone.connection.base_url == "https://api.githubcopilot.com"
    assert systemone.connection.default_path == "/v1/systemone"
    assert systemone.auth is not None and systemone.auth.kind == "device"

    decisions = get_shim(OPENAI_DECISIONS)
    assert decisions is not None
    assert decisions.model_type == "decisions"
    assert decisions.format == "openai_decisions"
    assert decisions.connection.base_url == "https://api.githubcopilot.com"
    assert decisions.connection.default_path == "/v1/decisions"
    assert decisions.auth is not None and decisions.auth.kind == "device"


def test_the_catalog_lists_are_sliced_by_capability_and_endpoint(register):
    register("github_copilot")
    assert get_model_list_transform("github_copilot--chat_completions") is None

    embedding = get_model_list_transform(EMBEDDING)
    assert embedding is not None
    ids, renames = embedding(_CATALOG)
    assert ids == ["text-embedding-3-small", "text-embedding-3-small-inference"]
    assert renames == {}

    systemone = get_model_list_transform(SYSTEMONE)
    assert systemone is not None
    ids, renames = systemone(_CATALOG)
    assert ids == ["microsoft-decision-1-1"]
    assert renames == {}

    decisions = get_model_list_transform(OPENAI_DECISIONS)
    assert decisions is not None
    ids, renames = decisions(_CATALOG)
    assert ids == ["gpt-6-luna-decisions"]
    assert renames == {}


def test_embedding_pipeline_normalizes_string_input_and_live_response_shape():
    pipeline = EmbeddingConversionPipeline("openai", "openai")

    request = pipeline.convert_request(
        {
            "model": "text-embedding-3-small",
            "input": "hello world",
            "dimensions": 64,
        }
    )
    # The Copilot endpoint refused a string input; the converter sends a list.
    assert request["input"] == ["hello world"]
    assert request["model"] == "text-embedding-3-small"
    assert request["dimensions"] == 64

    # Live response carried only data and usage (no top-level object/model).
    response = pipeline.convert_response(
        {
            "data": [{"index": 0, "embedding": [0.01] * 64}],
            "usage": {"prompt_tokens": 2, "total_tokens": 2},
        },
        model="text-embedding-3-small",
    )
    assert response["object"] == "list"
    assert response["data"][0]["object"] == "embedding"
    assert response["data"][0]["index"] == 0
    assert len(response["data"][0]["embedding"]) == 64
    assert response["usage"] == {"prompt_tokens": 2, "total_tokens": 2}


def test_openai_decisions_pipeline_matches_the_live_wire_shape():
    pipeline = DecisionConversionPipeline("openai_decisions", "openai_decisions")
    request = pipeline.convert_request(
        {
            "model": "gpt-6-luna-decisions",
            "input": "I was charged twice for my order.",
            "questions": [
                {
                    "type": "predicate",
                    "name": "urgent",
                    "instructions": "Is this urgent?",
                },
                {
                    "type": "choice",
                    "name": "dept",
                    "instructions": "Which department?",
                    "choices": [
                        {"value": "billing", "description": "Payments"},
                        {"value": "technical", "description": "Bugs"},
                    ],
                },
            ],
        }
    )
    assert request["model"] == "gpt-6-luna-decisions"
    assert request["questions"][0]["type"] == "predicate"
    assert request["questions"][1]["choices"][0]["value"] == "billing"

    response = pipeline.convert_response(
        {
            "model": "gpt-6-luna",
            "answers": [
                {"type": "predicate", "name": "urgent", "probability": 0.42},
                {
                    "type": "choice",
                    "name": "dept",
                    "choice": "billing",
                    "probabilities": [
                        {"value": "billing", "probability": 1.0},
                        {"value": "technical", "probability": 0.0},
                    ],
                    "confidence": 1.0,
                },
            ],
            "usage": {"input_tokens": 264, "total_tokens": 264},
        }
    )
    assert response["model"] == "gpt-6-luna"
    assert response["answers"][0]["probability"] == pytest.approx(0.42)
    assert response["answers"][1]["choice"] == "billing"
    assert response["usage"] == {"input_tokens": 264}


def test_embedding_pipeline_preserves_batch_order_and_usage():
    pipeline = EmbeddingConversionPipeline("openai", "openai")
    request = pipeline.convert_request(
        {"model": "text-embedding-3-small", "input": ["hello world", " hello world "]}
    )
    assert request["input"] == ["hello world", " hello world "]
    assert "dimensions" not in request

    response = pipeline.convert_response(
        {
            "data": [
                {"index": 0, "embedding": [0.1, 0.2]},
                {"index": 1, "embedding": [0.3, 0.4]},
            ],
            "usage": {"prompt_tokens": 5, "total_tokens": 5},
        },
        model="text-embedding-3-small",
    )
    assert [d["index"] for d in response["data"]] == [0, 1]
    assert [d["embedding"] for d in response["data"]] == [[0.1, 0.2], [0.3, 0.4]]
    assert response["usage"] == {"prompt_tokens": 5, "total_tokens": 5}


def test_openai_decisions_score_wire_shape_and_live_usage():
    pipeline = DecisionConversionPipeline("openai_decisions", "openai_decisions")
    response = pipeline.convert_response(
        {
            "model": "gpt-6-luna",
            "answers": [
                {"type": "predicate", "name": "urgent", "probability": 0.88},
                {
                    "type": "choice",
                    "name": "dept",
                    "choice": "billing",
                    "probabilities": [
                        {"value": "billing", "probability": 1.0},
                        {"value": "technical", "probability": 0.0},
                    ],
                    "confidence": 1.0,
                },
                {
                    "type": "score",
                    "name": "severity",
                    "score": 1.28,
                    "probabilities": [
                        {"value": 0, "label": "Low", "probability": 0.0},
                        {"value": 1, "label": "Medium", "probability": 0.72},
                        {"value": 2, "label": "High", "probability": 0.28},
                    ],
                    "confidence": 0.58,
                },
            ],
            "usage": {"input_tokens": 384, "output_tokens": 0, "total_tokens": 384},
        }
    )
    answers = {a["name"]: a for a in response["answers"]}
    assert answers["severity"]["type"] == "score"
    assert answers["severity"]["score"] == pytest.approx(1.28)
    assert [p["label"] for p in answers["severity"]["probabilities"]] == [
        "Low",
        "Medium",
        "High",
    ]
    assert answers["severity"]["confidence"] == pytest.approx(0.58)
    # Core's OpenAI Decisions converter keeps input/output tokens, not total_tokens.
    assert response["usage"] == {"input_tokens": 384, "output_tokens": 0}


def test_systemone_score_wire_shape_and_live_usage():
    pipeline = DecisionConversionPipeline("systemone", "systemone")
    response = pipeline.convert_response(
        {
            "model": "microsoft-decision-1.1",
            "answers": {
                "urgent": {"type": "noul", "noul": 0.9623655267674986},
                "dept": {
                    "type": "choice",
                    "choice": "billing",
                    "confidence": 0.9982520659306791,
                    "probabilities": {
                        "billing": 0.9991260329653395,
                        "technical": 0.0008739670346603402,
                    },
                },
                "severity": {
                    "type": "score",
                    "score": 1.4928901265558894,
                    "confidence": 0.2733767491661332,
                    "legend": {"0": "Low", "1": "Medium", "2": "High"},
                    "probabilities": {
                        "0": 0.02269437288819943,
                        "1": 0.4617211276677118,
                        "2": 0.5155844994440888,
                    },
                },
            },
            "usage": {"input_tokens": 95, "output_tokens": 3},
        }
    )
    answers = response["answers"]
    assert answers["urgent"]["noul"] == pytest.approx(0.9623655267674986)
    assert answers["dept"]["choice"] == "billing"
    assert answers["severity"]["type"] == "score"
    assert answers["severity"]["score"] == pytest.approx(1.4928901265558894)
    assert answers["severity"]["legend"] == {"0": "Low", "1": "Medium", "2": "High"}
    assert answers["severity"]["confidence"] == pytest.approx(0.2733767491661332)
    assert response["usage"] == {"input_tokens": 95, "output_tokens": 3}


def test_systemone_pipeline_matches_the_live_wire_shape():
    pipeline = DecisionConversionPipeline("systemone", "systemone")
    request = pipeline.convert_request(
        {
            "model": "microsoft-decision-1-1",
            "state": "I was charged twice for my order.",
            "questions": {
                "is_urgent": {
                    "type": "noul",
                    "instructions": "Is this urgent?",
                    "criteria": {"true": "Urgent", "false": "Not urgent"},
                },
                "department": {
                    "type": "choice",
                    "instructions": "Which department?",
                    "criteria": {"billing": "Payments", "technical": "Bugs"},
                },
            },
        }
    )
    assert request["model"] == "microsoft-decision-1-1"
    assert request["questions"]["is_urgent"]["type"] == "noul"
    assert request["questions"]["department"]["criteria"] == {
        "billing": "Payments",
        "technical": "Bugs",
    }

    response = pipeline.convert_response(
        {
            "model": "microsoft-decision-1.1",
            "answers": {
                "is_urgent": {"type": "noul", "noul": 0.995864},
                "department": {
                    "type": "choice",
                    "choice": "billing",
                    "probabilities": {"billing": 0.75349, "technical": 0.2465},
                    "confidence": 0.75349,
                },
            },
            "usage": {"input_tokens": 80, "output_tokens": 2},
        }
    )
    assert response["model"] == "microsoft-decision-1.1"
    assert response["answers"]["is_urgent"]["noul"] == pytest.approx(0.995864)
    assert response["answers"]["department"]["choice"] == "billing"
    assert response["usage"] == {"input_tokens": 80, "output_tokens": 2}
