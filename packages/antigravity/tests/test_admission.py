"""Deterministic admission, queue and resource-controller tests.

No host limits are changed: cgroup files are simulated under ``tmp_path``.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest
from llm_rosetta_ext.antigravity.transport._compat import (
    SUPPORTS_LANE_ABANDONED,
    LaneAbandonedError,
    LaneSaturatedError,
)
from llm_rosetta_ext.antigravity.transport.admission import (
    TimingStats,
    _Admission,
)
from llm_rosetta_ext.antigravity.transport.resources import (
    ResourceController,
    ResourceSnapshot,
    process_start_ticks,
    process_tree_rss,
    read_resources,
)

GIB = 1024**3
MIB = 1024**2


class FakeResources:
    def __init__(self, target: int = 1) -> None:
        self.target = target
        self.sample_seconds = 3600.0
        self.calls = 0

    def limit(self, *, queue_pressure: bool | None = None) -> int:
        self.calls += 1
        return self.target

    def snapshot(self) -> dict:
        return {"target": self.target, "fake": True}


async def _acquire(
    admission: _Admission,
    provider: str = "one",
    *,
    session: str = "",
    limit: int | None = None,
    global_limit: int = 0,
    max_pending: int = 16,
    global_max_pending: int = 32,
    timeout: float | None = 1.0,
    deadline: float | None = None,
    elastic: bool = True,
    is_disconnected=None,
):
    return await admission.acquire(
        provider,
        limit=limit,
        global_limit=global_limit,
        max_pending=max_pending,
        global_max_pending=global_max_pending,
        timeout=timeout,
        deadline=deadline,
        is_disconnected=is_disconnected,
        session=session,
        elastic=elastic,
    )


# -- admission ----------------------------------------------------------


def test_immediate_admission_and_idempotent_release():
    async def run() -> None:
        admission = _Admission()
        permit = await _acquire(
            admission, "one", session="first", limit=1, elastic=False
        )
        assert permit.queue_wait_ms == 0.0
        assert admission.snapshot()["global"]["active"] == 1
        assert admission.snapshot()["providers"]["one"]["active"] == 1
        permit.release()
        permit.release()
        snapshot = admission.snapshot()
        assert snapshot["global"]["active"] == 0
        assert snapshot["providers"]["one"]["session_active"] == 0
        assert snapshot["counters"]["admitted"] == 1
        assert snapshot["counters"]["released"] == 1

    asyncio.run(run())


def test_provider_limit_queues_then_grants_on_release():
    async def run() -> None:
        admission = _Admission()
        first = await _acquire(
            admission, "one", session="first", limit=1, elastic=False
        )
        waiting = asyncio.create_task(
            _acquire(admission, "one", session="second", limit=1, elastic=False)
        )
        await asyncio.sleep(0)
        try:
            assert not waiting.done()
            assert admission.snapshot()["providers"]["one"]["pending"] == 1
            assert admission.snapshot()["global"]["pending"] == 1
            first.release()
            second = await asyncio.wait_for(waiting, 1)
            assert admission.snapshot()["providers"]["one"]["active"] == 1
            second.release()
            assert admission.snapshot()["providers"]["one"]["active"] == 0
        finally:
            if not waiting.done():
                waiting.cancel()
                try:
                    await waiting
                except asyncio.CancelledError:
                    pass
            first.release()

    asyncio.run(run())


def test_global_limit_applies_across_providers():
    async def run() -> None:
        admission = _Admission()
        first = await _acquire(
            admission, "one", session="first", global_limit=1, elastic=False
        )
        waiting = asyncio.create_task(
            _acquire(admission, "two", session="second", global_limit=1, elastic=False)
        )
        await asyncio.sleep(0)
        try:
            assert not waiting.done()
            assert admission.snapshot()["global"]["limit"] == 1
            assert admission.snapshot()["global"]["active"] == 1
            first.release()
            second = await asyncio.wait_for(waiting, 1)
            second.release()
            assert admission.snapshot()["global"]["active"] == 0
        finally:
            if not waiting.done():
                waiting.cancel()
                try:
                    await waiting
                except asyncio.CancelledError:
                    pass
            first.release()

    asyncio.run(run())


def test_new_arrival_cannot_bypass_an_older_waiter():
    async def run() -> None:
        resources = FakeResources(1)
        admission = _Admission(resources)  # type: ignore[arg-type]
        first = await _acquire(admission, session="first")
        older = asyncio.create_task(_acquire(admission, session="older"))
        await asyncio.sleep(0)
        newer = asyncio.create_task(_acquire(admission, session="newer"))
        await asyncio.sleep(0)
        try:
            first.release()
            granted = await asyncio.wait_for(older, 1)
            assert not newer.done()
            granted.release()
            granted = await asyncio.wait_for(newer, 1)
            granted.release()
        finally:
            for task in (older, newer):
                if not task.done():
                    task.cancel()
                    try:
                        await task
                    except asyncio.CancelledError:
                        pass
            first.release()

    asyncio.run(run())


def test_shared_capacity_round_robins_provider_fifos():
    async def run() -> None:
        resources = FakeResources(1)
        admission = _Admission(resources)  # type: ignore[arg-type]
        first = await _acquire(admission, "one", session="active")
        order: list[str] = []

        async def queued(provider: str, session: str) -> None:
            permit = await _acquire(admission, provider, session=session)
            order.append(session)
            await asyncio.sleep(0)
            permit.release()

        tasks = [
            asyncio.create_task(queued("one", "one-1")),
            asyncio.create_task(queued("two", "two-1")),
            asyncio.create_task(queued("one", "one-2")),
            asyncio.create_task(queued("two", "two-2")),
        ]
        await asyncio.sleep(0)
        try:
            first.release()
            await asyncio.wait_for(asyncio.gather(*tasks), 2)
            assert order == ["two-1", "one-1", "two-2", "one-2"]
            assert admission.snapshot()["global"]["active"] == 0
            assert admission.snapshot()["global"]["pending"] == 0
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            first.release()

    asyncio.run(run())


def test_blocked_conversation_does_not_block_another_provider():
    async def run() -> None:
        resources = FakeResources(3)
        admission = _Admission(resources)  # type: ignore[arg-type]
        first = await _acquire(admission, "one", session="same")
        second = await _acquire(admission, "one", session="other")
        blocked = asyncio.create_task(_acquire(admission, "one", session="same"))
        await asyncio.sleep(0)
        try:
            other = await asyncio.wait_for(
                _acquire(admission, "two", session="independent"), 1
            )
            assert not blocked.done()
            other.release()
        finally:
            blocked.cancel()
            try:
                await blocked
            except asyncio.CancelledError:
                pass
            first.release()
            second.release()

    asyncio.run(run())


def test_blocked_session_does_not_block_another_session_on_same_provider():
    async def run() -> None:
        resources = FakeResources(2)
        admission = _Admission(resources)  # type: ignore[arg-type]
        first = await _acquire(admission, "one", session="same")
        blocked = asyncio.create_task(_acquire(admission, "one", session="same"))
        await asyncio.sleep(0)
        try:
            other = await asyncio.wait_for(
                _acquire(admission, "one", session="different"), 1
            )
            assert not blocked.done()
            other.release()
        finally:
            blocked.cancel()
            try:
                await blocked
            except asyncio.CancelledError:
                pass
            first.release()

    asyncio.run(run())


def test_same_session_serializes_and_cancellation_releases_its_gate():
    async def run() -> None:
        resources = FakeResources(3)
        admission = _Admission(resources)  # type: ignore[arg-type]
        first = await _acquire(admission, session="same")
        waiting = asyncio.create_task(_acquire(admission, session="same"))
        await asyncio.sleep(0)
        try:
            assert admission.snapshot()["providers"]["one"]["session_active"] == 1
            waiting.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiting
            first.release()
            again = await asyncio.wait_for(_acquire(admission, session="same"), 1)
            again.release()
            assert admission.snapshot()["providers"]["one"]["session_active"] == 0
            assert admission.snapshot()["counters"]["cancelled"] == 1
        finally:
            if not waiting.done():
                waiting.cancel()
            first.release()

    asyncio.run(run())


def test_lowering_target_preserves_active_and_zero_pauses_new_grants():
    async def run() -> None:
        resources = FakeResources(2)
        admission = _Admission(resources)  # type: ignore[arg-type]
        first = await _acquire(admission, session="first")
        second = await _acquire(admission, session="second")
        resources.target = 0
        admission.refresh_resources()
        waiting = asyncio.create_task(
            _acquire(
                admission,
                session="third",
                timeout=None,
                deadline=time.monotonic() + 0.03,
            )
        )
        try:
            with pytest.raises(LaneSaturatedError) as caught:
                await waiting
            assert caught.value.timed_out is True
            assert caught.value.scope == "global"
            assert admission.snapshot()["global"]["active"] == 2
            first.release()
            assert admission.snapshot()["global"]["active"] == 1
            second.release()
            assert admission.snapshot()["global"]["active"] == 0
        finally:
            if not waiting.done():
                waiting.cancel()
                try:
                    await waiting
                except asyncio.CancelledError:
                    pass
            first.release()
            second.release()

    asyncio.run(run())


def test_growth_wakes_existing_waiter_without_another_arrival():
    async def run() -> None:
        resources = FakeResources(1)
        admission = _Admission(resources)  # type: ignore[arg-type]
        first = await _acquire(admission, session="first")
        waiting = asyncio.create_task(
            _acquire(admission, session="second", timeout=None)
        )
        await asyncio.sleep(0)
        try:
            assert not waiting.done()
            resources.target = 2
            admission.refresh_resources()
            second = await asyncio.wait_for(waiting, 1)
            assert admission.snapshot()["global"]["active"] == 2
            second.release()
        finally:
            if not waiting.done():
                waiting.cancel()
                try:
                    await waiting
                except asyncio.CancelledError:
                    pass
            first.release()

    asyncio.run(run())


def test_explicit_hard_cap_wins_over_larger_elastic_target():
    async def run() -> None:
        resources = FakeResources(8)
        admission = _Admission(resources)  # type: ignore[arg-type]
        first = await _acquire(
            admission, "one", session="first", limit=1, global_limit=1
        )
        waiting = asyncio.create_task(
            _acquire(admission, "two", session="second", global_limit=1)
        )
        await asyncio.sleep(0)
        try:
            assert not waiting.done()
            assert admission.snapshot()["global"]["limit"] == 1
            first.release()
            permit = await asyncio.wait_for(waiting, 1)
            permit.release()
        finally:
            if not waiting.done():
                waiting.cancel()
                try:
                    await waiting
                except asyncio.CancelledError:
                    pass
            first.release()

    asyncio.run(run())


def test_fixed_mode_does_not_consult_resource_controller():
    async def run() -> None:
        resources = FakeResources(0)
        admission = _Admission(resources)  # type: ignore[arg-type]
        first = await _acquire(admission, session="first", limit=1, elastic=False)
        second = await _acquire(
            admission, "two", session="second", limit=1, elastic=False
        )
        try:
            assert admission.snapshot()["global"]["active"] == 2
            assert resources.calls == 0
            assert admission.snapshot()["resources"] is None
        finally:
            first.release()
            second.release()

    asyncio.run(run())


def test_fixed_override_after_elastic_disables_shared_resource_limit():
    async def run() -> None:
        resources = FakeResources(1)
        admission = _Admission(resources)  # type: ignore[arg-type]
        elastic = await _acquire(admission, "one", session="elastic")
        try:
            elastic.release()
            resources.target = 0
            admission.configure("one", limit=1, global_limit=0, elastic=False)
            first = await _acquire(
                admission, "two", session="first", limit=1, elastic=False
            )
            second = await _acquire(
                admission, "three", session="second", limit=1, elastic=False
            )
            try:
                assert admission.snapshot()["resources"] is None
                assert admission.snapshot()["global"]["active"] == 2
            finally:
                first.release()
                second.release()
        finally:
            elastic.release()

    asyncio.run(run())


def test_worker_sample_does_not_mutate_queue_until_event_loop_applies():
    async def run() -> None:
        resources = FakeResources(1)
        admission = _Admission(resources)  # type: ignore[arg-type]
        first = await _acquire(admission, session="first")
        waiting = asyncio.create_task(
            _acquire(admission, session="second", timeout=None)
        )
        await asyncio.sleep(0)
        try:
            resources.target = 2
            sampled = await asyncio.to_thread(admission.sample_resources)
            assert sampled == 2
            assert not waiting.done()
            assert admission.snapshot()["global"]["limit"] == 1
            admission.apply_resource_limit(sampled)
            second = await asyncio.wait_for(waiting, 1)
            second.release()
        finally:
            if not waiting.done():
                waiting.cancel()
                try:
                    await waiting
                except asyncio.CancelledError:
                    pass
            first.release()

    asyncio.run(run())


def test_upstream_status_is_not_a_local_capacity_input():
    async def run() -> None:
        resources = FakeResources(1)
        admission = _Admission(resources)  # type: ignore[arg-type]
        first = await _acquire(admission, session="first")
        try:
            with pytest.raises(LaneSaturatedError) as caught:
                await _acquire(admission, session="second", max_pending=0)
            assert caught.value.reason == "local_capacity"
            assert caught.value.upstream_attempt == "unknown"
            assert resources.target == 1
        finally:
            first.release()

    asyncio.run(run())


def test_provider_saturation_carries_503_fields():
    async def run() -> None:
        admission = _Admission()
        first = await _acquire(
            admission, "one", session="first", limit=1, elastic=False
        )
        try:
            with pytest.raises(LaneSaturatedError) as caught:
                await _acquire(
                    admission,
                    "one",
                    session="second",
                    limit=1,
                    max_pending=0,
                    elastic=False,
                )
            error = caught.value
            assert error.reason == "local_capacity"
            assert error.provider == "one"
            assert error.scope == "provider"
            assert error.limit == 1
            assert error.active == 1
            assert error.pending == 0
            assert error.timed_out is False
            assert error.retry_after == 1
            assert error.retry_after_header() == "1"
            assert error.upstream_attempt == "unknown"
            assert error.as_profile() == {
                "reason": "local_capacity",
                "scope": "provider",
                "provider": "one",
                "retry_after": 1,
                "limit": 1,
                "active": 1,
                "pending": 0,
                "timed_out": False,
                "upstream_attempt": "unknown",
            }
            assert "provider limit=1, active=1, pending=0" in str(error)
        finally:
            first.release()

    asyncio.run(run())


def test_global_saturation_reports_global_scope():
    async def run() -> None:
        admission = _Admission()
        first = await _acquire(
            admission, "one", session="first", global_limit=1, elastic=False
        )
        try:
            with pytest.raises(LaneSaturatedError) as caught:
                await _acquire(
                    admission,
                    "two",
                    session="second",
                    global_limit=1,
                    max_pending=0,
                    elastic=False,
                )
            error = caught.value
            assert error.scope == "global"
            assert error.limit == 1
            assert error.active == 1
            assert error.pending == 0
            assert "global limit=1" in str(error)
        finally:
            first.release()

    asyncio.run(run())


def test_timeout_while_queued_reports_timed_out_and_counts():
    async def run() -> None:
        admission = _Admission()
        first = await _acquire(
            admission, "one", session="first", limit=1, elastic=False
        )
        try:
            with pytest.raises(LaneSaturatedError) as caught:
                await _acquire(
                    admission,
                    "one",
                    session="second",
                    limit=1,
                    timeout=0.03,
                    elastic=False,
                )
            error = caught.value
            assert error.timed_out is True
            assert error.scope == "provider"
            snapshot = admission.snapshot()
            assert snapshot["counters"]["timed_out"] == 1
            assert snapshot["providers"]["one"]["pending"] == 0
            assert snapshot["global"]["pending"] == 0
        finally:
            first.release()

    asyncio.run(run())


def test_expired_deadline_refuses_immediately_as_rejected():
    async def run() -> None:
        admission = _Admission()
        first = await _acquire(
            admission, "one", session="first", limit=1, elastic=False
        )
        try:
            with pytest.raises(LaneSaturatedError) as caught:
                await _acquire(
                    admission,
                    "one",
                    session="second",
                    limit=1,
                    deadline=time.monotonic() - 1.0,
                    elastic=False,
                )
            assert caught.value.timed_out is True
            assert admission.snapshot()["counters"]["rejected"] == 1
            assert admission.snapshot()["global"]["pending"] == 0
        finally:
            first.release()

    asyncio.run(run())


def test_cancellation_counts_and_releases_pending():
    async def run() -> None:
        admission = _Admission()
        first = await _acquire(
            admission, "one", session="first", limit=1, elastic=False
        )
        waiting = asyncio.create_task(
            _acquire(admission, "one", session="second", limit=1, elastic=False)
        )
        await asyncio.sleep(0)
        try:
            waiting.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiting
            snapshot = admission.snapshot()
            assert snapshot["counters"]["cancelled"] == 1
            assert snapshot["providers"]["one"]["pending"] == 0
            assert snapshot["global"]["pending"] == 0
            assert snapshot["providers"]["one"]["active"] == 1
        finally:
            first.release()

    asyncio.run(run())


def test_disconnect_before_admission_abandons_wait():
    async def run() -> None:
        admission = _Admission()
        expected = (
            LaneAbandonedError if SUPPORTS_LANE_ABANDONED else asyncio.CancelledError
        )
        with pytest.raises(expected):
            await _acquire(
                admission,
                "one",
                limit=1,
                elastic=False,
                is_disconnected=lambda: True,
            )
        counters = admission.snapshot()["counters"]
        if SUPPORTS_LANE_ABANDONED:
            assert counters["abandoned"] == 1
            assert counters["cancelled"] == 0
        else:
            assert counters["cancelled"] == 1
        assert admission.snapshot()["global"]["active"] == 0

    asyncio.run(run())


def test_disconnect_while_queued_abandons_without_leaking_slot():
    async def run() -> None:
        admission = _Admission()
        first = await _acquire(
            admission, "one", session="first", limit=1, elastic=False
        )
        disconnected = {"value": False}
        waiting = asyncio.create_task(
            _acquire(
                admission,
                "one",
                session="second",
                limit=1,
                elastic=False,
                timeout=None,
                is_disconnected=lambda: disconnected["value"],
            )
        )
        await asyncio.sleep(0.05)
        disconnected["value"] = True
        expected = (
            LaneAbandonedError if SUPPORTS_LANE_ABANDONED else asyncio.CancelledError
        )
        try:
            with pytest.raises(expected):
                await asyncio.wait_for(waiting, 2)
            snapshot = admission.snapshot()
            assert snapshot["providers"]["one"]["pending"] == 0
            assert snapshot["global"]["pending"] == 0
            assert snapshot["providers"]["one"]["active"] == 1
            first.release()
            assert admission.snapshot()["global"]["active"] == 0
            again = await asyncio.wait_for(
                _acquire(admission, "one", session="second", limit=1, elastic=False), 1
            )
            again.release()
        finally:
            if not waiting.done():
                waiting.cancel()
                try:
                    await waiting
                except asyncio.CancelledError:
                    pass
            first.release()

    asyncio.run(run())


def test_counters_and_queue_wait_distribution():
    async def run() -> None:
        admission = _Admission()
        first = await _acquire(
            admission, "one", session="first", limit=1, elastic=False
        )
        waiting = asyncio.create_task(
            _acquire(admission, "one", session="second", limit=1, elastic=False)
        )
        await asyncio.sleep(0.01)
        first.release()
        second = await asyncio.wait_for(waiting, 1)
        second.release()
        third = await _acquire(
            admission, "one", session="third", limit=1, elastic=False
        )
        try:
            with pytest.raises(LaneSaturatedError):
                await _acquire(
                    admission,
                    "one",
                    session="fourth",
                    limit=1,
                    timeout=0.01,
                    elastic=False,
                )
        finally:
            third.release()
        counters = admission.snapshot()["counters"]
        assert counters["admitted"] == 3
        assert counters["released"] == 3
        assert counters["timed_out"] == 1
        waits = counters["queue_wait_ms"]
        assert waits["count"] == 3
        assert waits["avg_ms"] >= 0.0
        assert waits["p50_ms"] <= waits["max_ms"]
        assert waits["p95_ms"] <= waits["max_ms"]

    asyncio.run(run())


def test_timing_stats_keeps_numeric_stages_only():
    stats = TimingStats()
    stats.record({"queue_ms": 1.5, "spawn_ms": True, "unknown": 9})
    stats.record({"queue_ms": 2.5, "total_ms": 10})
    snapshot = stats.snapshot()
    assert set(snapshot) == {"queue_ms", "total_ms"}
    assert snapshot["queue_ms"]["count"] == 2
    assert snapshot["queue_ms"]["max_ms"] == 2.5
    assert snapshot["total_ms"]["count"] == 1


# -- resources ----------------------------------------------------------


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="ascii")


def _cgroup_tree(tmp_path: Path, *, child: str = "child") -> tuple[Path, Path, Path]:
    root = tmp_path / "cgroup"
    proc = tmp_path / "proc"
    meminfo = tmp_path / "meminfo"
    _write(proc / "self" / "cgroup", f"0::/{child}\n")
    _write(meminfo, "MemTotal:       16777216 kB\nMemAvailable:    4194304 kB\n")
    return root, proc, meminfo


def _snapshot(
    *,
    cpus: float | None = 8.0,
    memory_limit: int | None = 16 * GIB,
    memory_current: int | None = 2 * GIB,
    memory_available: int | None = 14 * GIB,
    cpu_usage: float | None = 0.0,
    cpu_throttled: float | None = 0.0,
    memory_pressure: float | None = 0.0,
    cpu_pressure: float | None = 0.0,
) -> ResourceSnapshot:
    return ResourceSnapshot(
        cpus=cpus,
        memory_limit=memory_limit,
        memory_current=memory_current,
        memory_available=memory_available,
        cpu_usage=cpu_usage,
        cpu_throttled=cpu_throttled,
        memory_pressure=memory_pressure,
        cpu_pressure=cpu_pressure,
        source="test",
    )


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_nearest_finite_cgroup_quota_and_usage_come_from_one_level(tmp_path):
    root, proc, meminfo = _cgroup_tree(tmp_path)
    _write(root / "cpu.max", "max 100000\n")
    _write(root / "memory.max", "max\n")
    _write(root / "memory.current", str(15 * GIB))
    _write(root / "child" / "cpu.max", "200000 100000\n")
    _write(root / "child" / "memory.max", str(8 * GIB))
    _write(root / "child" / "memory.current", str(2 * GIB))
    _write(
        root / "child" / "cpu.stat",
        "usage_usec 3000000\nthrottled_usec 500000\n",
    )
    _write(
        root / "child" / "cpu.pressure",
        "some avg10=12.50 avg60=0.00 avg300=0.00 total=1\n",
    )
    _write(
        root / "child" / "memory.pressure",
        "some avg10=2.50 avg60=0.00 avg300=0.00 total=1\n",
    )

    snap = read_resources(root, proc=proc, meminfo=meminfo)

    assert snap.cpus == 2.0
    assert snap.memory_limit == 8 * GIB
    assert snap.memory_current == 2 * GIB
    assert snap.memory_available == 6 * GIB
    assert snap.cpu_usage == 3.0
    assert snap.cpu_throttled == 0.5
    assert snap.cpu_pressure == 0.125
    assert snap.memory_pressure == 0.025
    assert snap.source == "cgroupv2+cgroupv2"
    profile = snap.as_profile()
    assert profile["source"] == "cgroupv2+cgroupv2"
    assert set(profile) == {
        "cpus",
        "memory_limit",
        "memory_current",
        "memory_available",
        "cpu_usage",
        "cpu_throttled",
        "memory_pressure",
        "cpu_pressure",
        "source",
    }


def test_cpu_stat_without_throttled_usec_reports_zero_throttling(tmp_path):
    root, proc, meminfo = _cgroup_tree(tmp_path)
    _write(root / "child" / "cpu.max", "200000 100000\n")
    _write(
        root / "child" / "cpu.stat",
        "usage_usec 3000000\nuser_usec 2000000\nsystem_usec 1000000\n",
    )

    snap = read_resources(root, proc=proc, meminfo=meminfo)

    assert snap.cpus == 2.0
    assert snap.cpu_usage == 3.0
    assert snap.cpu_throttled == 0.0


def test_quota_less_scope_without_throttled_usec_uses_nearest_scope(tmp_path):
    root, proc, meminfo = _cgroup_tree(tmp_path, child="app.slice/scope")
    # No cpu.max anywhere: the CPU quota controller is not delegated, so the
    # scope's cpu.stat has usage_usec only while shared ancestors report CPU
    # usage for unrelated same-UID work with throttling statistics.
    _write(root / "app.slice" / "scope" / "cpu.stat", "usage_usec 2000000\n")
    _write(
        root / "app.slice" / "cpu.stat",
        "usage_usec 50000000\nthrottled_usec 9000000\n",
    )
    _write(
        root / "cpu.stat",
        "usage_usec 1480000000\nthrottled_usec 100000000\n",
    )

    snap = read_resources(root, proc=proc, meminfo=meminfo)

    assert snap.cpu_usage == 2.0
    assert snap.cpu_throttled == 0.0
    assert snap.source == "affinity+meminfo"


def test_quota_less_scope_with_throttled_usec_keeps_its_own_values(tmp_path):
    root, proc, meminfo = _cgroup_tree(tmp_path)
    _write(
        root / "child" / "cpu.stat",
        "usage_usec 4000000\nthrottled_usec 250000\n",
    )
    _write(root / "cpu.stat", "usage_usec 9000000\nthrottled_usec 9000000\n")

    snap = read_resources(root, proc=proc, meminfo=meminfo)

    assert snap.cpu_usage == 4.0
    assert snap.cpu_throttled == 0.25


def test_missing_usage_usec_still_walks_to_an_ancestor(tmp_path):
    root, proc, meminfo = _cgroup_tree(tmp_path)
    _write(root / "child" / "cpu.stat", "throttled_usec 500000\n")
    _write(root / "cpu.stat", "usage_usec 7000000\nthrottled_usec 1000000\n")

    snap = read_resources(root, proc=proc, meminfo=meminfo)

    assert snap.cpu_usage == 7.0
    assert snap.cpu_throttled == 1.0


def test_unlimited_child_does_not_hide_a_finite_parent(tmp_path):
    root, proc, meminfo = _cgroup_tree(tmp_path)
    _write(root / "cpu.max", "400000 100000\n")
    _write(root / "memory.max", str(16 * GIB))
    _write(root / "memory.current", str(4 * GIB))
    _write(root / "child" / "cpu.max", "max 100000\n")
    _write(root / "child" / "memory.max", "max\n")
    _write(root / "child" / "memory.current", str(GIB))

    snap = read_resources(root, proc=proc, meminfo=meminfo)

    assert snap.cpus == 4.0
    assert snap.memory_limit == 16 * GIB
    assert snap.memory_current == 4 * GIB
    assert snap.memory_available == 12 * GIB


def test_host_fallback_is_explicit_and_preserves_available_memory(tmp_path):
    root, proc, meminfo = _cgroup_tree(tmp_path)
    _write(root / "child" / "cpu.max", "max 100000\n")
    _write(root / "child" / "memory.max", "max\n")

    snap = read_resources(root, proc=proc, meminfo=meminfo)

    assert snap.cpus and snap.cpus > 0
    assert snap.memory_limit == 16 * GIB
    assert snap.memory_current == 12 * GIB
    assert snap.memory_available == 4 * GIB
    assert snap.source == "affinity+meminfo"
    assert snap.cpu_pressure is None
    assert snap.memory_pressure is None


def test_missing_cgroup_file_degrades_to_host_fallback(tmp_path):
    proc = tmp_path / "proc"
    meminfo = tmp_path / "meminfo"
    _write(meminfo, "MemTotal:       1024 kB\nMemAvailable:    512 kB\n")
    # No /proc/self/cgroup and no cgroup tree: the reader must not crash.

    snap = read_resources(tmp_path / "cgroup", proc=proc, meminfo=meminfo)

    assert snap.memory_limit == 1024 * 1024
    assert snap.memory_current == 512 * 1024
    assert snap.memory_available == 512 * 1024
    assert snap.source == "affinity+meminfo"


def test_process_tree_rss_includes_descendants_and_ignores_exit_races(tmp_path):
    proc = tmp_path / "proc"
    _write(proc / "10" / "status", "Name:\tparent\nVmRSS:\t 100 kB\n")
    _write(proc / "10" / "task" / "10" / "children", "11 12\n")
    _write(proc / "11" / "status", "Name:\tchild\nVmRSS:\t 40 kB\n")
    _write(proc / "11" / "task" / "11" / "children", "")
    # PID 12 disappeared between reading the child list and reading status.

    assert process_tree_rss(10, proc=proc) == 140 * 1024


def test_process_start_ticks_reads_field_after_comm_and_defaults_to_zero(tmp_path):
    proc = tmp_path / "proc"
    tail = " ".join(["0"] * 18)
    _write(proc / "1234" / "stat", f"1234 (agy (acp)) S {tail} 987654 0 0\n")

    assert process_start_ticks(1234, proc=proc) == 987654
    assert process_start_ticks(9999, proc=proc) == 0


def test_aimd_grows_only_under_demand_and_shrinks_with_hysteresis():
    clock = Clock()
    snapshots = iter(
        [
            _snapshot(cpu_usage=0.0),
            _snapshot(cpu_usage=1.0),
            _snapshot(cpu_usage=1.0),
            _snapshot(cpu_usage=1.0, memory_pressure=0.5),
            _snapshot(cpu_usage=1.0, memory_pressure=0.8),
            _snapshot(cpu_usage=1.0, memory_pressure=0.8),
            _snapshot(cpu_usage=1.0, memory_pressure=0.0),
            _snapshot(cpu_usage=1.0, memory_pressure=0.0),
        ]
    )
    controller = ResourceController(
        reader=lambda: next(snapshots),
        rss_reader=lambda _pid: 0,
        clock=clock,
        initial_memory_bytes=GIB,
        sample_seconds=1,
    )

    assert controller.limit(queue_pressure=False) == 1
    clock.now = 1
    assert controller.limit(queue_pressure=True) == 2
    clock.now = 2
    assert controller.limit(queue_pressure=True) == 3
    clock.now = 3
    assert controller.limit(queue_pressure=True) == 3  # middle band holds
    clock.now = 4
    assert controller.limit(queue_pressure=True) == 1  # 3 * 0.5, floored
    clock.now = 5
    assert controller.limit(queue_pressure=True) == 0  # new work pauses
    clock.now = 6
    assert controller.limit(queue_pressure=False) == 0  # no speculative growth
    clock.now = 7
    assert controller.limit(queue_pressure=True) == 1


def test_unknown_pressure_does_not_count_as_idle():
    clock = Clock()
    controller = ResourceController(
        reader=lambda: _snapshot(
            cpu_usage=None,
            cpu_throttled=None,
            cpu_pressure=None,
            memory_pressure=None,
        ),
        rss_reader=lambda _pid: 0,
        clock=clock,
        sample_seconds=1,
    )

    assert controller.limit(queue_pressure=True) == 1
    clock.now = 1
    assert controller.limit(queue_pressure=True) == 1
    assert controller.snapshot()["adjustment"] == "hold"


def test_memory_headroom_is_total_capacity_not_additional_capacity():
    clock = Clock()
    state = {"current": 2 * GIB, "rss": 0}

    def reader() -> ResourceSnapshot:
        current = state["current"]
        return _snapshot(
            cpus=1000.0,
            memory_current=current,
            memory_available=16 * GIB - current,
        )

    def rss_reader(_pid: int) -> int:
        return state["rss"]

    controller = ResourceController(
        reader=reader,
        rss_reader=rss_reader,
        clock=clock,
        initial_memory_bytes=GIB,
        sample_seconds=1,
    )
    state["rss"] = GIB
    state["current"] = 4 * GIB
    controller.register(10)
    controller.register(11)
    controller.limit(queue_pressure=False)

    # (16 - 4 - max(1.5, 1.6)) / 1 additional slots, plus the two children
    # already included in memory.current: 12.4 total, not 10.4.
    assert controller.snapshot()["ceiling"] == pytest.approx(12.4)
    assert controller.snapshot()["active_processes"] == 2


def test_memory_exhaustion_pauses_new_work_without_forgetting_active_children():
    clock = Clock()
    controller = ResourceController(
        reader=lambda: _snapshot(memory_limit=4 * GIB, memory_current=4 * GIB),
        rss_reader=lambda _pid: GIB,
        clock=clock,
        initial_memory_bytes=GIB,
        sample_seconds=1,
    )
    controller.register(10)

    assert (
        controller.limit(queue_pressure=True)
        <= controller.snapshot()["active_processes"]
    )
    assert controller.snapshot()["active_processes"] == 1
    controller.unregister(10)
    assert controller.snapshot()["active_processes"] == 0
    clock.now = 1
    assert controller.limit(queue_pressure=True) == 0
    assert controller.snapshot()["ceiling"] == 0


def test_fractional_cpu_still_admits_one_when_memory_fits():
    controller = ResourceController(
        reader=lambda: _snapshot(cpus=0.5),
        rss_reader=lambda _pid: 0,
        clock=Clock(),
    )

    assert controller.limit(queue_pressure=True) == 1


def test_first_process_is_paused_when_its_memory_does_not_fit():
    controller = ResourceController(
        reader=lambda: _snapshot(
            cpus=8.0, memory_limit=2 * GIB, memory_current=2 * GIB
        ),
        rss_reader=lambda _pid: 0,
        clock=Clock(),
        initial_memory_bytes=GIB,
    )

    assert controller.limit(queue_pressure=True) == 0


def test_idle_memory_estimate_decays_towards_the_initial_value():
    clock = Clock()
    controller = ResourceController(
        reader=lambda: _snapshot(),
        rss_reader=lambda _pid: 4 * GIB,
        clock=clock,
        initial_memory_bytes=GIB,
        sample_seconds=1,
    )
    controller.register(10)
    controller.limit(queue_pressure=False)
    assert controller.snapshot()["process_memory_bytes"] == 4 * GIB
    controller.unregister(10)
    clock.now = 1
    controller.limit(queue_pressure=False)

    assert controller.snapshot()["process_memory_bytes"] == int(4 * GIB * 0.9)


def test_operator_hard_cap_bounds_growth_and_shrink_does_not_kill():
    clock = Clock()
    controller = ResourceController(
        reader=lambda: _snapshot(),
        rss_reader=lambda _pid: 0,
        clock=clock,
        hard_cap=2,
        initial_memory_bytes=GIB,
        sample_seconds=1,
    )
    controller.register(10)
    controller.register(11)

    assert controller.limit(queue_pressure=False) == 1
    clock.now = 1
    assert controller.limit(queue_pressure=True) == 2
    clock.now = 2
    assert controller.limit(queue_pressure=True) == 2
    controller.configure(hard_cap=1)
    assert controller.limit(queue_pressure=True) <= 1
    assert controller.snapshot()["active_processes"] == 2


def test_unregister_ignores_a_reused_pid_identity():
    controller = ResourceController(
        reader=lambda: _snapshot(),
        rss_reader=lambda _pid: 0,
        clock=Clock(),
    )
    controller.register(10, started_ticks=123)
    controller.unregister(10, started_ticks=456)
    assert controller.snapshot()["active_processes"] == 1
    controller.unregister(10, started_ticks=123)
    assert controller.snapshot()["active_processes"] == 0
