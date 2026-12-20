"""Cloudflare Workers AI quota probe: in-band only, no usage endpoint."""

from __future__ import annotations

import pytest

from llm_rosetta.api import get_shim
from llm_rosetta.contracts.quota import QuotaProbeError, resolve_probe


@pytest.fixture()
def shim(register):
    register("cloudflare_workers_ai")
    return get_shim("cloudflare_workers_ai--chat_completions")


def test_the_lane_declares_an_in_band_probe(shim):
    assert shim.quota.probe == "cloudflare_workers_ai"
    assert shim.quota.in_band is True
    assert [p.id for p in shim.quota_probes] == ["cloudflare_workers_ai"]


def test_resolution_reports_unsupported_not_a_url(shim):
    match = resolve_probe(
        "https://api.cloudflare.com/client/v4/accounts/abc/ai/v1",
        probes=shim.quota_probes,
        probe_id="cloudflare_workers_ai",
        in_band=True,
    )
    assert match.url is None
    assert match.unsupported


@pytest.mark.parametrize("status", [400, 401, 403, 500, 502, 503])
def test_non_429_is_not_a_quota_signal(shim, status):
    probe = shim.quota_probes[0]
    assert probe.inband(status, {"errors": [{"code": 5035}]}) is None


def test_daily_allocation_429_gets_a_cooldown_until_midnight_utc(shim):
    probe = shim.quota_probes[0]
    body = {
        "success": False,
        "errors": [
            {
                "code": 3036,
                "message": "You have used up your daily free allocation of 10,000 neurons",
            }
        ],
    }
    signal = probe.inband(429, body)
    assert signal is not None
    assert signal.window == "daily"
    assert 1 <= signal.cooldown_seconds <= 86400
    assert signal.permanent is False


def test_generic_429_gets_a_short_cooldown(shim):
    probe = shim.quota_probes[0]
    signal = probe.inband(429, {"errors": [{"code": 3040, "message": "Capacity temporarily exceeded"}]})
    assert signal is not None
    assert signal.cooldown_seconds == 60
    assert signal.permanent is False


def test_parse_raises_because_nothing_is_readable(shim):
    with pytest.raises(QuotaProbeError):
        shim.quota_probes[0].parse({})


def test_match_is_empty_string_for_the_vendor_host(shim):
    probe = shim.quota_probes[0]
    assert probe.match("https://api.cloudflare.com/client/v4/accounts/x/ai/v1") == ""
    assert probe.match("https://example.com/v1") is None


def test_describe_error_uses_the_vendor_message(shim):
    text = shim.quota_probes[0].describe_error(
        403, {"errors": [{"code": 5035, "message": "Model needs Workers Paid"}]}
    )
    assert text.startswith("HTTP 403: ")
    assert "5035" in text
