"""Quota probe for the Claude Code CLI lane.

A direct CLI lane has no usage endpoint: the subscription lives in the CLI's
own login store, and the gateway never sees the token.  Claude Code answers
the plan-limit question itself over its stream-json protocol.  A
``get_usage`` control request on stdin makes the CLI fetch the account's
windows with the login it already holds and answer a ``control_response``
whose ``rate_limits`` body is the same shape ``/api/oauth/usage`` returns.
It sends no Messages request, so the read costs no inference.  (This is the
method Hermes' Claude Subscription DirectSDK plugin uses.)

The shim declares the command that runs the probe under ``quota.local``; this
module decodes its one JSON line.  Window names match
``transport/acp/usage.py`` so this lane and the gateway's ACP lanes render the
same card.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

from llm_rosetta.contracts.quota import QuotaProbeError, QuotaWindow

#: Fixed window labels and lengths, in the gateway ACP decoder's spelling.
_FIXED_WINDOWS: dict[str, tuple[str, int]] = {
    "session": ("5 hours", 5 * 3600),
    "weekly_all": ("7 days", 7 * 86400),
    "five_hour": ("5 hours", 5 * 3600),
    "seven_day": ("7 days", 7 * 86400),
    "seven_day_opus": ("Opus week", 7 * 86400),
    "seven_day_sonnet": ("Sonnet week", 7 * 86400),
}

#: The legacy top-level windows, read only when the body has no ``limits``.
_LEGACY_WINDOWS = ("five_hour", "seven_day", "seven_day_opus", "seven_day_sonnet")

_NO_SUBSCRIPTION = (
    "the Claude Code CLI reports no claude.ai subscription login: its stored "
    "login is API-key or cloud-billed, so it carries no plan windows"
)


def _percent(value: Any) -> float | None:
    """A finite share as 0-100, or ``None``.

    ``percent`` is already 0-100.  A legacy ``utilization`` is treated as a
    fraction only strictly between 0 and 1: ``0.02`` is two percent, but a
    bare ``1`` is one percent, not a spent window.  This is the rule Hermes
    settled for the same body.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number):
        return None
    if 0.0 < number < 1.0:
        number *= 100.0
    return max(0.0, min(100.0, number))


def _reset(value: Any) -> datetime | None:
    """Parse the window's ISO reset time, tolerating a ``Z`` suffix."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _scoped_model(entry: dict[str, Any]) -> str | None:
    """The model name a ``weekly_scoped`` limit applies to, if it names one."""
    scope = entry.get("scope")
    model = scope.get("model") if isinstance(scope, dict) else None
    if not isinstance(model, dict):
        return None
    name = model.get("display_name") or model.get("id")
    if isinstance(name, str) and name.strip():
        return name.strip()
    return None


def windows_of(rate_limits: dict[str, Any]) -> list[QuotaWindow]:
    """The allowance windows a ``rate_limits`` body reports.

    ``limits[]`` is the current source; the legacy top-level windows are read
    only when it is absent, so a body that carries both is not counted twice.
    """
    windows: list[QuotaWindow] = []
    seen: set[str] = set()
    limits = rate_limits.get("limits")
    if isinstance(limits, list):
        for entry in limits:
            if not isinstance(entry, dict):
                continue
            used = _percent(entry.get("percent"))
            if used is None:
                continue
            kind = entry.get("kind")
            if kind == "weekly_scoped":
                model = _scoped_model(entry)
                if model is None:
                    continue
                name, span = f"{model} week", 7 * 86400
            else:
                fixed = _FIXED_WINDOWS.get(str(kind))
                if fixed is None:
                    continue
                name, span = fixed
            if name in seen:
                continue
            seen.add(name)
            windows.append(
                QuotaWindow(
                    name=name,
                    used_percent=used,
                    span_seconds=span,
                    resets_at=_reset(entry.get("resets_at")),
                )
            )
    if windows:
        return windows
    for key in _LEGACY_WINDOWS:
        spec = rate_limits.get(key)
        if not isinstance(spec, dict):
            continue
        used = _percent(spec.get("utilization"))
        if used is None:
            continue
        name, span = _FIXED_WINDOWS[key]
        if name in seen:
            continue
        seen.add(name)
        windows.append(
            QuotaWindow(
                name=name,
                used_percent=used,
                span_seconds=span,
                resets_at=_reset(spec.get("resets_at")),
            )
        )
    return windows


def _answer_of(body: Any) -> tuple[dict[str, Any], str | None]:
    """The ``rate_limits`` mapping and plan name from a printed answer.

    Accepts either the ``control_response`` line the CLI prints or a raw
    usage body, so a future HTTP read could share the decoder.

    Raises:
        QuotaProbeError: The answer is not a usage answer, or the CLI refused.
    """
    if not isinstance(body, dict):
        raise QuotaProbeError("Claude Code's usage answer is not a JSON object")
    if body.get("type") == "control_response":
        response = body.get("response")
        if not isinstance(response, dict):
            raise QuotaProbeError("Claude Code's control response has no payload")
        if response.get("subtype") != "success":
            detail = response.get("error") or response.get("subtype") or "refused"
            raise QuotaProbeError(f"Claude Code refused the usage request: {detail}")
        body = response.get("response")
        if not isinstance(body, dict):
            raise QuotaProbeError("Claude Code's control response has no usage body")
    limits = body.get("rate_limits")
    if isinstance(limits, dict):
        plan = body.get("subscription_type")
        return limits, plan if isinstance(plan, str) and plan else None
    if body.get("rate_limits_available") is False:
        raise QuotaProbeError(_NO_SUBSCRIPTION)
    plan = body.get("plan")
    return body, plan if isinstance(plan, str) and plan else None


class ClaudeCliUsageProbe:
    """The account allowance Claude Code reports for its own login."""

    id = "claude-get-usage"
    #: No HTTP endpoint: the shim reads it through ``quota.local``.
    default_url: str | None = None

    def match(self, base_url: str) -> str | None:
        """Never claim an HTTP lane; this probe is local-only."""
        return None

    def headers(self, key: str) -> dict[str, str]:
        return {}

    def parse(self, body: Any) -> tuple[str | None, list[QuotaWindow]]:
        return self.parse_local(body)

    def parse_local(self, body: Any) -> tuple[str | None, list[QuotaWindow]]:
        """Decode the JSON that ``quota.local`` printed.

        Raises:
            QuotaProbeError: The CLI refused, has no subscription login, or
                reported no window this gateway can read.
        """
        limits, plan = _answer_of(body)
        windows = windows_of(limits)
        if not windows:
            raise QuotaProbeError(
                "Claude Code reported no plan window the gateway can read"
            )
        return plan, windows

    def describe_error(self, status_code: int, body: Any) -> str:
        return f"Claude Code's usage read failed (HTTP {status_code})"

    def inband(self, status_code: int, body: Any) -> None:
        """No in-band classifier: the transport already maps the headers."""
        return None


PROBES = (ClaudeCliUsageProbe(),)
