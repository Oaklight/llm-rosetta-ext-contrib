"""ModelScope quota probe: in-band only, no usage endpoint."""

from __future__ import annotations

import pytest

from llm_rosetta.api import get_shim
from llm_rosetta.contracts.quota import QuotaProbeError, resolve_probe


@pytest.fixture()
def shim(register):
    register("modelscope")
    return get_shim("modelscope--chat_completions")


def test_the_lane_declares_an_in_band_probe(shim):
    assert shim.quota.probe == "modelscope"
    assert shim.quota.in_band is True
    assert [p.id for p in shim.quota_probes] == ["modelscope"]


def test_resolution_reports_unsupported_not_a_url(shim):
    match = resolve_probe(
        "https://api-inference.modelscope.cn/v1",
        probes=shim.quota_probes,
        probe_id="modelscope",
        in_band=True,
    )
    assert match.url is None
    assert "no usage endpoint" in match.unsupported


@pytest.mark.parametrize("status", [400, 401, 403, 500, 502, 503])
def test_only_429_is_a_quota_signal(shim, status):
    probe = shim.quota_probes[0]
    assert probe.inband(status, {"error": {"message": "x"}}) is None


def test_429_demotes_briefly(shim):
    probe = shim.quota_probes[0]
    signal = probe.inband(429, {"error": {"message": "Too Many Requests"}})
    assert signal is not None
    assert signal.cooldown_seconds == 60
    assert signal.permanent is False


def test_parse_raises_because_nothing_is_readable(shim):
    with pytest.raises(QuotaProbeError):
        shim.quota_probes[0].parse({})


def test_match_is_empty_string_for_the_vendor_host(shim):
    probe = shim.quota_probes[0]
    assert probe.match("https://api-inference.modelscope.cn/v1") == ""
    assert probe.match("https://example.com/v1") is None


def test_describe_error_uses_the_vendor_message(shim):
    text = shim.quota_probes[0].describe_error(
        401, {"error": {"message": "Authentication failed"}}
    )
    assert text == "HTTP 401: Authentication failed"
