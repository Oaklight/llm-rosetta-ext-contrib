"""ModelScope API-Inference allowance probe — in-band signals only.

API-Inference has no usage endpoint: the per-user daily budget and the
per-model share of it are not readable through a keyed GET.  The quota
contract hands a probe the status and body of an error, not response headers,
so the rate-limit headers the gateway sends cannot be read here either.  The
lane is therefore declared ``in_band``: this probe is never polled and only
classifies an inference refusal.

An HTTP 429 means a window is spent.  The wording is not documented in a form
this probe can rely on, so the answer names no window and uses a short
cooldown; the next request after it decides whether the window has reopened.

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

_HOST = "api-inference.modelscope.cn"
_COOLDOWN_SECONDS = 60


class ModelScopeProbe:
    """Classify a 429 from API-Inference; there is nothing to poll."""

    id = "modelscope"
    default_url = None

    def match(self, base_url: str) -> str | None:
        # "" = recognised, but no keyed usage endpoint.
        return "" if _HOST in base_url else None

    def headers(self, key: str) -> dict[str, str]:
        return {}

    def parse(self, body: Any) -> tuple[str | None, list[Any]]:
        raise QuotaProbeError("ModelScope API-Inference exposes no usage endpoint")

    def describe_error(self, status_code: int, body: Any) -> str:
        return f"HTTP {status_code}: {vendor_message(body)}"

    def inband(self, status_code: int, body: Any) -> InBandSignal | None:
        if status_code != 429:
            return None
        return InBandSignal(
            window=None,
            cooldown_seconds=_COOLDOWN_SECONDS,
            reason="ModelScope API-Inference rate or daily limit reached",
        )


PROBES: tuple[QuotaProbe, ...] = (ModelScopeProbe(),)
