"""Antigravity quota probe — the plan's windows, read by the vendor's CLI.

The ACP surface says nothing about the account: an ``agy`` turn sends only
token counts, so the gateway cannot learn the plan's allowance from it.  The
CLI itself can print it, though, and the shim declares that command under
``quota.local``:

    agy --gemini_dir <lane_home> usage --output-format json

(agy 1.5.22 added the ``usage`` subcommand; this lane requires agy 1.6.x, so
it never falls back to print mode.)  The command keeps the lane's profile
through the top-level ``--gemini_dir`` flag, so the reading belongs to the
same Google account the lane signs in with.  Its
reply names groups (Gemini models, Claude and GPT models), and each group has
a five-hour and a weekly bucket; every bucket reports ``remaining_fraction``
and ``reset_time``.  This module turns those buckets into windows.

Module scope deliberately imports only the standard library: shims load before
the gateway package, so the contract types are imported inside the methods.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from llm_rosetta.contracts.quota import QuotaWindow

#: The vendor's window key, its display name, and its length.
_WINDOWS = {
    "5h": ("5 hours", 5 * 3600),
    "daily": ("1 day", 24 * 3600),
    "weekly": ("7 days", 7 * 24 * 3600),
}

#: The wrapper around the command's payload.
_COMMAND_DATA = "command"


class AntigravityUsageProbe:
    """The allowance of the Google account ``agy`` is signed in to."""

    id = "antigravity_usage"
    default_url: str | None = None

    def match(self, base_url: str) -> str | None:
        """Recognise an Antigravity lane; it has no HTTP usage endpoint."""
        return ""

    def headers(self, key: str) -> dict[str, str]:
        """The local command sends no request, so it carries no headers."""
        return {}

    def parse(self, body: Any) -> tuple[str | None, list[QuotaWindow]]:
        """Refuse an HTTP read: this vendor is read only through its CLI."""
        from llm_rosetta.contracts.quota import QuotaProbeError

        raise QuotaProbeError(
            "Antigravity's allowance is read by its own CLI, not an HTTP endpoint"
        )

    def parse_local(self, body: Any) -> tuple[str | None, list[QuotaWindow]]:
        """Decode the JSON printed by ``agy usage --output-format json``.

        Args:
            body: The decoded stdout.  The command wraps its payload in
                ``{"status": ..., "command": {"data": {"groups": [...]}}}``;
                a bare ``{"groups": [...]}`` is accepted too.

        Returns:
            ``(None, windows)``, one window per group bucket, named by its
            cadence only ("5 hours", "7 days") so the admin panel can
            translate the label through i18n.  The vendor's group name is
            not rendered.

        Raises:
            QuotaProbeError: The command failed, or its payload named no
                bucket with a remaining share.
        """
        from llm_rosetta.contracts.quota import QuotaProbeError, QuotaWindow
        from llm_rosetta.contracts.quota import parse_iso

        if not isinstance(body, dict):
            raise QuotaProbeError(
                f"the usage command printed {type(body).__name__}, not a JSON object"
            )
        payload = body
        status = payload.get("status")
        if isinstance(status, str) and status and status.upper() != "SUCCESS":
            raise QuotaProbeError(_refusal(payload))
        data = payload.get(_COMMAND_DATA)
        if isinstance(data, dict) and isinstance(data.get("data"), dict):
            data = data["data"]
        groups = data.get("groups") if isinstance(data, dict) else None
        if not isinstance(groups, list):
            groups = payload.get("groups")
        if not isinstance(groups, list):
            raise QuotaProbeError(
                f"the usage command printed no groups (got {_brief(payload)})"
            )

        windows: list[QuotaWindow] = []
        for group in groups:
            if not isinstance(group, dict):
                continue
            group_name = str(
                group.get("name")
                or group.get("displayName")
                or group.get("display_name")
                or ""
            ).strip()
            buckets = group.get("buckets")
            if not isinstance(buckets, list):
                continue
            for bucket in buckets:
                window = _window_of(bucket, group_name, QuotaWindow, parse_iso)
                if window is not None:
                    windows.append(window)
        if not windows:
            raise QuotaProbeError(
                f"the usage command named no allowance window (got {_brief(payload)})"
            )
        return None, windows

    def describe_error(self, status_code: int, body: Any) -> str:
        """Name why an HTTP read refused, which this probe never makes."""
        return (
            "Antigravity's allowance is read by its own CLI, "
            f"not an HTTP endpoint (got HTTP {status_code})"
        )

    def inband(self, status_code: int, body: Any) -> None:
        """This lane exposes no in-band quota signal."""
        return None


def _remaining_of(bucket: dict[str, Any]) -> float | None:
    """The bucket's remaining share in both agy spellings, if measured."""
    for key in ("remaining_fraction", "remainingFraction"):
        value = bucket.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
    nested = bucket.get("remaining")
    if isinstance(nested, dict):
        for key in ("remaining_fraction", "remainingFraction"):
            value = nested.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                return float(value)
        if nested.get("case") == "remainingFraction":
            value = nested.get("value")
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                return float(value)
    return None


def _window_key(bucket: dict[str, Any]) -> str:
    """The bucket's cadence: its ``window`` field, else derived from id/name."""
    explicit = str(bucket.get("window") or "").strip().lower()
    if explicit in _WINDOWS:
        return explicit
    haystack = " ".join(
        str(bucket.get(key) or "")
        for key in (
            "id",
            "bucketId",
            "bucket_id",
            "name",
            "displayName",
            "display_name",
        )
    ).lower()
    if "week" in haystack:
        return "weekly"
    if (
        "five" in haystack
        or "5h" in haystack
        or "5-hour" in haystack
        or "5 hour" in haystack
    ):
        return "5h"
    if "day" in haystack or "daily" in haystack or "1d" in haystack:
        return "daily"
    return explicit


def _window_of(bucket: Any, group: str, window_type: Any, parse_iso: Any) -> Any:
    """One group bucket as a ``QuotaWindow``, or ``None`` if it carries none."""
    if not isinstance(bucket, dict) or bucket.get("disabled") is True:
        return None
    remaining = _remaining_of(bucket)
    if remaining is None:
        return None
    key = _window_key(bucket)
    display, span = _WINDOWS.get(key, (key, None))
    if not display:
        return None
    share = max(0.0, min(1.0, remaining))
    name = display
    reset = bucket.get("reset_time")
    if reset is None:
        reset = bucket.get("resetTime")
    return window_type(
        name=name,
        used_percent=round((1.0 - share) * 100.0, 2),
        span_seconds=span,
        resets_at=parse_iso(reset),
        status="ok",
    )


def _refusal(payload: dict[str, Any]) -> str:
    """The CLI's own words when it reports a failed command."""
    for key in ("response", "error", "message"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return f"the usage command failed: {value.strip()[:300]}"
    return f"the usage command failed (status {payload.get('status')!r})"


def _brief(payload: Any) -> str:
    """A short, secret-free view of a payload for an error message.

    Only the status and the field names are shown.  The values may include
    account or token data, so they never enter the message.
    """
    if not isinstance(payload, dict):
        return f"a {type(payload).__name__}"
    keys = ", ".join(sorted(str(key) for key in payload))[:200]
    status = payload.get("status")
    if status is None:
        return f"keys {keys}"
    return f"status {status!r}, keys {keys}"


PROBES = (AntigravityUsageProbe(),)
