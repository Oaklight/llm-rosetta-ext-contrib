"""GitHub Copilot allowance probe — the account snapshots on GitHub's API.

The model plane (``api.githubcopilot.com``) serves inference with the
short-lived Copilot token, but the account allowance is reported by GitHub's
API at ``GET https://api.github.com/copilot_internal/user``, which accepts
only the GitHub token, not the Copilot token.  This probe therefore declares
``credential_role = "github"``; the gateway asks the shim's ``auth.py`` for
that role and marks the reading **advisory** — shown on the panel, never used
to demote a model credential.

The response shape (from ``copilot-api``'s ``get-copilot-usage.ts``):

``{copilot_plan, quota_reset_date, access_type_sku, quota_snapshots: {chat,
completions, premium_interactions: {entitlement, remaining, percent_remaining,
unlimited, overage_permitted, overage_count, quota_id}}}``.

Windows are named by the vendor's own buckets.  A window's ``used_percent`` is
derived from ``percent_remaining`` when present (clamped 0–100), otherwise
from ``(entitlement - remaining) / entitlement``; an ``unlimited`` bucket
reports no used share, and a zero-entitlement bucket that is not unlimited is
reported as ``not_included`` with no used share rather than as 100% used.
``quota_reset_date`` is the next account reset, which is a date or ISO
timestamp; it is attached to every window.

The loader executes this file as a **flat module**: standard library plus
``llm_rosetta.contracts.quota`` only.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

from llm_rosetta.contracts.quota import (
    InBandSignal,
    QuotaProbe,
    QuotaProbeError,
    QuotaWindow,
    vendor_message,
)

#: The endpoint and the credential scheme GitHub accepts for it.
USAGE_URL = "https://api.github.com/copilot_internal/user"
GITHUB_TOKEN_SCHEME = "token"

#: Client fingerprint the Copilot endpoints expect (same values as auth.py;
#: two flat modules cannot share one constant).
COPILOT_VERSION = "0.26.7"
VSCODE_VERSION = "1.104.3"

_WINDOWS: tuple[tuple[str, str], ...] = (
    ("chat", "Chat"),
    ("completions", "Completions"),
    ("premium_interactions", "Premium interactions"),
)


def _number(value: Any) -> float | None:
    """Return *value* as a finite number (numeric strings accepted), else None."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str) and value.strip():
        try:
            number = float(value.strip())
        except ValueError:
            return None
    else:
        return None
    return number if math.isfinite(number) else None


def _reset_at(value: Any) -> datetime | None:
    """Parse ``quota_reset_date`` into an aware UTC datetime, or ``None``.

    GitHub may answer a bare date (``2026-01-01``) or a full timestamp; a
    naive parsed value is treated as UTC because ``QuotaWindow.exhausted``
    compares it with an aware clock.
    """
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _not_included(snapshot: dict[str, Any]) -> bool:
    """True for a bucket this account has no allowance for (0 of 0, not unlimited).

    The live ``free_limited_copilot`` snapshot reports such buckets as
    ``{entitlement: 0, remaining: 0, percent_remaining: 0, unlimited: false}``.
    That is "not included in this plan", not "100% consumed"; reporting it as
    100% used would misdescribe the account.
    """
    if snapshot.get("unlimited") is True:
        return False
    entitlement = _number(snapshot.get("entitlement"))
    remaining = _number(snapshot.get("remaining"))
    return entitlement == 0 and remaining == 0


def _used_percent(snapshot: dict[str, Any]) -> float | None:
    """Return the used share of one snapshot, or ``None`` when not applicable/unknown."""
    if snapshot.get("unlimited") is True or _not_included(snapshot):
        return None
    percent_remaining = _number(snapshot.get("percent_remaining"))
    if percent_remaining is not None:
        return max(0.0, min(100.0, 100.0 - percent_remaining))
    entitlement = _number(snapshot.get("entitlement"))
    remaining = _number(snapshot.get("remaining"))
    if entitlement is not None and entitlement > 0 and remaining is not None:
        return max(0.0, min(100.0, (entitlement - remaining) / entitlement * 100.0))
    return None


class GitHubCopilotQuota:
    """The GitHub Copilot account allowance, read with the GitHub token."""

    id = "github_copilot"
    #: The read needs the GitHub token, not the Copilot model token.
    credential_role = "github"
    default_url = USAGE_URL

    def match(self, base_url: str) -> str | None:
        """Return the GitHub usage endpoint for a Copilot model-plane URL."""
        from urllib.parse import urlparse

        host = (urlparse(base_url or "").hostname or "").lower()
        if host == "githubcopilot.com" or host.endswith(".githubcopilot.com"):
            return USAGE_URL
        if host == "copilot-proxy.githubusercontent.com":
            return USAGE_URL
        return None

    def headers(self, key: str) -> dict[str, str]:
        """Authenticate the GitHub API read with the GitHub token.

        This is the ``githubHeaders`` shape from ``copilot-api``: the GitHub
        token uses the ``token`` scheme, and the same editor fingerprint as the
        Copilot token exchange accompanies it.  The Copilot token is refused
        here with 401, which is why the role is separate.
        """
        return {
            "Authorization": f"{GITHUB_TOKEN_SCHEME} {key}",
            "User-Agent": f"GitHubCopilotChat/{COPILOT_VERSION}",
            "editor-version": f"vscode/{VSCODE_VERSION}",
            "editor-plugin-version": f"copilot-chat/{COPILOT_VERSION}",
            "x-github-api-version": "2025-04-01",
            "x-vscode-user-agent-library-version": "electron-fetch",
        }

    def parse(self, body: Any) -> tuple[str | None, list[QuotaWindow]]:
        """Decode the account snapshots into named allowance windows."""
        if not isinstance(body, dict):
            raise QuotaProbeError("the GitHub usage reply is not an object")
        snapshots = body.get("quota_snapshots")
        if not isinstance(snapshots, dict):
            raise QuotaProbeError(
                "the GitHub usage reply has no 'quota_snapshots' object "
                f"(got {vendor_message(body)})"
            )
        resets_at = _reset_at(body.get("quota_reset_date"))
        windows: list[QuotaWindow] = []
        for key, name in _WINDOWS:
            snapshot = snapshots.get(key)
            if not isinstance(snapshot, dict):
                continue
            unlimited = snapshot.get("unlimited") is True
            not_included = _not_included(snapshot)
            windows.append(
                QuotaWindow(
                    name=name,
                    used_percent=_used_percent(snapshot),
                    span_seconds=None,
                    resets_at=resets_at,
                    # "ok" keeps a valid unlimited bucket from reading as
                    # exhausted.  "not_included" (0 of 0, not unlimited) is a
                    # blocking status word, so QuotaWindow.exhausted is True
                    # for a bucket this plan does not grant; its used_percent
                    # stays None instead of a misleading 100.
                    status=(
                        "ok" if unlimited else ("not_included" if not_included else "")
                    ),
                )
            )
        if not windows:
            raise QuotaProbeError(
                "the GitHub usage reply named no chat, completions or premium window"
            )
        plan = (
            body.get("copilot_plan") or body.get("access_type_sku") or body.get("plan")
        )
        return (plan if isinstance(plan, str) and plan else None), windows

    def describe_error(self, status_code: int, body: Any) -> str:
        """Render a refused usage read for an operator without echoing tokens."""
        detail = vendor_message(body)
        if status_code == 401:
            return (
                "GitHub refused the GitHub token for the usage read (HTTP 401); "
                "sign in again"
            )
        if status_code == 403:
            return f"the account cannot read Copilot usage (HTTP 403): {detail}"
        return f"GitHub usage read failed (HTTP {status_code}): {detail}"

    def inband(self, status_code: int, body: Any) -> InBandSignal | None:
        """Classify only clear rate-limit refusals; never infer a spent plan.

        A 429 is a rate limit.  A 403 is classified only when its wording says
        rate limit or quota, because a 403 also covers authorization refusals
        that another request will not fix.
        """
        if status_code == 429:
            return InBandSignal(
                window=None,
                cooldown_seconds=60,
                reason="GitHub Copilot rate limit (HTTP 429)",
            )
        if status_code == 403:
            text = vendor_message(body).lower()
            if (
                "rate limit" in text
                or "rate-limit" in text
                or "too many requests" in text
            ):
                return InBandSignal(
                    window=None,
                    cooldown_seconds=60,
                    reason="GitHub Copilot rate limit (HTTP 403)",
                )
        return None


PROBES: tuple[QuotaProbe, ...] = (GitHubCopilotQuota(),)
