"""Cloudflare Workers AI allowance — in-band signals only.

Workers AI has no keyed endpoint for the remaining daily neurons.  The usage
fields live on each inference response (``usage.neurons``) and the remaining
allowance is visible only in the dashboard and in the GraphQL analytics
dataset, which answers ``not authorized for that account`` to a Workers AI
token that does not hold an account-analytics permission (verified
2026-12-20).  The free allocation is 10,000 neurons per day, resetting at
00:00 UTC (pricing docs, read 2026-12-20).

So the probe is declared ``in_band``: never polled; it only classifies an
inference refusal.  HTTP 429 with code 3036 ("You have used up your daily free
allocation of 10,000 neurons") means the daily window is spent; the cooldown
runs to the next 00:00 UTC.  Any other 429 gets a short cooldown.

The loader executes this file as a **flat module**: standard library plus
``llm_rosetta.contracts.quota`` only.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

from llm_rosetta.contracts.quota import (
    InBandSignal,
    QuotaProbe,
    QuotaProbeError,
    vendor_message,
)

_HOST = "api.cloudflare.com"
_GENERIC_COOLDOWN_SECONDS = 60


def _seconds_until_utc_midnight(now: datetime | None = None) -> int:
    now = now or datetime.now(timezone.utc)
    tomorrow = (now + timedelta(days=1)).date()
    midnight = datetime(tomorrow.year, tomorrow.month, tomorrow.day, tzinfo=timezone.utc)
    return max(1, int((midnight - now).total_seconds()))


def _body_text(body: Any) -> str:
    if isinstance(body, str):
        return body
    try:
        return json.dumps(body)
    except (TypeError, ValueError):
        return str(body)


class CloudflareWorkersAIProbe:
    """Classify a Workers AI refusal; there is nothing to poll."""

    id = "cloudflare_workers_ai"
    default_url = None

    def match(self, base_url: str) -> str | None:
        # "" = recognised, but no keyed usage endpoint exists.
        return "" if _HOST in base_url else None

    def headers(self, key: str) -> dict[str, str]:
        return {}

    def parse(self, body: Any) -> tuple[str | None, list[Any]]:
        raise QuotaProbeError(
            "Workers AI exposes no keyed usage endpoint; "
            "neuron usage is visible in the per-response usage object and the dashboard"
        )

    def describe_error(self, status_code: int, body: Any) -> str:
        return f"HTTP {status_code}: {vendor_message(body)}"

    def inband(self, status_code: int, body: Any) -> InBandSignal | None:
        if status_code != 429:
            return None
        text = _body_text(body).lower()
        if "3036" in text or "daily free allocation" in text:
            return InBandSignal(
                window="daily",
                cooldown_seconds=_seconds_until_utc_midnight(),
                reason="Workers AI daily free allocation exhausted (10,000 neurons/day, resets 00:00 UTC)",
            )
        return InBandSignal(
            window=None,
            cooldown_seconds=_GENERIC_COOLDOWN_SECONDS,
            reason="Workers AI rate limit or capacity refusal",
        )


PROBES: tuple[QuotaProbe, ...] = (CloudflareWorkersAIProbe(),)
