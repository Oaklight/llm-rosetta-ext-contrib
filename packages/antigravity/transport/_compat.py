"""Lane admission contracts, using core's versions when available.

The extension must remain importable against a released core that predates
bounded admission.  When core exports the contracts they are used unchanged;
otherwise these standard-library fallbacks provide the same shape.  A newer
gateway always supplies the real classes, so its exception handling sees the
same types as the lane raises.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

try:  # pragma: no cover - the branch depends on the installed core
    from llm_rosetta.contracts.transport import LaneSaturatedError
except ImportError:
    LaneSaturatedError = None

try:  # pragma: no cover - the branch depends on the installed core
    from llm_rosetta.contracts import transport as _core_transport
except ImportError:  # pragma: no cover - core itself is required
    _core_transport = None

# A partial context export is not safely compatible.  The host may bind through
# a surviving native function while this module reads a different fallback
# ContextVar.  Keep the complete native triple together or refuse the unsupported
# host explicitly; silently dropping deadlines would weaken cancellation.
_CONTEXT_NAMES = (
    "LaneRequestContext",
    "current_lane_request_context",
    "use_lane_request_context",
)
_NATIVE_CONTEXT = _core_transport is not None and all(
    hasattr(_core_transport, name) for name in _CONTEXT_NAMES
)
SUPPORTS_LANE_REQUEST_CONTEXT = _NATIVE_CONTEXT
if _NATIVE_CONTEXT:
    LaneRequestContext = _core_transport.LaneRequestContext
    current_lane_request_context = _core_transport.current_lane_request_context
    use_lane_request_context = _core_transport.use_lane_request_context
else:
    LaneRequestContext = None
    current_lane_request_context = None
    use_lane_request_context = None

_PARTIAL_CONTEXT = (
    _core_transport is not None
    and not _NATIVE_CONTEXT
    and any(hasattr(_core_transport, name) for name in _CONTEXT_NAMES)
)
if _PARTIAL_CONTEXT:
    raise ImportError(
        "llm_rosetta.contracts.transport has a partial lane request context; "
        "install a core with the complete context contract or one without it"
    )

try:  # Added independently: an intermediate core may not have abandonment.
    from llm_rosetta.contracts.transport import LaneAbandonedError

    SUPPORTS_LANE_ABANDONED = True
except ImportError:
    LaneAbandonedError = None
    SUPPORTS_LANE_ABANDONED = False


if LaneSaturatedError is None:

    class LaneSaturatedError(Exception):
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
            upstream_attempt: str = "unknown",
        ) -> None:
            super().__init__(message)
            if upstream_attempt not in ("not_started", "started", "unknown"):
                raise ValueError(f"invalid upstream_attempt: {upstream_attempt!r}")
            self.reason = "local_capacity"
            self.provider = provider
            self.scope = scope
            self.retry_after = max(1, int(retry_after))
            self.limit = limit
            self.active = active
            self.pending = pending
            self.timed_out = timed_out
            self.upstream_attempt = upstream_attempt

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
                "upstream_attempt": self.upstream_attempt,
            }


if LaneRequestContext is None:

    @dataclass(frozen=True, slots=True)
    class LaneRequestContext:
        """Per-request facts a host lends to a lane for one call."""

        deadline: float | None = None
        is_disconnected: Callable[[], bool] | None = None


if not _NATIVE_CONTEXT:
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
    "SUPPORTS_LANE_ABANDONED",
    "SUPPORTS_LANE_REQUEST_CONTEXT",
    "LaneAbandonedError",
    "LaneRequestContext",
    "LaneSaturatedError",
    "current_lane_request_context",
    "use_lane_request_context",
]
