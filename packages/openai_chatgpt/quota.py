"""The plan lane's allowance probe — the Codex backend's usage endpoint.

The plan route meters the same account windows the Codex backend reports.
The probe moved here from core's ``openai`` vendor in llm-rosetta 0.14
(#1660); no copy remains in core.  It keeps its ``openai_codex`` id, so a
config that names ``quota.probe: openai_codex`` still resolves.

This shim declares ``in_band: true``, which means the probe is loaded for its
refusal classifier and never polled — there is no usage endpoint the
application may read.
"""

from __future__ import annotations

import base64
import json
import math
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

if TYPE_CHECKING:
    from llm_rosetta.contracts.quota import InBandSignal, QuotaWindow
    from llm_rosetta.contracts.quota import QuotaProbe


def _jwt_claims(token: str) -> dict[str, Any]:
    """Decode a JWT payload without verifying it.

    The token comes from the operator's own credential store and is only read
    to find the account id the usage endpoint needs; signature verification
    happens upstream when the token is used.
    """
    parts = token.split(".")
    if len(parts) != 3:
        return {}
    payload = parts[1]
    padding = "=" * (-len(payload) % 4)
    try:
        claims = json.loads(base64.urlsafe_b64decode(payload + padding))
    except (ValueError, json.JSONDecodeError):
        return {}
    return claims if isinstance(claims, dict) else {}


def _number(value: Any) -> float | None:
    """Return a finite JSON number, or ``None`` for a bool, string or non-finite."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


class OpenAICodexProbe:
    """ChatGPT plan windows as the Codex backend reports them."""

    id = "openai_codex"
    USAGE_URL = "https://chatgpt.com/backend-api/wham/usage"
    default_url = USAGE_URL
    _AUTH_CLAIM = "https://api.openai.com/auth"

    def match(self, base_url: str) -> str | None:
        parsed = urlparse(base_url)
        host = (parsed.hostname or "").lower()
        if host == "chatgpt.com" and "/backend-api" in parsed.path:
            return self.USAGE_URL
        return None

    def headers(self, key: str) -> dict[str, str]:
        auth = _jwt_claims(key).get(self._AUTH_CLAIM)
        if isinstance(auth, dict):
            account_id = auth.get("chatgpt_account_id")
            if isinstance(account_id, str) and account_id:
                return {"chatgpt-account-id": account_id}
        return {}

    def parse(self, body: Any) -> tuple[str | None, list[QuotaWindow]]:
        from dataclasses import replace

        from llm_rosetta.contracts.quota import QuotaWindow
        from llm_rosetta.contracts.quota import QuotaProbeError, vendor_message

        if not isinstance(body, dict):
            raise QuotaProbeError("Codex usage reply is not an object")
        rate_limit = body.get("rate_limit")
        if not isinstance(rate_limit, dict):
            raise QuotaProbeError(
                "Codex usage reply has no 'rate_limit' object "
                f"(got {vendor_message(body)})"
            )
        allowed = rate_limit.get("allowed")
        windows: list[QuotaWindow] = []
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
            # A spent plan window does not stop the account when credits
            # carry the next turn: the vendor's own composer stays open.
            windows = [
                replace(window, status="credits") if window.exhausted else window
                for window in windows
            ]
        if allowed is False and not has_credits:
            # ``allowed: false`` is the authoritative "this account cannot
            # serve now" flag.  It can arrive with a percent below 100, so it
            # must not be derived from the share.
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
    def _window(entry: dict[str, Any]) -> QuotaWindow:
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
            return "the plan's access token does not authenticate (HTTP 401)"
        if status_code == 403:
            return f"the account is not eligible for plan usage (HTTP 403: {message})"
        return f"HTTP {status_code}: {message}"

    def inband(self, status_code: int, body: Any) -> InBandSignal | None:
        from llm_rosetta.contracts.quota import InBandSignal
        from llm_rosetta.contracts.quota import vendor_message

        if status_code not in (429, 403):
            return None
        text = vendor_message(body).lower()
        if "subscription_sharing_usage_limit_exceeded" in text or status_code == 429:
            return InBandSignal(
                window=None,
                cooldown_seconds=60,
                reason="ChatGPT plan usage limit exceeded",
            )
        return None


def _twin_parts(credential: str) -> dict[str, str]:
    """Decode the composite Codex credential ``auth.py`` mints for the twin read.

    Raises :class:`QuotaProbeError` when it is not one: an ill-formed twin
    read must fail closed, not fall through to an unauthenticated request.
    """
    from llm_rosetta.contracts.quota import QuotaProbeError

    try:
        doc = json.loads(credential)
    except ValueError:
        raise QuotaProbeError("the Codex credential is not readable JSON") from None
    if not isinstance(doc, dict):
        raise QuotaProbeError("the Codex credential is not an object")
    access = doc.get("access_token")
    if not isinstance(access, str) or not access:
        raise QuotaProbeError("the Codex credential carries no access token")
    client_id = doc.get("siwc_client_id")
    if not isinstance(client_id, str) or not client_id:
        # The twin check cannot run without the client id this sign-in was
        # issued for; showing another account's windows is worse than none.
        raise QuotaProbeError(
            "this sign-in's client id is unknown, so the twin cannot be confirmed"
        )
    account_id = doc.get("account_id")
    return {
        "access_token": access,
        "account_id": account_id if isinstance(account_id, str) else "",
        "siwc_client_id": client_id,
    }


class OpenAIChatGPTTwinProbe(OpenAICodexProbe):
    """The plan's windows, read with the Codex sign-in of the same account.

    The SIWC token itself is refused by every usage endpoint (verified live
    2026-12-20), so the reading goes through the Codex app's sign-in to the
    same ChatGPT account — the same pairing magpie uses.  Two calls, both
    against ``chatgpt.com/backend-api``: first ``GET /wham/usage/chatpass/apps``
    lists the apps this account let in; the SIWC client id must appear in it
    exactly once before any window is read, otherwise the Codex account may be
    a different ChatGPT account and its windows are not this lane's.  Then
    ``GET /wham/usage`` — the same read :class:`OpenAICodexProbe` parses.

    The gateway asks for the ``codex`` credential (see ``auth.py``), never
    refreshes it, and treats the reading as advisory because the role is not
    the model credential.  No Codex sign-in, or no unique twin, is an honest
    "not read", never another account's numbers.
    """

    id = "openai_chatgpt_twin"
    credential_role = "codex"

    def headers(self, credential: str) -> dict[str, str]:
        try:
            parts = _twin_parts(credential)
        except Exception:
            return {}
        headers = {
            "Authorization": f"Bearer {parts['access_token']}",
            "originator": "codex_cli_rs",
        }
        if parts["account_id"]:
            headers["chatgpt-account-id"] = parts["account_id"]
        return headers

    async def fetch(self, read: Any, credential: str, url: str) -> Any:
        from llm_rosetta.contracts.quota import QuotaProbeError, ProbeRefused

        parts = _twin_parts(credential)
        base = url.split("/wham/usage", 1)[0]
        status, body = await read(f"{base}/wham/usage/chatpass/apps")
        if status != 200:
            raise ProbeRefused(status, body)
        items = body.get("items") if isinstance(body, dict) else None
        ids = (
            [item.get("id") for item in items if isinstance(item, dict)]
            if isinstance(items, list)
            else []
        )
        matches = ids.count(parts["siwc_client_id"])
        if matches == 0:
            raise QuotaProbeError(
                "the Codex sign-in is not the same ChatGPT account as this "
                "sign-in; no allowance is shown"
            )
        if matches != 1:
            raise QuotaProbeError(
                "this sign-in matches the Codex sign-in more than once; not reading"
            )
        status, body = await read(url)
        if status != 200:
            raise ProbeRefused(status, body)
        return self.parse(body)


PROBES: tuple[QuotaProbe, ...] = (OpenAICodexProbe(), OpenAIChatGPTTwinProbe())
