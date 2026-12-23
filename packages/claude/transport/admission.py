"""Bounded admission for the ``claude_cli`` lane.

A CLI turn holds one child process (about 250 MB) for its whole life, so the
number of concurrent turns has to be bounded.  A plain
:class:`asyncio.Semaphore` bounds the processes but leaves an unbounded queue
in front of them: under a burst, hundreds of requests wait 60-300 s and are
cancelled by their clients long before a slot reaches them.  This module keeps
the process cap and adds the missing half: a bounded wait, a deadline, and a
saturation signal that says the *local* lane is full.

Two limits apply at once: the provider's own ``processes`` cap and a hard
global cap across every provider this transport serves.  A waiter is queued
once, in arrival order, and is granted only when both limits have room.  A
waiter that is cancelled or times out is removed before a slot can be handed
to it; a grant that raced a cancellation is released exactly once.  Nothing
here waits on a lock that a cancelled task can leave held.
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from ._compat import SUPPORTS_LANE_ABANDONED, LaneAbandonedError, LaneSaturatedError


class _ClientDisconnected(Exception):
    """Internal: the client left while this turn was queued."""


#: Queue-wait and stage samples kept per lane.  Bounded: this is a live
#: distribution, not a history.
SAMPLE_LIMIT = 256


@dataclass(eq=False)
class _Waiter:
    """One queued turn, in arrival order."""

    provider: str
    enqueued_at: float
    future: asyncio.Future[bool]
    granted: bool = False
    cancelled: bool = False
    released: bool = False


@dataclass
class _ProviderGate:
    """The live slots of one configured provider."""

    limit: int
    active: int = 0
    pending: int = 0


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
    """One admitted turn's slot, returned exactly once."""

    __slots__ = ("_admission", "_provider", "_released", "queue_wait_ms")

    def __init__(
        self, admission: _Admission, provider: str, queue_wait_ms: float
    ) -> None:
        self._admission = admission
        self._provider = provider
        self._released = False
        self.queue_wait_ms = queue_wait_ms

    def release(self) -> None:
        """Return the slot; a second call is a no-op."""
        if self._released:
            return
        self._released = True
        self._admission._release(self._provider)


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

    def __init__(self) -> None:
        self._providers: dict[str, _ProviderGate] = {}
        self._global_limits: dict[str, int] = {}
        self._global_limit = 0
        self._global_active = 0
        self._pending_total = 0
        self._waiters: deque[_Waiter] = deque()
        self.counters = _Counters()

    # -- configuration ---------------------------------------------------

    def configure(
        self,
        provider: str,
        *,
        limit: int,
        global_limit: int,
    ) -> None:
        """Apply the provider's current limits and wake anyone who now fits."""
        gate = self._providers.get(provider)
        if gate is None:
            gate = _ProviderGate(limit=limit)
            self._providers[provider] = gate
        else:
            gate.limit = limit
        if global_limit > 0:
            self._global_limits[provider] = global_limit
        else:
            self._global_limits.pop(provider, None)
        positive = [value for value in self._global_limits.values() if value > 0]
        self._global_limit = min(positive) if positive else 0
        self._drain()

    # -- admission -------------------------------------------------------

    def _has_global_room(self) -> bool:
        return self._global_limit <= 0 or self._global_active < self._global_limit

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
        limit: int,
        global_limit: int,
        max_pending: int,
        global_max_pending: int,
        timeout: float,
        deadline: float | None,
        is_disconnected: Any = None,
    ) -> _Permit:
        """Wait for a slot, bounded by *timeout* and the request *deadline*.

        Args:
            provider: The configured provider entry asking for a slot.
            limit: Its process cap.
            global_limit: The transport-wide cap; ``0`` leaves it unbounded.
            max_pending: The provider's waiting-room cap; ``0`` refuses
                immediately when no slot is free.
            global_max_pending: The transport's waiting-room cap.
            timeout: Seconds this turn may wait.
            deadline: Monotonic time by which the request must have a slot.
            is_disconnected: Polled while queued; true abandons the wait.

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
        self.configure(provider, limit=limit, global_limit=global_limit)
        gate = self._providers[provider]
        started = time.monotonic()
        wait_s = max(0.0, float(timeout))
        if deadline is not None:
            wait_s = min(wait_s, max(0.0, deadline - started))

        if gate.active < gate.limit and self._has_global_room():
            gate.active += 1
            self._global_active += 1
            self.counters.admitted += 1
            self.counters.queue_wait_ms.append(0.0)
            return _Permit(self, provider, 0.0)

        if wait_s <= 0:
            self.counters.rejected += 1
            raise self._saturated(provider, gate, scope="provider", timed_out=True)
        if max_pending <= 0 or gate.pending >= max_pending:
            self.counters.rejected += 1
            raise self._saturated(provider, gate, scope="provider")
        if global_max_pending > 0 and self._pending_total >= global_max_pending:
            self.counters.rejected += 1
            raise self._saturated(provider, gate, scope="global")

        loop = asyncio.get_running_loop()
        waiter = _Waiter(
            provider=provider, enqueued_at=started, future=loop.create_future()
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
            # The grant future is awaited as its own task so a caller
            # cancellation is delivered exactly once, and a disconnect/expiry
            # path can cancel the wait itself without leaving the future
            # unresolved.  A grant that races either outcome is returned by
            # ``_abandon`` instead of leaking the slot.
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
        # The wait expired.  A grant that raced the timer is honoured; the
        # caller asked for a slot and got one.
        self._abandon(waiter)
        self.counters.timed_out += 1
        raise self._saturated(provider, gate, scope="provider", timed_out=True)

    def _granted(self, waiter: _Waiter, started: float) -> _Permit:
        waited_ms = (time.monotonic() - started) * 1000
        self.counters.queue_wait_ms.append(waited_ms)
        return _Permit(self, waiter.provider, waited_ms)

    def _saturated(
        self,
        provider: str,
        gate: _ProviderGate,
        *,
        scope: str,
        timed_out: bool = False,
    ) -> LaneSaturatedError:
        if scope == "global":
            limit = self._global_limit
            active = self._global_active
            pending = self._pending_total
        else:
            limit = gate.limit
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
        """Remove a waiter, returning a slot if the grant raced the timeout.

        The grant and the waiter live on the same event loop, so a grant can
        land between the caller's last ``granted`` check and this call.  The
        slot is already counted active then; leaving it with a waiter that
        will never run leaks it, so it goes straight back.
        """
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
        """Release a granted waiter's slot exactly once."""
        if waiter.released:
            return
        waiter.released = True
        self._release(waiter.provider)

    def _release(self, provider: str) -> None:
        """Return one active slot and grant every waiter that now fits."""
        gate = self._providers.get(provider)
        if gate is None:
            return
        if gate.active > 0:
            gate.active -= 1
        if self._global_active > 0:
            self._global_active -= 1
        self.counters.released += 1
        self._drain()

    def _drain(self) -> None:
        """Grant every waiter that fits, preserving arrival order.

        The whole queue is scanned, not just its head: a waiter whose provider
        is full must not block another provider's waiter behind it.
        """
        if not self._waiters:
            return
        kept: deque[_Waiter] = deque()
        while self._waiters:
            waiter = self._waiters.popleft()
            if waiter.cancelled:
                continue
            gate = self._providers.get(waiter.provider)
            if gate is None:
                continue
            if gate.active < gate.limit and self._has_global_room():
                gate.active += 1
                self._global_active += 1
                self.counters.admitted += 1
                if gate.pending > 0:
                    gate.pending -= 1
                if self._pending_total > 0:
                    self._pending_total -= 1
                waiter.granted = True
                if not waiter.future.done():
                    waiter.future.set_result(True)
            else:
                kept.append(waiter)
        self._waiters = kept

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
                "limit": self._global_limit,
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
                }
                for name, gate in self._providers.items()
            },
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
