"""Simulated cgroup and AIMD tests; no host limits are changed."""

from __future__ import annotations

from pathlib import Path

import pytest
from llm_rosetta_ext.claude.transport.resources import (
    ResourceController,
    ResourceSnapshot,
    process_tree_rss,
    read_resources,
)

GIB = 1024**3
MIB = 1024**2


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
    _write(root / "child" / "cpu.stat", "usage_usec 4000000\nthrottled_usec 250000\n")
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


def test_process_tree_rss_includes_descendants_and_ignores_exit_races(tmp_path):
    proc = tmp_path / "proc"
    _write(proc / "10" / "status", "Name:\tparent\nVmRSS:\t 100 kB\n")
    _write(proc / "10" / "task" / "10" / "children", "11 12\n")
    _write(proc / "11" / "status", "Name:\tchild\nVmRSS:\t 40 kB\n")
    _write(proc / "11" / "task" / "11" / "children", "")
    # PID 12 disappeared between reading the child list and reading status.

    assert process_tree_rss(10, proc=proc) == 140 * 1024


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
