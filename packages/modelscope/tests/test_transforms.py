"""ModelScope model-list transform and error classification."""

from __future__ import annotations

import json

import pytest

from llm_rosetta.api import get_shim

SHIM = "modelscope--chat_completions"


@pytest.fixture()
def _registered(register):
    register("modelscope")


def _transform():
    from importlib import util
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "llm" / "transforms.py"
    spec = util.spec_from_file_location("modelscope_transforms", path)
    mod = util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_model_list_drops_image_models():
    entries = [
        {"id": "Qwen/Qwen3.5-27B", "object": "", "owned_by": "system"},
        {"id": "Qwen/Qwen-Image-Edit", "object": "", "owned_by": "system"},
        {"id": "MusePublic/Qwen-Image-Edit", "object": "", "owned_by": "system"},
        {"id": "deepseek-ai/DeepSeek-V4-Pro", "object": "", "owned_by": "system"},
    ]
    ids, mapping = _transform().model_list_transform(entries)
    assert ids == ["Qwen/Qwen3.5-27B", "deepseek-ai/DeepSeek-V4-Pro"]
    assert mapping == {}


def test_model_list_keeps_ids_unchanged_and_skips_malformed():
    entries = [
        {"id": "ZhipuAI/GLM-5.2"},
        {"id": ""},
        {"object": ""},
        "not-a-dict",
        {"id": 7},
    ]
    ids, mapping = _transform().model_list_transform(entries)
    assert ids == ["ZhipuAI/GLM-5.2"]
    assert mapping == {}


def test_model_list_empty():
    assert _transform().model_list_transform([]) == ([], {})


def _class_of(shim, body: dict):
    text = json.dumps(body)
    for rule in shim.error_class_rules:
        if rule.compiled.search(text):
            return rule.error_class
    return None


def test_unverified_account_403_is_a_credential_refusal(_registered):
    shim = get_shim(SHIM)
    body = {
        "error": {
            "message": "For account security, please complete your profile via email verification. ModelScope Magicubes is only available to verified accounts.",
            "request_id": "synthetic-request-id",
        }
    }
    assert _class_of(shim, body) == "credential"


def test_unknown_model_400_is_not_a_credential_refusal(_registered):
    shim = get_shim(SHIM)
    body = {"error": {"message": "Model id : org/Model , has no provider supported", "request_id": "synthetic-request-id"}}
    assert _class_of(shim, body) is None
