"""Cloudflare Workers AI: registration, credential fields, model list, error rules."""

from __future__ import annotations

import json

import pytest

from llm_rosetta.api import get_shim

SHIM = "cloudflare_workers_ai--chat_completions"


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


def test_no_quota_probe_is_declared(_registered):
    """Neurons are visible only in the dashboard and GraphQL analytics."""
    shim = get_shim(SHIM)
    assert not shim.quota


def _transform():
    from importlib import util
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "llm" / "transforms.py"
    spec = util.spec_from_file_location("cf_transforms", path)
    mod = util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_model_list_keeps_text_generation_only():
    entries = [
        {"name": "@cf/meta/llama-3.1-8b-instruct", "task": {"name": "Text Generation"}},
        {"name": "@cf/baai/bge-m3", "task": {"name": "Text Embeddings"}},
        {"name": "@cf/black-forest-labs/flux-1-schnell", "task": {"name": "Text-to-Image"}},
        {"task": {"name": "Text Generation"}},
        {"name": "@cf/odd/shape", "task": None},
    ]
    ids, mapping = _transform().model_list_transform(entries)
    assert ids == ["@cf/meta/llama-3.1-8b-instruct"]
    assert mapping == {}


def test_model_list_empty():
    assert _transform().model_list_transform([]) == ([], {})


def _class_of(shim, body: dict) -> str | None:
    text = json.dumps(body)
    for rule in shim.error_class_rules:
        if rule.compiled.search(text):
            return rule.error_class
    return None


@pytest.mark.parametrize(
    ("code", "expected"),
    [(3036, "credential"), (3023, "credential"), (5035, "request"), (5007, None)],
)
def test_error_classification(_registered, code, expected):
    body = {"success": False, "errors": [{"code": code, "message": "x"}]}
    assert _class_of(get_shim(SHIM), body) == expected
