"""The lane-capacity contract, from core when it has it.

An installed extension may run against the core its release pins, which is
one minor behind the gateway that introduced the capacity contract.  The
names below are the contract's; when core exports them they are used
unchanged, so a gateway sees the same class the lane raises.  The local
fallback keeps the extension importable and testable against an older core.
It cannot be the class a newer gateway catches, so a gateway new enough to
map ``local_capacity`` always supplies the real one.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from llm_rosetta.contracts.transport import UpstreamConnectionError

try:  # pragma: no cover - which branch runs depends on the installed core
    from llm_rosetta.contracts.transport import (
        LaneRequestContext,
        LaneSaturatedError,
        current_lane_request_context,
        use_lane_request_context,
    )
except ImportError:

    class LaneSaturatedError(UpstreamConnectionError):
        """The local lane cannot admit this request right now."""

        def __init__(
            self,
            message: str,
            *,
            provider: str = "",
            scope: str = "provider",
            retry_after: int = 1,
            limit: int = 0,
            active: int = 0,
            pending: int = 0,
            timed_out: bool = False,
        ) -> None:
            super().__init__(message)
            self.reason = "local_capacity"
            self.provider = provider
            self.scope = scope
            self.retry_after = max(1, int(retry_after))
            self.limit = limit
            self.active = active
            self.pending = pending
            self.timed_out = timed_out

        def retry_after_header(self) -> str:
            """The ``Retry-After`` value this refusal carries."""
            return str(self.retry_after)

        def as_profile(self) -> dict[str, Any]:
            """The facts a request log may carry."""
            return {
                "reason": self.reason,
                "scope": self.scope,
                "provider": self.provider,
                "retry_after": self.retry_after,
                "limit": self.limit,
                "active": self.active,
                "pending": self.pending,
                "timed_out": self.timed_out,
            }

    @dataclass(frozen=True, slots=True)
    class LaneRequestContext:
        """Per-request facts a host lends to a lane for one call."""

        deadline: float | None = None
        is_disconnected: Callable[[], bool] | None = None

    _LANE_REQUEST_CONTEXT: ContextVar[LaneRequestContext | None] = ContextVar(
        "llm_rosetta_lane_request_context", default=None
    )

    def current_lane_request_context() -> LaneRequestContext | None:
        """Return the host's context for the current lane call, if any."""
        return _LANE_REQUEST_CONTEXT.get()

    @contextmanager
    def use_lane_request_context(
        context: LaneRequestContext | None,
    ) -> Iterator[None]:
        """Bind *context* for one lane call, restoring the previous after."""
        token = _LANE_REQUEST_CONTEXT.set(context)
        try:
            yield
        finally:
            _LANE_REQUEST_CONTEXT.reset(token)


__all__ = [
    "LaneRequestContext",
    "LaneSaturatedError",
    "current_lane_request_context",
    "use_lane_request_context",
]
