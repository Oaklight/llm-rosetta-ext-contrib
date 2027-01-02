"""Bounded, resource-aware admission for the ``antigravity_acp`` lane.

An admitted turn holds its local agent processes for its whole life.  Fixed
operator caps and an optional shared elastic target bound those processes
together.  The queue is bounded, cancellable and deadline-aware; a waiter is
granted only when its provider, conversation and shared process budget all
have room.

Automatic capacity changes only future grants.  Existing processes are never
killed to make the active count fit a lower target.  Upstream throttling is
not an input to this local resource controller.
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from ._compat import SUPPORTS_LANE_ABANDONED, LaneAbandonedError, LaneSaturatedError
from .resources import ResourceController


class _ClientDisconnected(Exception):
    """Internal: the client left while this turn was queued."""


#: Queue-wait and stage samples kept per lane.  Bounded: this is a live
#: distribution, not a history.
SAMPLE_LIMIT = 256


@dataclass(eq=False)
class _Waiter:
    """One queued turn, in arrival order within its provider."""

    provider: str
    session: str
    enqueued_at: float
    future: asyncio.Future[bool]
    granted: bool = False
    cancelled: bool = False
    released: bool = False


@dataclass
class _ProviderGate:
    """The live slots and conversation gates of one configured provider."""

    limit: int | None
    active: int = 0
    pending: int = 0
    elastic: bool = False
    session_active: dict[str, int] = field(default_factory=dict)


@dataclass
class _Counters:
    """Cumulative admission outcomes since the transport was built."""

    admitted: int = 0
    released: int = 0
    rejected: int = 0
    timed_out: int = 0
    cancelled: int = 0
    abandoned: int = 0
    queue_wait_ms: deque[float] = field(
        default_factory=lambda: deque(maxlen=SAMPLE_LIMIT)
    )

    def snapshot(self) -> dict[str, Any]:
        """JSON-safe counters and the queue-wait distribution."""
        return {
            "admitted": self.admitted,
            "released": self.released,
            "rejected": self.rejected,
            "timed_out": self.timed_out,
            "cancelled": self.cancelled,
            "abandoned": self.abandoned,
            "queue_wait_ms": _distribution(self.queue_wait_ms),
        }


class _Permit:
    """One admitted turn's slots, returned exactly once."""

    __slots__ = ("_admission", "_provider", "_released", "_session", "queue_wait_ms")

    def __init__(
        self,
        admission: _Admission,
        provider: str,
        queue_wait_ms: float,
        session: str = "",
    ) -> None:
        self._admission = admission
        self._provider = provider
        self._session = session
        self._released = False
        self.queue_wait_ms = queue_wait_ms

    def release(self) -> None:
        """Return the slots; a second call is a no-op."""
        if self._released:
            return
        self._released = True
        self._admission._release(self._provider, self._session)


def _distribution(values: Any) -> dict[str, Any]:
    """Count/average/p50/p95/max over a bounded sample."""
    samples = sorted(float(value) for value in values)
    if not samples:
        return {"count": 0, "avg_ms": 0.0, "p50_ms": 0.0, "p95_ms": 0.0, "max_ms": 0.0}

    def percentile(q: float) -> float:
        pos = (len(samples) - 1) * q
        low = int(pos)
        high = min(len(samples) - 1, low + 1)
        return samples[low] + (samples[high] - samples[low]) * (pos - low)

    return {
        "count": len(samples),
        "avg_ms": round(sum(samples) / len(samples), 2),
        "p50_ms": round(percentile(0.5), 2),
        "p95_ms": round(percentile(0.95), 2),
        "max_ms": round(samples[-1], 2),
    }


class _Admission:
    """Process slots and bounded waiting for one transport instance."""

    def __init__(self, resources: ResourceController | None = None) -> None:
        self._providers: dict[str, _ProviderGate] = {}
        self._provider_order: list[str] = []
        self._global_limits: dict[str, int] = {}
        self._global_limit = 0
        self._global_active = 0
        self._pending_total = 0
        self._waiters: deque[_Waiter] = deque()
        self._last_granted_provider: str | None = None
        self._resources = resources
        self._resource_enabled = False
        self._resource_limit = 1
        self.counters = _Counters()

    # -- configuration ---------------------------------------------------

    def configure(
        self,
        provider: str,
        *,
        limit: int | None,
        global_limit: int,
        elastic: bool = True,
    ) -> None:
        """Apply current limits and wake anyone who now fits.

        ``limit=None`` means no separate provider cap.  The shared elastic
        target still applies when this transport has resource monitoring.
        """
        gate = self._providers.get(provider)
        if gate is None:
            gate = _ProviderGate(limit=limit, elastic=elastic)
            self._providers[provider] = gate
            self._provider_order.append(provider)
        else:
            gate.limit = limit
            gate.elastic = elastic
        self._resource_enabled = self._resources is not None and any(
            candidate.elastic for candidate in self._providers.values()
        )
        if global_limit > 0:
            self._global_limits[provider] = global_limit
        else:
            self._global_limits.pop(provider, None)
        positive = [value for value in self._global_limits.values() if value > 0]
        self._global_limit = min(positive) if positive else 0
        if self._resource_enabled and self._resources is not None:
            self._resource_limit = self._resources.limit(
                queue_pressure=bool(self._waiters)
            )
        self._drain()

    def sample_resources(self) -> int | None:
        """Return a newly sampled target without mutating queue state.

        This method may run in a worker thread.  The event loop applies the
        returned target through :meth:`apply_resource_limit`.
        """
        if not self._resource_enabled or self._resources is None:
            return None
        return self._resources.limit(queue_pressure=bool(self._waiters))

    def apply_resource_limit(self, limit: int | None) -> None:
        """Apply a sampled target on the event loop and wake eligible waiters."""
        if limit is None or not self._resource_enabled:
            return
        previous = self._resource_limit
        self._resource_limit = max(0, limit)
        if self._resource_limit != previous:
            self._drain()

    def refresh_resources(self) -> None:
        """Sample and apply on the current event loop (tests and embedders)."""
        self.apply_resource_limit(self.sample_resources())

    # -- admission -------------------------------------------------------

    def _effective_global_limit(self) -> int:
        limits = [self._global_limit] if self._global_limit > 0 else []
        if self._resource_enabled:
            if self._resource_limit == 0:
                return 0
            limits.append(self._resource_limit)
        return min(limits) if limits else 0

    def _has_global_room(self) -> bool:
        if self._global_limit > 0 and self._global_active >= self._global_limit:
            return False
        return not self._resource_enabled or self._global_active < self._resource_limit

    @staticmethod
    def _has_provider_room(gate: _ProviderGate, session: str) -> bool:
        if gate.limit is not None and gate.active >= gate.limit:
            return False
        return not session or gate.session_active.get(session, 0) == 0

    def _take(self, provider: str, session: str) -> None:
        gate = self._providers[provider]
        gate.active += 1
        if session:
            gate.session_active[session] = gate.session_active.get(session, 0) + 1
        self._global_active += 1
        self._last_granted_provider = provider
        self.counters.admitted += 1

    def _abandonment_error(self, message: str) -> BaseException:
        """The exception appropriate to the installed host contract."""
        if SUPPORTS_LANE_ABANDONED:
            self.counters.abandoned += 1
            return LaneAbandonedError(message)
        self.counters.cancelled += 1
        return asyncio.CancelledError(message)

    def _disconnected(self, predicate: Any) -> bool:
        """Whether the host reports abandonment, preserving predicate errors."""
        return predicate is not None and predicate()

    async def acquire(
        self,
        provider: str,
        *,
        limit: int | None,
        global_limit: int,
        max_pending: int,
        global_max_pending: int,
        timeout: float | None,
        deadline: float | None,
        is_disconnected: Any = None,
        session: str = "",
        elastic: bool = True,
    ) -> _Permit:
        """Wait for process and conversation slots within the request budget.

        Args:
            provider: The configured provider entry asking for a slot.
            limit: Its hard process cap; ``None`` leaves only shared capacity.
            global_limit: The explicit transport-wide hard cap; zero disables it.
            max_pending: The provider's waiting-room cap; zero refuses immediately.
            global_max_pending: The transport's waiting-room cap.
            timeout: Optional fixed queue wait. ``None`` uses only *deadline*,
                caller cancellation and disconnect polling.
            deadline: Monotonic time by which the request must have a slot.
            is_disconnected: Polled while queued; true abandons the wait.
            session: Derived conversation id; equal ids serialize per provider.
            elastic: Whether this provider participates in automatic capacity.

        Returns:
            The permit to hold until the child has stopped.

        Raises:
            LaneSaturatedError: The queue is full or the wait expired.
            LaneAbandonedError: The host reported client abandonment, when the
                installed contract provides it.
            asyncio.CancelledError: The caller's task was cancelled, or the host
                reported abandonment on an older contract; nothing is held.
        """
        if self._disconnected(is_disconnected):
            raise self._abandonment_error("client disconnected before admission")
        if limit is None and not elastic:
            limit = 1
        self.configure(
            provider, limit=limit, global_limit=global_limit, elastic=elastic
        )
        if self._resource_enabled and self._resources is not None:
            self._resource_limit = self._resources.limit(
                queue_pressure=bool(self._waiters) or not self._has_global_room()
            )
        gate = self._providers[provider]
        started = time.monotonic()
        wait_s = float("inf") if timeout is None else max(0.0, float(timeout))
        if deadline is not None:
            wait_s = min(wait_s, max(0.0, deadline - started))

        # A new arrival never bypasses an older waiter.  The drain below can
        # still grant another provider immediately when that waiter is blocked.
        if (
            not self._waiters
            and self._has_provider_room(gate, session)
            and self._has_global_room()
        ):
            self._take(provider, session)
            self.counters.queue_wait_ms.append(0.0)
            return _Permit(self, provider, 0.0, session)

        if wait_s <= 0:
            self.counters.rejected += 1
            raise self._saturated(
                provider, gate, scope=self._full_scope(gate, session), timed_out=True
            )
        if max_pending <= 0 or gate.pending >= max_pending:
            self.counters.rejected += 1
            raise self._saturated(provider, gate, scope=self._full_scope(gate, session))
        if global_max_pending > 0 and self._pending_total >= global_max_pending:
            self.counters.rejected += 1
            raise self._saturated(provider, gate, scope="global")

        loop = asyncio.get_running_loop()
        waiter = _Waiter(
            provider=provider,
            session=session,
            enqueued_at=started,
            future=loop.create_future(),
        )
        wait_task = asyncio.ensure_future(waiter.future)
        self._waiters.append(waiter)
        gate.pending += 1
        self._pending_total += 1
        self._drain()
        if waiter.granted:
            try:
                disconnected = self._disconnected(is_disconnected)
            except BaseException:
                self._abandon(waiter)
                raise
            if disconnected:
                self._abandon(waiter)
                raise self._abandonment_error("client disconnected after admission")
            return self._granted(waiter, started)
        try:
            # The grant future is awaited as its own task so caller
            # cancellation is delivered exactly once.  A grant racing either
            # outcome is returned by ``_abandon`` instead of leaking a slot.
            expires = started + wait_s
            while not waiter.granted:
                remaining = expires - time.monotonic()
                if remaining <= 0:
                    break
                slice_s = remaining if is_disconnected is None else min(remaining, 0.2)
                done, _pending = await asyncio.wait({wait_task}, timeout=slice_s)
                if waiter.granted or wait_task in done:
                    if self._disconnected(is_disconnected):
                        raise _ClientDisconnected
                    break
                if self._disconnected(is_disconnected):
                    raise _ClientDisconnected
        except _ClientDisconnected:
            self._abandon(waiter)
            wait_task.cancel()
            raise self._abandonment_error("client disconnected while queued") from None
        except asyncio.CancelledError:
            self._abandon(waiter)
            wait_task.cancel()
            self.counters.cancelled += 1
            raise
        except BaseException:
            self._abandon(waiter)
            wait_task.cancel()
            raise
        if waiter.granted:
            try:
                disconnected = self._disconnected(is_disconnected)
            except BaseException:
                self._abandon(waiter)
                raise
            if disconnected:
                self._abandon(waiter)
                raise self._abandonment_error("client disconnected after admission")
            return self._granted(waiter, started)
        self._abandon(waiter)
        self.counters.timed_out += 1
        raise self._saturated(
            provider, gate, scope=self._full_scope(gate, session), timed_out=True
        )

    def _granted(self, waiter: _Waiter, started: float) -> _Permit:
        waited_ms = (time.monotonic() - started) * 1000
        self.counters.queue_wait_ms.append(waited_ms)
        return _Permit(self, waiter.provider, waited_ms, waiter.session)

    def _full_scope(self, gate: _ProviderGate, session: str = "") -> str:
        if not self._has_provider_room(gate, session):
            return "provider"
        return "global" if not self._has_global_room() else "provider"

    def _saturated(
        self,
        provider: str,
        gate: _ProviderGate,
        *,
        scope: str,
        timed_out: bool = False,
    ) -> LaneSaturatedError:
        if scope == "global":
            limit = self._effective_global_limit()
            active = self._global_active
            pending = self._pending_total
        else:
            limit = gate.limit if gate.limit is not None else self._resource_limit
            active = gate.active
            pending = gate.pending
        waited = "timed out waiting for" if timed_out else "cannot admit"
        return LaneSaturatedError(
            f"local_capacity: {provider} {waited} a local process slot "
            f"({scope} limit={limit}, active={active}, pending={pending})",
            provider=provider,
            scope=scope,
            retry_after=1,
            limit=limit,
            active=active,
            pending=pending,
            timed_out=timed_out,
        )

    def _abandon(self, waiter: _Waiter) -> None:
        """Remove a waiter, returning a slot if the grant raced the timeout."""
        if waiter.cancelled:
            return
        waiter.cancelled = True
        try:
            self._waiters.remove(waiter)
        except ValueError:
            pass
        if waiter.granted:
            self._release_waiter(waiter)
            return
        gate = self._providers.get(waiter.provider)
        if gate is not None and gate.pending > 0:
            gate.pending -= 1
        if self._pending_total > 0:
            self._pending_total -= 1

    def _release_waiter(self, waiter: _Waiter) -> None:
        """Release a granted waiter's slots exactly once."""
        if waiter.released:
            return
        waiter.released = True
        self._release(waiter.provider, waiter.session)

    def _release(self, provider: str, session: str = "") -> None:
        """Return one active slot and grant every waiter that now fits."""
        gate = self._providers.get(provider)
        if gate is None:
            return
        if gate.active > 0:
            gate.active -= 1
        if session and gate.session_active.get(session, 0) > 0:
            remaining = gate.session_active[session] - 1
            if remaining:
                gate.session_active[session] = remaining
            else:
                gate.session_active.pop(session, None)
        if self._global_active > 0:
            self._global_active -= 1
        self.counters.released += 1
        self._drain()

    def _fair_waiters(self) -> list[_Waiter]:
        """Interleave provider FIFOs, starting after the last granted provider."""
        groups: dict[str, deque[_Waiter]] = {
            provider: deque() for provider in self._provider_order
        }
        for waiter in self._waiters:
            groups.setdefault(waiter.provider, deque()).append(waiter)
        order = [provider for provider in self._provider_order if groups.get(provider)]
        if self._last_granted_provider in order:
            index = order.index(self._last_granted_provider)
            order = order[index + 1 :] + order[: index + 1]
        ordered: list[_Waiter] = []
        while any(groups.get(provider) for provider in order):
            for provider in order:
                if groups.get(provider):
                    ordered.append(groups[provider].popleft())
        return ordered

    def _drain(self) -> None:
        """Grant waiters without starving providers or reordering one provider."""
        if not self._waiters:
            return
        ordered = (
            self._fair_waiters() if self._resource_enabled else list(self._waiters)
        )
        kept: list[_Waiter] = []
        blocked: set[tuple[str, str]] = set()
        for waiter in ordered:
            if waiter.cancelled:
                continue
            gate = self._providers.get(waiter.provider)
            if gate is None:
                continue
            key = (waiter.provider, waiter.session)
            if key in blocked:
                kept.append(waiter)
                continue
            if (
                self._has_provider_room(gate, waiter.session)
                and self._has_global_room()
            ):
                self._take(waiter.provider, waiter.session)
                if gate.pending > 0:
                    gate.pending -= 1
                if self._pending_total > 0:
                    self._pending_total -= 1
                waiter.granted = True
                if not waiter.future.done():
                    waiter.future.set_result(True)
            else:
                kept.append(waiter)
                # Only later turns of this same conversation wait behind it.
                # A different conversation or provider remains eligible.
                blocked.add(key)
        self._waiters = deque(kept)

    # -- observability ---------------------------------------------------

    def snapshot(self) -> dict[str, Any]:
        """In-memory capacity: counters, limits, active and pending age."""
        now = time.monotonic()
        pending_ages = [
            (now - waiter.enqueued_at) * 1000
            for waiter in self._waiters
            if not waiter.cancelled and not waiter.granted
        ]
        return {
            "global": {
                "limit": self._effective_global_limit(),
                "active": self._global_active,
                "pending": self._pending_total,
                "pending_oldest_ms": round(max(pending_ages), 2)
                if pending_ages
                else 0.0,
            },
            "providers": {
                name: {
                    "limit": gate.limit,
                    "active": gate.active,
                    "pending": gate.pending,
                    "session_active": sum(gate.session_active.values()),
                }
                for name, gate in self._providers.items()
            },
            "resources": (
                self._resources.snapshot()
                if self._resource_enabled and self._resources
                else None
            ),
            "counters": self.counters.snapshot(),
        }


class TimingStats:
    """Bounded per-stage latency distributions for one transport."""

    STAGES = ("queue_ms", "spawn_ms", "replay_ms", "first_event_ms", "total_ms")

    def __init__(self) -> None:
        self._samples: dict[str, deque[float]] = {
            stage: deque(maxlen=SAMPLE_LIMIT) for stage in self.STAGES
        }

    def record(self, timings: dict[str, Any]) -> None:
        """Keep the numeric stages a turn reported."""
        for stage in self.STAGES:
            value = timings.get(stage)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                self._samples[stage].append(float(value))

    def snapshot(self) -> dict[str, Any]:
        """Per-stage distributions, keyed by the stage name."""
        return {
            stage: _distribution(self._samples[stage])
            for stage in self.STAGES
            if self._samples[stage]
        }
