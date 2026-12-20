"""Codex allowance probe — the same ``/wham/usage`` read OpenAI's own client makes.

The Codex backend reports the plan's windows on the credential the lane
uses, so unlike the SIWC lane this probe reads with the model credential
itself and is not advisory.  Shape, headers and parsing mirror the
``openai_chatgpt`` lane's probe; this copy is self-contained because an
extension may not import another extension.
"""

from __future__ import annotations

import base64
import json
import math
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlparse

USAGE_URL = "https://chatgpt.com/backend-api/wham/usage"
_AUTH_CLAIM = "https://api.openai.com/auth"
_CODEX_VERSION = "0.179.0"


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def _jwt_claims(token: str) -> dict[str, Any]:
    parts = token.split(".")
    if len(parts) != 3:
        return {}
    payload = parts[1]
    try:
        claims = json.loads(
            base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))
        )
    except (ValueError, json.JSONDecodeError):
        return {}
    return claims if isinstance(claims, dict) else {}


def _account_id(token: str) -> str | None:
    auth = _jwt_claims(token).get(_AUTH_CLAIM)
    if isinstance(auth, dict):
        account = auth.get("chatgpt_account_id")
        if isinstance(account, str) and account:
            return account
    return None


class CodexUsageProbe:
    """The ChatGPT plan windows, as the Codex backend reports them."""

    id = "codex"
    default_url = USAGE_URL

    def match(self, base_url: str) -> str | None:
        parsed = urlparse(base_url or "")
        host = (parsed.hostname or "").lower()
        if host == "chatgpt.com" and "/backend-api/codex" in parsed.path:
            return self.default_url
        return None

    def headers(self, key: str) -> dict[str, str]:
        headers = {
            "originator": "codex_cli_rs",
            "User-Agent": f"codex_cli_rs/{_CODEX_VERSION}",
        }
        account = _account_id(key)
        if account:
            headers["chatgpt-account-id"] = account
        return headers

    def parse(self, body: Any) -> tuple[str | None, list[Any]]:
        from llm_rosetta.contracts.quota import QuotaProbeError, QuotaWindow

        if not isinstance(body, dict):
            raise QuotaProbeError("Codex usage reply is not an object")
        rate_limit = body.get("rate_limit")
        if not isinstance(rate_limit, dict):
            raise QuotaProbeError("Codex usage reply has no 'rate_limit' object")
        allowed = rate_limit.get("allowed")
        windows = []
        for key in ("primary_window", "secondary_window"):
            entry = rate_limit.get(key)
            if isinstance(entry, dict):
                windows.append(self._window(entry))
        if not windows:
            raise QuotaProbeError("Codex usage reply named no window")

        credits = body.get("credits")
        has_credits = isinstance(credits, dict) and bool(
            credits.get("has_credits") or credits.get("unlimited")
        )
        if has_credits:
            from dataclasses import replace

            windows = [
                replace(w, status="credits") if w.exhausted else w for w in windows
            ]
        if allowed is False and not has_credits:
            first = windows[0]
            windows[0] = QuotaWindow(
                name=first.name,
                used_percent=first.used_percent,
                span_seconds=first.span_seconds,
                resets_at=first.resets_at,
                status="rate-limited",
            )
        plan = body.get("plan_type")
        return (plan if isinstance(plan, str) else None), windows

    @staticmethod
    def _window(entry: dict[str, Any]) -> Any:
        from llm_rosetta.contracts.quota import QuotaWindow

        span = _number(entry.get("limit_window_seconds"))
        span_seconds = int(span) if span else None
        name = "Allowance"
        if span_seconds:
            if span_seconds % 86400 == 0:
                name = f"{span_seconds // 86400} days"
            elif span_seconds % 3600 == 0:
                name = f"{span_seconds // 3600} hours"
        used = _number(entry.get("used_percent"))
        resets_at = None
        reset_at = _number(entry.get("reset_at"))
        reset_after = _number(entry.get("reset_after_seconds"))
        try:
            if reset_at and reset_at > 0:
                resets_at = datetime.fromtimestamp(reset_at, timezone.utc)
            elif reset_after is not None:
                resets_at = datetime.now(timezone.utc) + timedelta(seconds=reset_after)
        except (OverflowError, OSError, ValueError):
            resets_at = None
        return QuotaWindow(
            name=name,
            used_percent=used,
            span_seconds=span_seconds,
            resets_at=resets_at,
            status="" if entry.get("allowed", True) else "rate-limited",
        )

    def describe_error(self, status_code: int, body: Any) -> str:
        from llm_rosetta.contracts.quota import vendor_message

        message = vendor_message(body)
        if status_code == 401:
            return "the Codex credential does not authenticate (HTTP 401); run `codex login`"
        if status_code == 403:
            return f"the account is not eligible for Codex plan usage (HTTP 403: {message})"
        return f"HTTP {status_code}: {message}"

    def inband(self, status_code: int, body: Any) -> Any | None:
        from llm_rosetta.contracts.quota import InBandSignal

        if status_code != 429:
            return None
        return InBandSignal(
            window=None,
            cooldown_seconds=60,
            reason="Codex plan usage limit exceeded",
        )


PROBES = (CodexUsageProbe(),)
