"""Cloudflare Workers AI: registration, credential fields, lanes, transforms, error rules."""

from __future__ import annotations

import json

import pytest

from llm_rosetta.api import get_shim
from llm_rosetta.contracts.transform import apply_transforms

SHIM = "cloudflare_workers_ai--chat_completions"
EMBEDDINGS = "cloudflare_workers_ai--embeddings"
RESPONSES = "cloudflare_workers_ai--open_responses"


@pytest.fixture()
def _registered(register):
    register("cloudflare_workers_ai")


def test_registers_with_account_scoped_base_url(_registered):
    shim = get_shim(SHIM)
    assert shim is not None
    assert shim.model_type == "llm" and shim.format == "chat_completions"
    assert shim.connection.base_url.startswith(
        "https://api.cloudflare.com/client/v4/accounts/"
    )
    assert shim.connection.base_url.endswith("/ai/v1")


def test_declares_token_env_and_account_id_field(_registered):
    shim = get_shim(SHIM)
    assert shim.manifest.connection["api_key_env"] == "CLOUDFLARE_API_TOKEN"
    fields = {f["key"]: f for f in shim.fields}
    assert fields["account_id"]["required"] is True


def test_declares_in_band_quota_probe(_registered):
    for lane in (SHIM, EMBEDDINGS, RESPONSES):
        shim = get_shim(lane)
        assert shim.quota.probe == "cloudflare_workers_ai", lane
        assert shim.quota.in_band is True, lane
        assert [p.id for p in shim.quota_probes] == ["cloudflare_workers_ai"], lane


def test_embeddings_lane_registers(_registered):
    shim = get_shim(EMBEDDINGS)
    assert shim is not None
    assert shim.model_type == "embeddings" and shim.format == "openai"
    assert shim.connection.base_url.endswith("/ai/v1")


def test_responses_lane_registers(_registered):
    shim = get_shim(RESPONSES)
    assert shim is not None
    assert shim.model_type == "llm" and shim.format == "open_responses"
    assert shim.connection.base_url.endswith("/ai/v1")


def _load_lane_module(*parts: str):
    from importlib import util
    from pathlib import Path

    path = Path(__file__).resolve().parents[1].joinpath(*parts, "transforms.py")
    spec = util.spec_from_file_location("cf_" + "_".join(parts) + "_transforms", path)
    mod = util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _load_chat_transforms():
    return _load_lane_module("llm", "chat_completions")


def test_model_list_keeps_text_generation_only():
    entries = [
        {"name": "@cf/meta/llama-3.1-8b-instruct", "task": {"name": "Text Generation"}},
        {"name": "@cf/baai/bge-m3", "task": {"name": "Text Embeddings"}},
        {"name": "@cf/black-forest-labs/flux-1-schnell", "task": {"name": "Text-to-Image"}},
        {"task": {"name": "Text Generation"}},
        {"name": "@cf/odd/shape", "task": None},
    ]
    ids, mapping = _load_chat_transforms().model_list_transform(entries)
    assert ids == ["@cf/meta/llama-3.1-8b-instruct"]
    assert mapping == {}


def test_model_list_excludes_clef_decision_models():
    entries = [
        {"name": "@cf/cloudflare/clef", "task": {"name": "Text Generation"}},
        {"name": "@cf/cloudflare/clef-2", "task": {"name": "Text Generation"}},
        {"name": "@cf/cloudflare/clef-flash", "task": {"name": "Text Generation"}},
        {"name": "@cf/cloudflare/clef-omni", "task": {"name": "Text Generation"}},
        {"name": "@cf/meta/llama-3.1-8b-instruct", "task": {"name": "Text Generation"}},
    ]
    ids, mapping = _load_chat_transforms().model_list_transform(entries)
    assert ids == ["@cf/meta/llama-3.1-8b-instruct"]
    assert mapping == {}


def test_model_list_empty():
    assert _load_chat_transforms().model_list_transform([]) == ([], {})


def test_embeddings_model_list_keeps_text_embeddings_only():
    entries = [
        {"name": "@cf/baai/bge-m3", "task": {"name": "Text Embeddings"}},
        {"name": "@cf/google/embeddinggemma-2", "task": {"name": "Multimodal Embeddings"}},
        {"name": "@cf/meta/llama-3.1-8b-instruct", "task": {"name": "Text Generation"}},
    ]
    ids, mapping = _load_lane_module("embeddings").model_list_transform(entries)
    assert ids == ["@cf/baai/bge-m3"]
    assert mapping == {}


def test_responses_model_list_keeps_gpt_oss_only():
    entries = [
        {"name": "@cf/openai/gpt-oss-20b", "task": {"name": "Text Generation"}},
        {"name": "@cf/openai/gpt-oss-120b", "task": {"name": "Text Generation"}},
        {"name": "@cf/meta/llama-3.3-70b-instruct-fp8-fast", "task": {"name": "Text Generation"}},
        {"name": "@cf/openai/gpt-oss-20b", "task": {"name": "Text Embeddings"}},
    ]
    ids, mapping = _load_lane_module("llm", "open_responses").model_list_transform(entries)
    assert ids == ["@cf/openai/gpt-oss-20b", "@cf/openai/gpt-oss-120b"]
    assert mapping == {}


def test_post_ir_transform_repairs_null_assistant_content(_registered):
    """Cloudflare 400s on assistant messages whose content is JSON null."""
    shim = get_shim(SHIM)
    body = {
        "model": "@cf/meta/llama-3.3-70b-instruct-fp8-fast",
        "messages": [
            {"role": "user", "content": "hi"},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "f", "arguments": "{}"},
                    }
                ],
            },
        ],
    }
    out = apply_transforms(shim.post_ir_transforms, body)
    assert out["messages"][1]["content"] == ""
    # user messages with string content pass through untouched
    assert out["messages"][0]["content"] == "hi"


def _class_of(shim, body: dict) -> str | None:
    text = json.dumps(body)
    for rule in shim.error_class_rules:
        if rule.compiled.search(text):
            return rule.error_class
    return None


@pytest.mark.parametrize(
    ("code", "expected"),
    [(3023, "credential"), (5035, "request"), (5007, None), (3036, None)],
)
def test_error_classification(_registered, code, expected):
    # 3023 account blocked -> credential; 5035 needs the paid plan -> request;
    # 3036 is the daily free-allocation 429, handled by the in-band quota
    # probe, not by the 403 rules.
    shim = get_shim(SHIM)
    body = {"success": False, "errors": [{"code": code, "message": "x"}]}
    assert _class_of(shim, body) == expected
