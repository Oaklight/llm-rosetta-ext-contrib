"""Clef decisions lane: registration, quota, model list, wire shape."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from llm_rosetta.api import get_shim

SHIM = "cloudflare_workers_ai--clef"


@pytest.fixture()
def _registered(register):
    register("cloudflare_workers_ai")


def _load_transforms():
    from importlib import util

    path = (
        Path(__file__).resolve().parents[1]
        / "decisions"
        / "transforms.py"
    )
    spec = util.spec_from_file_location("cf_clef_transforms", path)
    mod = util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_lane_registers_as_systemone_decisions(_registered):
    shim = get_shim(SHIM)
    assert shim is not None
    assert shim.model_type == "decisions"
    assert shim.format == "systemone"
    assert shim.connection.base_url.endswith("/ai")
    assert not shim.connection.base_url.endswith("/ai/v1")
    assert shim.connection.default_path == "/run/@cf/cloudflare/clef"


def test_lane_declares_in_band_quota(_registered):
    shim = get_shim(SHIM)
    assert shim.quota.probe == "cloudflare_workers_ai"
    assert shim.quota.in_band is True


def test_lane_declares_error_class_rules(_registered):
    shim = get_shim(SHIM)
    rules = {r.pattern: r.error_class for r in shim.error_class_rules}
    assert any("3023" in p and c == "credential" for p, c in rules.items())
    assert any("5035" in p and c == "request" for p, c in rules.items())


def test_model_list_keeps_only_clef():
    mod = _load_transforms()
    entries = [
        {"name": "@cf/cloudflare/clef", "task": {"name": "Text Generation"}},
        {"name": "@cf/cloudflare/clef-2", "task": {"name": "Text Generation"}},
        {"name": "@cf/cloudflare/clef-flash", "task": {"name": "Text Generation"}},
        {"name": "@cf/cloudflare/clef-omni", "task": {"name": "Text Generation"}},
        {"name": "@cf/meta/llama-3.3-70b-instruct-fp8-fast", "task": {"name": "Text Generation"}},
        {"no_name": True},
        "not-a-dict",
    ]
    ids, upstream = mod.model_list_transform(entries)
    assert ids == ["@cf/cloudflare/clef"]
    assert upstream == {"@cf/cloudflare/clef": "clef"}


def test_model_list_empty_catalogue():
    mod = _load_transforms()
    assert mod.model_list_transform([]) == ([], {"@cf/cloudflare/clef": "clef"})


# Synthetic fixture shaped like the live 2026-12-20 response (values are made up).
_LIVE_ENVELOPE = {
    "result": {
        "model": "clef",
        "answers": {
            "urgent": {"type": "noul", "noul": 0.5},
            "team": {
                "type": "choice",
                "choice": "technical",
                "probabilities": {"billing": 0.2, "technical": 0.7, "sales": 0.1},
                "confidence": 0.5,
            },
            "severity": {
                "type": "score",
                "score": 2.0,
                "legend": {"0": "No impact", "1": "Minor", "2": "Major"},
                "probabilities": {"0": 0.1, "1": 0.3, "2": 0.6},
                "confidence": 0.6,
            },
        },
        "usage": {"input_tokens": 123, "output_tokens": 0},
    },
    "success": True,
    "errors": [],
    "messages": [],
}


def test_bare_result_body_round_trips_systemone_wire_format():
    """The `result` member alone is the systemone wire shape, unchanged."""
    from llm_rosetta.api import DecisionConversionPipeline

    pipe = DecisionConversionPipeline("systemone", "systemone")
    out = pipe.convert_response(json.loads(json.dumps(_LIVE_ENVELOPE["result"])))
    assert out["model"] == "clef"
    assert out["answers"]["urgent"]["type"] == "noul"
    assert out["answers"]["team"]["choice"] == "technical"
    assert out["answers"]["severity"]["score"] == 2.0
    assert out["usage"]["input_tokens"] == 123


def test_full_envelope_is_not_the_wire_shape():
    """Document the current core gap: the Cloudflare envelope does not
    round-trip through the systemone converter, so a gateway without a core
    fix passes the raw envelope through with x-rosetta-conversion: passthrough."""
    from llm_rosetta.api import DecisionConversionPipeline

    pipe = DecisionConversionPipeline("systemone", "systemone")
    with pytest.raises(KeyError):
        pipe.convert_response(json.loads(json.dumps(_LIVE_ENVELOPE)))
