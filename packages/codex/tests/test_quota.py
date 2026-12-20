"""Codex allowance probe tests (mocked)."""

from __future__ import annotations

import base64
import json

from llm_rosetta_ext.codex.quota import CodexUsageProbe


def _jwt(auth: dict) -> str:
    raw = (
        base64.urlsafe_b64encode(
            json.dumps({"https://api.openai.com/auth": auth}).encode()
        )
        .rstrip(b"=")
        .decode()
    )
    header = (
        base64.urlsafe_b64encode(json.dumps({"alg": "RS256"}).encode())
        .rstrip(b"=")
        .decode()
    )
    return f"{header}.{raw}.sig"


def test_headers_carry_account_id_and_client_identity():
    probe = CodexUsageProbe()
    headers = probe.headers(_jwt({"chatgpt_account_id": "acct-1"}))
    assert headers["chatgpt-account-id"] == "acct-1"
    assert headers["originator"] == "codex_cli_rs"


def test_headers_without_account_id_still_name_the_client():
    probe = CodexUsageProbe()
    headers = probe.headers("not-a-jwt")
    assert "chatgpt-account-id" not in headers
    assert headers["originator"] == "codex_cli_rs"


def test_parse_windows_and_plan():
    probe = CodexUsageProbe()
    plan, windows = probe.parse(
        {
            "plan_type": "plus",
            "rate_limit": {
                "allowed": True,
                "primary_window": {"used_percent": 30, "limit_window_seconds": 18000},
                "secondary_window": {
                    "used_percent": 10,
                    "limit_window_seconds": 604800,
                },
            },
        }
    )
    assert plan == "plus"
    assert [w.name for w in windows] == ["5 hours", "7 days"]


def test_parse_missing_rate_limit_is_an_error():
    from llm_rosetta.contracts.quota import QuotaProbeError

    probe = CodexUsageProbe()
    try:
        probe.parse({"plan_type": "plus"})
    except QuotaProbeError:
        pass
    else:
        raise AssertionError("expected QuotaProbeError")


def test_denied_without_credits_marks_window_rate_limited():
    probe = CodexUsageProbe()
    _, windows = probe.parse(
        {
            "rate_limit": {
                "allowed": False,
                "primary_window": {"used_percent": 100, "limit_window_seconds": 18000},
            }
        }
    )
    assert windows[0].status == "rate-limited"


def test_unlimited_credits_keep_window_open():
    probe = CodexUsageProbe()
    _, windows = probe.parse(
        {
            "credits": {"has_credits": True, "unlimited": True},
            "rate_limit": {"allowed": False, "primary_window": {"used_percent": 100}},
        }
    )
    assert windows[0].status == "credits"
