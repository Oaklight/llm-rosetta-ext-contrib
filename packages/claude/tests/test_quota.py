"""Decoding Claude Code's ``get_usage`` answer into plan windows.

The fixture bodies are the shapes measured on Claude Code 2.1.299: a
subscription login answers ``limits[]`` plus the legacy windows, and an
API-key login answers ``rate_limits: null`` with ``rate_limits_available:
false``.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from llm_rosetta.contracts.quota import QuotaProbeError

_MODULE = Path(__file__).resolve().parents[1] / "llm" / "quota.py"


def _load():
    spec = importlib.util.spec_from_file_location("claude_message_quota", _MODULE)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


quota = _load()


def _answer(body: dict, *, subscription_type: str = "pro") -> dict:
    return {
        "type": "control_response",
        "response": {
            "subtype": "success",
            "request_id": "llm-rosetta-usage",
            "response": {
                "session": {"total_cost_usd": 0},
                "subscription_type": subscription_type,
                "rate_limits_available": True,
                "rate_limits": body,
                "behaviors": None,
            },
        },
    }


def test_limits_are_read_with_the_acp_lane_names():
    """``limits[]`` wins and uses the fixed 5-hour / 7-day labels."""
    body = {
        "limits": [
            {"kind": "session", "percent": 0, "resets_at": None},
            {
                "kind": "weekly_all",
                "percent": 35,
                "resets_at": "2026-12-10T02:00:00.233147+00:00",
            },
        ],
        "five_hour": {"utilization": 0},
        "seven_day": {"utilization": 35},
    }

    plan, windows = quota.ClaudeCliUsageProbe().parse_local(_answer(body))

    assert plan == "pro"
    assert [(w.name, w.used_percent, w.span_seconds) for w in windows] == [
        ("5 hours", 0.0, 18000),
        ("7 days", 35.0, 604800),
    ]
    assert windows[1].resets_at is not None
    assert windows[1].resets_at.tzinfo is not None


def test_legacy_windows_are_read_only_without_limits():
    """A fraction stays a fraction; a bare ``1`` is one percent, not a wall."""
    body = {
        "five_hour": {"utilization": 0.02},
        "seven_day": {"utilization": 1},
        "seven_day_opus": {"utilization": 31},
    }

    _plan, windows = quota.ClaudeCliUsageProbe().parse_local(_answer(body))

    assert [(w.name, w.used_percent) for w in windows] == [
        ("5 hours", 2.0),
        ("7 days", 1.0),
        ("Opus week", 31.0),
    ]


def test_a_scoped_weekly_limit_is_named_after_its_model():
    body = {
        "limits": [
            {"kind": "session", "percent": 0},
            {
                "kind": "weekly_scoped",
                "percent": 12,
                "scope": {"model": {"display_name": "Fable"}},
            },
        ]
    }

    _plan, windows = quota.ClaudeCliUsageProbe().parse_local(_answer(body))

    assert [w.name for w in windows] == ["5 hours", "Fable week"]


def test_an_api_key_login_reports_no_subscription():
    body = {
        "type": "control_response",
        "response": {
            "subtype": "success",
            "request_id": "llm-rosetta-usage",
            "response": {
                "subscription_type": None,
                "rate_limits_available": False,
                "rate_limits": None,
            },
        },
    }

    with pytest.raises(QuotaProbeError, match="subscription login"):
        quota.ClaudeCliUsageProbe().parse_local(body)


def test_a_refused_control_response_names_the_refusal():
    body = {
        "type": "control_response",
        "response": {
            "subtype": "error",
            "request_id": "llm-rosetta-usage",
            "error": "not signed in",
        },
    }

    with pytest.raises(QuotaProbeError, match="refused"):
        quota.ClaudeCliUsageProbe().parse_local(body)


def test_a_raw_usage_body_is_accepted_too():
    """The same decoder serves a plain ``rate_limits`` body."""
    plan, windows = quota.ClaudeCliUsageProbe().parse_local(
        {
            "subscription_type": "max",
            "rate_limits": {
                "limits": [{"kind": "session", "percent": 50}],
            },
        }
    )

    assert plan == "max"
    assert [w.used_percent for w in windows] == [50.0]


def test_the_probe_is_local_only():
    probe = quota.ClaudeCliUsageProbe()

    assert probe.id == "claude-get-usage"
    assert probe.match("http://claude.local") is None
    assert [item.id for item in quota.PROBES] == ["claude-get-usage"]
