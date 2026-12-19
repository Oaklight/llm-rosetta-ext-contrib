"""The GitHub Copilot allowance probe: advisory account windows.

The usage endpoint is on GitHub's API and accepts only the GitHub token; the
probe declares ``credential_role = "github"`` so the gateway asks the shim's
exchange for that credential and marks the reading advisory.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pytest
from llm_rosetta.contracts.quota import (
    PROBE_ROLE_API_KEY,
    QuotaProbeError,
    probe_credential_role,
    resolve_probe,
)
from llm_rosetta_ext.github_copilot.quota import (
    PROBES,
    USAGE_URL,
    GitHubCopilotQuota,
)

_GH = "gho_testgithubtoken000000000000000000000000"


def _usage_body() -> dict[str, Any]:
    return {
        "access_type_sku": "copilot_for_individual",
        "copilot_plan": "individual",
        "quota_reset_date": "2026-01-01",
        "quota_snapshots": {
            "chat": {
                "entitlement": 100,
                "remaining": 75,
                "percent_remaining": 75.0,
                "unlimited": False,
                "overage_permitted": False,
                "overage_count": 0,
                "quota_id": "chat",
            },
            "completions": {
                "entitlement": 2000,
                "remaining": 1000,
                "percent_remaining": 50.0,
                "unlimited": False,
                "overage_permitted": False,
                "overage_count": 0,
                "quota_id": "completions",
            },
            "premium_interactions": {
                "entitlement": 300,
                "remaining": 240,
                "percent_remaining": 80.0,
                "unlimited": False,
                "overage_permitted": True,
                "overage_count": 1,
                "quota_id": "premium_interactions",
            },
        },
    }


class TestTheDeclaration:
    def test_the_probe_is_exported_and_reads_the_github_role(self):
        probe = PROBES[0]
        assert probe.id == "github_copilot"
        assert probe_credential_role(probe) == "github"
        assert probe_credential_role(probe) != PROBE_ROLE_API_KEY

    def test_match_answers_the_github_usage_endpoint(self):
        probe = GitHubCopilotQuota()
        assert probe.match("https://api.githubcopilot.com") == USAGE_URL
        assert probe.match("https://api.business.githubcopilot.com/v1") == USAGE_URL
        assert (
            probe.match("https://copilot-proxy.githubusercontent.com/v1/engines/x")
            == USAGE_URL
        )
        assert probe.match("https://api.example.test/v1") is None

    def test_headers_use_the_github_token_scheme_and_editor_fingerprint(self):
        headers = GitHubCopilotQuota().headers(_GH)
        assert headers["Authorization"] == f"token {_GH}"
        assert headers["User-Agent"] == "GitHubCopilotChat/0.26.7"
        assert headers["editor-version"] == "vscode/1.104.3"
        assert headers["editor-plugin-version"] == "copilot-chat/0.26.7"
        assert headers["x-github-api-version"] == "2025-04-01"

    def test_resolves_against_the_copilot_base_url(self):
        match = resolve_probe(
            "https://api.githubcopilot.com",
            probes=PROBES,
            probe_id="github_copilot",
        )
        assert match is not None
        assert match.url == USAGE_URL
        assert match.probe.id == "github_copilot"


class TestTheParse:
    def test_decodes_the_three_windows_and_the_plan(self):
        plan, windows = GitHubCopilotQuota().parse(_usage_body())

        assert plan == "individual"
        assert [w.name for w in windows] == [
            "Chat",
            "Completions",
            "Premium interactions",
        ]
        assert [w.used_percent for w in windows] == [25.0, 50.0, 20.0]
        assert windows[0].resets_at is not None
        assert windows[0].resets_at.tzinfo is not None
        assert windows[0].resets_at == datetime(2026, 1, 1, tzinfo=timezone.utc)

    def test_derives_used_share_without_percent_remaining(self):
        body = _usage_body()
        del body["quota_snapshots"]["chat"]["percent_remaining"]
        _, windows = GitHubCopilotQuota().parse(body)
        assert windows[0].used_percent == pytest.approx(25.0)

    def test_unlimited_bucket_is_not_exhausted(self):
        body = _usage_body()
        body["quota_snapshots"]["premium_interactions"] = {
            "entitlement": 0,
            "remaining": 0,
            "percent_remaining": 0.0,
            "unlimited": True,
        }
        _, windows = GitHubCopilotQuota().parse(body)
        premium = windows[2]
        assert premium.used_percent is None
        assert premium.status == "ok"
        assert premium.exhausted is False

    def test_zero_entitlement_bucket_is_not_included_not_exhausted_percent(self):
        # Exact snapshot shape observed live for access_type_sku
        # "free_limited_copilot" on 2026-12-19.
        body = {
            "copilot_plan": "individual",
            "access_type_sku": "free_limited_copilot",
            "quota_reset_date": "2027-01-01",
            "quota_snapshots": {
                "chat": {
                    "entitlement": 200,
                    "remaining": 200,
                    "quota_remaining": 200.0,
                    "percent_remaining": 100.0,
                    "unlimited": False,
                    "overage_count": 0,
                    "overage_permitted": False,
                    "quota_id": "chat",
                },
                "completions": {
                    "entitlement": 2000,
                    "remaining": 1999,
                    "quota_remaining": 1999.0,
                    "percent_remaining": 99.9,
                    "unlimited": False,
                    "overage_count": 0,
                    "overage_permitted": False,
                    "quota_id": "completions",
                },
                "premium_interactions": {
                    "entitlement": 0,
                    "remaining": 0,
                    "quota_remaining": 0.0,
                    "percent_remaining": 0.0,
                    "unlimited": False,
                    "overage_count": 0,
                    "overage_permitted": False,
                    "quota_id": "premium_interactions",
                },
            },
        }
        plan, windows = GitHubCopilotQuota().parse(body)
        assert plan == "individual"
        assert windows[0].used_percent == pytest.approx(0.0)
        assert windows[1].used_percent == pytest.approx(0.1)
        assert windows[2].used_percent is None
        assert windows[2].status == "not_included"
        assert windows[2].exhausted is True
        assert windows[0].exhausted is False
        assert windows[1].exhausted is False

    def test_exhausted_bucket_is_exhausted(self):
        body = _usage_body()
        body["quota_snapshots"]["chat"]["percent_remaining"] = 0.0
        body["quota_reset_date"] = "2099-01-01"
        _, windows = GitHubCopilotQuota().parse(body)
        assert windows[0].used_percent == 100.0
        assert windows[0].exhausted is True

    def test_missing_snapshots_is_a_probe_error(self):
        with pytest.raises(QuotaProbeError, match="quota_snapshots"):
            GitHubCopilotQuota().parse({"copilot_plan": "individual"})

    def test_no_known_window_is_a_probe_error(self):
        with pytest.raises(QuotaProbeError, match="no chat"):
            GitHubCopilotQuota().parse({"quota_snapshots": {"other": {}}})

    def test_non_object_is_a_probe_error(self):
        with pytest.raises(QuotaProbeError, match="not an object"):
            GitHubCopilotQuota().parse([])

    def test_plan_falls_back_to_sku(self):
        body = _usage_body()
        del body["copilot_plan"]
        plan, _ = GitHubCopilotQuota().parse(body)
        assert plan == "copilot_for_individual"


class TestErrors:
    def test_describe_error_names_refusals_without_tokens(self):
        probe = GitHubCopilotQuota()
        assert "401" in probe.describe_error(401, {"message": "Bad credentials"})
        assert "403" in probe.describe_error(403, {"message": "Forbidden"})
        text = probe.describe_error(500, {"message": f"boom {_GH}"})
        assert "500" in text and "boom" in text

    def test_inband_classifies_429_and_explicit_rate_limit_403(self):
        probe = GitHubCopilotQuota()
        signal = probe.inband(429, {"error": {"message": "Too many requests"}})
        assert signal is not None
        assert signal.cooldown_seconds == 60
        signal = probe.inband(403, {"error": {"message": "rate limit exceeded"}})
        assert signal is not None
        assert probe.inband(403, {"error": {"message": "forbidden"}}) is None
        assert probe.inband(500, {"message": "boom"}) is None
