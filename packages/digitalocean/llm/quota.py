"""DigitalOcean Serverless Inference allowance probe — in-band signals only.

The model access key is rejected by the DigitalOcean control plane: the
public API answers ``403`` for ``/v2/account`` and the billing paths, and the
inference API has no usage or balance endpoint.  The only in-band signal is
the rate limit the gateway cannot read (the quota contract hands a probe the
status and body of an *error*, not response headers).  The lane therefore
declares the probe in-band: it is never polled and only classifies an
inference refusal.

An HTTP 429 means a rate or daily token window is spent.  The wording of the
429 body is not documented, so the answer names no window and uses a short
cooldown; the next request after it decides whether the window has reopened.
The 403 "not available for your subscription tier" refusal is deliberately
not a quota signal: it is per model, not per account, and parking the
credential on it would take every other model down with it.

The loader executes this file as a **flat module**: standard library plus
``llm_rosetta.contracts.quota`` only.
"""

from __future__ import annotations

from typing import Any

from llm_rosetta.contracts.quota import (
    InBandSignal,
    QuotaProbe,
    QuotaProbeError,
    vendor_message,
)

_HOST = "inference.do-ai.run"
_COOLDOWN_SECONDS = 60


class DigitalOceanProbe:
    """Classify a 429 from Serverless Inference; there is nothing to poll."""

    id = "digitalocean"
    default_url = None

    def match(self, base_url: str) -> str | None:
        # "" = recognised, but no keyed usage endpoint.
        return "" if _HOST in base_url else None

    def headers(self, key: str) -> dict[str, str]:
        return {}

    def parse(self, body: Any) -> tuple[str | None, list[Any]]:
        raise QuotaProbeError(
            "DigitalOcean Serverless Inference exposes no usage endpoint for a model access key"
        )

    def describe_error(self, status_code: int, body: Any) -> str:
        return f"HTTP {status_code}: {vendor_message(body)}"

    def inband(self, status_code: int, body: Any) -> InBandSignal | None:
        if status_code != 429:
            return None
        return InBandSignal(
            window=None,
            cooldown_seconds=_COOLDOWN_SECONDS,
            reason="DigitalOcean Serverless Inference rate or daily token limit reached",
        )


PROBES: tuple[QuotaProbe, ...] = (DigitalOceanProbe(),)
