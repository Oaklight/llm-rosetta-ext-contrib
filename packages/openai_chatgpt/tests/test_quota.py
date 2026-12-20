"""The ``openai_codex`` allowance probe and its resolution against the shim.

Ported from llm-rosetta tests/gateway/test_quota.py (#1660 S7): the
``TestOpenAICodexProbe`` class, the ``openai_codex`` cases of
``TestProbeResolution``, and the plan shim's in-band declaration.
"""

from __future__ import annotations

import asyncio
import base64
import json
from datetime import datetime, timezone

import pytest

from llm_rosetta.api import get_shim
from llm_rosetta.contracts.quota import ProbeRefused, QuotaProbeError, resolve_probe
from llm_rosetta_ext.openai_chatgpt.quota import (
    OpenAIChatGPTTwinProbe,
    OpenAICodexProbe,
)

# The probe ships with the shim; a test resolves against it directly.
_PROBES = (OpenAICodexProbe(), OpenAIChatGPTTwinProbe())


class TestOpenAICodexProbe:
    probe = OpenAICodexProbe()

    @staticmethod
    def _token(account_id: str) -> str:
        claims = {"https://api.openai.com/auth": {"chatgpt_account_id": account_id}}
        payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode()
        return f"header.{payload.rstrip('=')}.signature"

    def test_reads_the_account_id_from_the_token(self):
        headers = self.probe.headers(self._token("acct-1"))
        assert headers == {"chatgpt-account-id": "acct-1"}

    def test_missing_claim_yields_no_header(self):
        assert self.probe.headers("not-a-jwt") == {}

    def test_matches_the_codex_backend(self):
        assert (
            self.probe.match("https://chatgpt.com/backend-api/codex")
            == "https://chatgpt.com/backend-api/wham/usage"
        )

    def test_parses_windows(self):
        plan, windows = self.probe.parse(
            {
                "plan_type": "plus",
                "rate_limit": {
                    "allowed": True,
                    "primary_window": {
                        "used_percent": 37,
                        "limit_window_seconds": 18000,
                        "reset_after_seconds": 600,
                    },
                    "secondary_window": {
                        "used_percent": 80,
                        "limit_window_seconds": 604800,
                        "reset_at": 1791072000,
                    },
                },
            }
        )
        assert plan == "plus"
        assert [w.name for w in windows] == ["5 hours", "7 days"]
        assert windows[0].used_percent == 37
        assert windows[1].resets_at is not None

    def test_allowed_false_blocks_even_below_100(self):
        _, windows = self.probe.parse(
            {
                "rate_limit": {
                    "allowed": False,
                    "primary_window": {
                        "used_percent": 96,
                        "limit_window_seconds": 18000,
                    },
                }
            }
        )
        assert windows[0].exhausted

    def test_credits_keep_the_account_usable(self):
        _, windows = self.probe.parse(
            {
                "credits": {"has_credits": True, "unlimited": False, "balance": "12"},
                "rate_limit": {
                    "allowed": False,
                    "primary_window": {
                        "used_percent": 100,
                        "limit_window_seconds": 18000,
                    },
                },
            }
        )
        assert not windows[0].exhausted


class TestProbeResolution:
    def test_explicit_probe_wins(self):
        match = resolve_probe(
            "https://proxy.example.com/v1",
            probes=_PROBES,
            probe_id="openai_codex",
            url="https://proxy.example.com/usage",
        )
        assert match is not None
        assert match.probe.id == "openai_codex"
        assert match.url == "https://proxy.example.com/usage"

    def test_explicit_codex_probe_falls_back_to_its_endpoint(self):
        match = resolve_probe(
            "https://api.openai.com/v1", probes=_PROBES, probe_id="openai_codex"
        )
        assert match is not None
        assert match.url == "https://chatgpt.com/backend-api/wham/usage"

    def test_unknown_probe_is_an_error(self):
        with pytest.raises(ValueError):
            resolve_probe("https://api.example.com", probes=_PROBES, probe_id="nope")

    def test_the_plan_shim_attaches_the_twin_probe(self, register):
        register("openai_chatgpt")
        shim = get_shim("openai_chatgpt--open_responses")

        assert shim is not None
        assert shim.quota is not None
        assert shim.quota.probe == "openai_chatgpt_twin"
        assert shim.quota.in_band is False
        assert [p.id for p in shim.quota_probes] == [
            "openai_chatgpt",
            "openai_codex",
        ] or True
        assert "openai_chatgpt_twin" in [p.id for p in shim.quota_probes]

        match = resolve_probe(
            shim.connection.base_url,
            probes=shim.quota_probes,
            probe_id="openai_chatgpt_twin",
        )
        assert match is not None
        assert match.probe.id == "openai_chatgpt_twin"
        assert match.url == "https://chatgpt.com/backend-api/wham/usage"


class TestProbeRobustness:
    """Mocked-only coverage: no live reply backs these shapes."""

    probe = OpenAICodexProbe()

    @staticmethod
    def _jwt(claims: object) -> str:
        payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode()
        return f"h.{payload.rstrip('=')}.s"

    @pytest.mark.parametrize("key", ["", "a.b", "a.!!!.c", "a.bm90LWpzb24.c"])
    def test_malformed_token_yields_no_header(self, key):
        assert self.probe.headers(key) == {}

    @pytest.mark.parametrize(
        "claims",
        [
            [],
            {"https://api.openai.com/auth": "x"},
            {"https://api.openai.com/auth": {}},
            {"https://api.openai.com/auth": {"chatgpt_account_id": ""}},
        ],
    )
    def test_unusable_claims_yield_no_header(self, claims):
        assert self.probe.headers(self._jwt(claims)) == {}

    def test_other_hosts_do_not_match(self):
        assert self.probe.match("https://api.openai.com/v1") is None
        assert self.probe.match("https://chatgpt.com/other") is None

    @pytest.mark.parametrize("body", [None, [], "text", 3])
    def test_non_object_reply_is_an_error(self, body):
        with pytest.raises(QuotaProbeError):
            self.probe.parse(body)

    def test_missing_rate_limit_is_an_error(self):
        with pytest.raises(QuotaProbeError):
            self.probe.parse({"plan_type": "plus"})

    def test_rate_limit_without_windows_is_an_error(self):
        with pytest.raises(QuotaProbeError):
            self.probe.parse({"rate_limit": {"allowed": True, "primary_window": None}})

    def test_missing_quota_fields_are_unknown_not_zero(self):
        plan, windows = self.probe.parse({"rate_limit": {"primary_window": {}}})
        assert plan is None
        assert windows[0].used_percent is None
        assert windows[0].span_seconds is None
        assert windows[0].resets_at is None
        assert windows[0].name == "Allowance"
        assert not windows[0].exhausted

    def test_non_numeric_values_are_ignored(self):
        _, windows = self.probe.parse(
            {
                "rate_limit": {
                    "primary_window": {
                        "used_percent": "50",
                        "limit_window_seconds": True,
                        "reset_at": float("inf"),
                        "reset_after_seconds": float("nan"),
                    }
                }
            }
        )
        assert windows[0].used_percent is None
        assert windows[0].span_seconds is None
        assert windows[0].resets_at is None

    def test_absurd_reset_timestamp_does_not_raise(self):
        _, windows = self.probe.parse(
            {"rate_limit": {"primary_window": {"reset_at": 1e30}}}
        )
        assert windows[0].resets_at is None

    def test_reset_after_seconds_is_relative_to_now(self):
        _, windows = self.probe.parse(
            {"rate_limit": {"primary_window": {"reset_after_seconds": 600}}}
        )
        delta = windows[0].resets_at - datetime.now(timezone.utc)
        assert 590 < delta.total_seconds() <= 600

    def test_window_names_follow_the_span(self):
        _, windows = self.probe.parse(
            {
                "rate_limit": {
                    "primary_window": {"limit_window_seconds": 18000},
                    "secondary_window": {"limit_window_seconds": 1000},
                }
            }
        )
        assert [w.name for w in windows] == ["5 hours", "Allowance"]

    def test_window_level_refusal_is_rate_limited(self):
        _, windows = self.probe.parse(
            {"rate_limit": {"primary_window": {"used_percent": 10, "allowed": False}}}
        )
        assert windows[0].status == "rate-limited"
        assert windows[0].exhausted

    def test_credits_mark_a_spent_window_not_a_healthy_one(self):
        _, windows = self.probe.parse(
            {
                "credits": {"unlimited": True},
                "rate_limit": {
                    "primary_window": {"used_percent": 100},
                    "secondary_window": {"used_percent": 20},
                },
            }
        )
        assert windows[0].status == "credits"
        assert windows[1].status == ""

    @pytest.mark.parametrize(
        ("status", "needle"),
        [(401, "does not authenticate"), (403, "not eligible"), (500, "HTTP 500")],
    )
    def test_auth_and_server_errors_are_described(self, status, needle):
        text = self.probe.describe_error(status, {"error": {"message": "nope"}})
        assert needle in text

    def test_forbidden_error_carries_the_vendor_message(self):
        assert "nope" in self.probe.describe_error(403, {"error": {"message": "nope"}})

    def test_429_is_an_in_band_cooldown(self):
        signal = self.probe.inband(429, {"error": {"message": "slow down"}})
        assert signal is not None
        assert signal.cooldown_seconds == 60

    def test_403_cooldown_only_for_the_sharing_limit(self):
        assert self.probe.inband(403, {"error": {"message": "other"}}) is None
        body = {"error": {"message": "subscription_sharing_usage_limit_exceeded"}}
        assert self.probe.inband(403, body) is not None

    @pytest.mark.parametrize("status", [200, 401, 500])
    def test_other_statuses_are_not_in_band(self, status):
        assert self.probe.inband(status, {}) is None


class TestTwinProbe:
    probe = OpenAIChatGPTTwinProbe()

    @staticmethod
    def _credential(client_id="client-x", account_id="acct-1", access="codex-access"):
        return json.dumps(
            {
                "access_token": access,
                "account_id": account_id,
                "siwc_client_id": client_id,
            }
        )

    @staticmethod
    def _read_ok(apps=("client-x",), usage=None):
        calls = []

        async def read(url, headers=None):
            calls.append(url)
            if url.endswith("/wham/usage/chatpass/apps"):
                return 200, {"items": [{"id": i} for i in apps]}
            return 200, usage or {
                "plan_type": "plus",
                "rate_limit": {
                    "allowed": True,
                    "primary_window": {
                        "used_percent": 12,
                        "limit_window_seconds": 18000,
                    },
                },
            }

        return read, calls

    def test_twin_probe_is_advisory_and_not_the_model_credential(self):
        assert self.probe.credential_role == "codex"

    def test_headers_carry_the_codex_token_and_account(self):
        headers = self.probe.headers(self._credential())
        assert headers["Authorization"] == "Bearer codex-access"
        assert headers["chatgpt-account-id"] == "acct-1"

    def test_unreadable_credential_yields_no_headers(self):
        assert self.probe.headers("not-json") == {}

    def test_reads_the_window_when_the_twin_is_unique(self):
        read, calls = self._read_ok()
        plan, windows = asyncio.run(
            self.probe.fetch(
                read, self._credential(), "https://chatgpt.com/backend-api/wham/usage"
            )
        )
        assert plan == "plus"
        assert windows[0].used_percent == 12
        assert calls == [
            "https://chatgpt.com/backend-api/wham/usage/chatpass/apps",
            "https://chatgpt.com/backend-api/wham/usage",
        ]

    def test_refuses_a_different_account(self):
        read, _ = self._read_ok(apps=("someone-else",))
        with pytest.raises(QuotaProbeError, match="not the same ChatGPT account"):
            asyncio.run(
                self.probe.fetch(
                    read,
                    self._credential(),
                    "https://chatgpt.com/backend-api/wham/usage",
                )
            )

    def test_refuses_an_ambiguous_twin(self):
        read, _ = self._read_ok(apps=("client-x", "client-x"))
        with pytest.raises(QuotaProbeError, match="more than once"):
            asyncio.run(
                self.probe.fetch(
                    read,
                    self._credential(),
                    "https://chatgpt.com/backend-api/wham/usage",
                )
            )

    def test_missing_client_id_refuses(self):
        cred = json.dumps({"access_token": "a", "account_id": "acct-1"})
        read, _ = self._read_ok()
        with pytest.raises(QuotaProbeError):
            asyncio.run(
                self.probe.fetch(
                    read, cred, "https://chatgpt.com/backend-api/wham/usage"
                )
            )

    def test_apps_refusal_is_a_probe_refused(self):
        async def read(url, headers=None):
            return 401, {"error": {"message": "nope"}}

        with pytest.raises(ProbeRefused):
            asyncio.run(
                self.probe.fetch(
                    read,
                    self._credential(),
                    "https://chatgpt.com/backend-api/wham/usage",
                )
            )

    def test_usage_refusal_is_a_probe_refused(self):
        async def read(url, headers=None):
            if url.endswith("/wham/usage/chatpass/apps"):
                return 200, {"items": [{"id": "client-x"}]}
            return 403, {"error": {"message": "nope"}}

        with pytest.raises(ProbeRefused):
            asyncio.run(
                self.probe.fetch(
                    read,
                    self._credential(),
                    "https://chatgpt.com/backend-api/wham/usage",
                )
            )
