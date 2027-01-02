"""Local CPU and memory signals for elastic agent process admission.

The reader walks from the process's cgroup towards the cgroup root.  The
nearest finite quota wins; unlimited ancestors do not hide a constrained
child.  A limit and its current usage are read at the same level.  Linux
pressure and usage files are best-effort: an unreadable signal is unknown,
never zero load.  No file is written here.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True, slots=True)
class ResourceSnapshot:
    """One instantaneous view of the resources available to this process."""

    cpus: float | None
    memory_limit: int | None
    memory_current: int | None
    memory_available: int | None
    cpu_usage: float | None
    cpu_throttled: float | None
    memory_pressure: float | None
    cpu_pressure: float | None
    source: str

    def as_profile(self) -> dict[str, Any]:
        """Return JSON-safe facts without paths or process arguments."""
        return {
            "cpus": self.cpus,
            "memory_limit": self.memory_limit,
            "memory_current": self.memory_current,
            "memory_available": self.memory_available,
            "cpu_usage": self.cpu_usage,
            "cpu_throttled": self.cpu_throttled,
            "memory_pressure": self.memory_pressure,
            "cpu_pressure": self.cpu_pressure,
            "source": self.source,
        }


def _number(path: Path) -> float | None:
    try:
        return float(path.read_text(encoding="ascii").strip())
    except (OSError, ValueError):
        return None


def _quota(path: Path) -> float | None:
    try:
        fields = path.read_text(encoding="ascii").split()
    except OSError:
        return None
    if len(fields) < 2 or fields[0] == "max":
        return None
    try:
        quota, period = float(fields[0]), float(fields[1])
    except ValueError:
        return None
    return quota / period if period > 0 and quota > 0 else None


def _pressure(path: Path, kind: str) -> float | None:
    try:
        lines = path.read_text(encoding="ascii").splitlines()
    except OSError:
        return None
    for line in lines:
        fields = line.split()
        if fields and fields[0] == kind:
            for field in fields[1:]:
                if field.startswith("avg10="):
                    try:
                        return float(field.split("=", 1)[1]) / 100.0
                    except ValueError:
                        return None
    return None


def _cpu_stats(path: Path) -> tuple[float | None, float | None]:
    try:
        rows = dict(
            line.split(None, 1)
            for line in path.read_text(encoding="ascii").splitlines()
            if len(line.split(None, 1)) == 2
        )
        usage = float(rows["usage_usec"]) / 1_000_000
        # A cgroup without a delegated CPU quota controller has no
        # throttled_usec row.  It cannot throttle here, so report zero
        # instead of discarding the scope and walking up to an unrelated
        # ancestor's CPU usage.
        throttled = float(rows.get("throttled_usec", 0)) / 1_000_000
    except (OSError, KeyError, ValueError):
        return None, None
    return usage, throttled


def _cgroup_dirs(root: Path, proc: Path) -> list[Path]:
    """Return this process's cgroup and its ancestors, nearest first."""
    try:
        rows = (proc / "self" / "cgroup").read_text(encoding="ascii").splitlines()
        relative = next(
            line.split(":", 2)[2] for line in rows if line.startswith("0::")
        )
    except (OSError, StopIteration, IndexError):
        return [root]
    current = root / relative.lstrip("/")
    directories = [current]
    while current != root and root in current.parents:
        current = current.parent
        directories.append(current)
    return directories


def _meminfo(path: Path) -> tuple[int | None, int | None]:
    try:
        rows = dict(
            line.split(":", 1)
            for line in path.read_text(encoding="ascii").splitlines()
            if ":" in line
        )
        total = int(rows["MemTotal"].strip().split()[0]) * 1024
        available = int(rows["MemAvailable"].strip().split()[0]) * 1024
    except (OSError, KeyError, ValueError, IndexError):
        return None, None
    return total, available


def read_resources(
    root: str | os.PathLike[str] = "/sys/fs/cgroup",
    *,
    proc: str | os.PathLike[str] = "/proc",
    meminfo: str | os.PathLike[str] = "/proc/meminfo",
) -> ResourceSnapshot:
    """Read cgroup v2 quota, usage and pressure, with host fallbacks.

    Args:
        root: The cgroup v2 mount. Tests may point this at a simulated tree.
        proc: The procfs mount, used to find the current cgroup and RSS.
        meminfo: The host memory summary used when no finite cgroup limit exists.

    Returns:
        The nearest finite limits and the best available current usage.
    """
    base = Path(root)
    proc_root = Path(proc)
    directories = _cgroup_dirs(base, proc_root)
    cpus: float | None = None
    memory_limit: int | None = None
    memory_current: int | None = None
    cpu_usage: float | None = None
    cpu_throttled: float | None = None
    memory_pressure: float | None = None
    cpu_pressure: float | None = None
    cpu_source = False
    memory_source = False
    for directory in directories:
        if not cpu_source:
            quota = _quota(directory / "cpu.max")
            if quota is not None:
                cpus = quota
                cpu_usage, cpu_throttled = _cpu_stats(directory / "cpu.stat")
                cpu_source = True
        if not memory_source:
            raw_limit = _number(directory / "memory.max")
            if raw_limit is not None and raw_limit > 0:
                memory_limit = int(raw_limit)
                raw_current = _number(directory / "memory.current")
                memory_current = int(raw_current) if raw_current is not None else None
                memory_source = True
        if memory_pressure is None:
            memory_pressure = _pressure(directory / "memory.pressure", "some")
        if cpu_pressure is None:
            cpu_pressure = _pressure(directory / "cpu.pressure", "some")

    if not cpu_source:
        for directory in directories:
            cpu_usage, cpu_throttled = _cpu_stats(directory / "cpu.stat")
            if cpu_usage is not None:
                break
    affinity = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else 0
    if cpus is None:
        cpus = float(affinity or os.cpu_count() or 1)

    memory_available: int | None = None
    if memory_source and memory_current is not None and memory_limit is not None:
        memory_available = max(0, memory_limit - memory_current)
    else:
        total, available = _meminfo(Path(meminfo))
        if total is not None and available is not None:
            memory_limit = total
            memory_current = max(0, total - available)
            memory_available = available

    sources = []
    sources.append("cgroupv2" if cpu_source else "affinity")
    sources.append("cgroupv2" if memory_source else "meminfo")
    return ResourceSnapshot(
        cpus=cpus,
        memory_limit=memory_limit,
        memory_current=memory_current,
        memory_available=memory_available,
        cpu_usage=cpu_usage,
        cpu_throttled=cpu_throttled,
        memory_pressure=memory_pressure,
        cpu_pressure=cpu_pressure,
        source="+".join(sources),
    )


def process_start_ticks(pid: int, *, proc: str | os.PathLike[str] = "/proc") -> int:
    """Return the procfs start-time field that distinguishes PID reuse."""
    try:
        stat = (Path(proc) / str(pid) / "stat").read_text(encoding="ascii")
        return int(stat[stat.rfind(")") + 2 :].split()[19])
    except (OSError, ValueError, IndexError):
        return 0


def process_tree_rss(pid: int, *, proc: str | os.PathLike[str] = "/proc") -> int:
    """Return resident bytes for *pid* and its descendants, or zero.

    A short-lived child can disappear during the walk.  That is not an error;
    the next sample will include it if it is still alive.
    """
    base = Path(proc)
    total = 0
    pending = [pid]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if current in seen:
            continue
        seen.add(current)
        try:
            status = (base / str(current) / "status").read_text(encoding="ascii")
            rss = next(
                line for line in status.splitlines() if line.startswith("VmRSS:")
            )
            total += int(rss.split()[1]) * 1024
            children = base / str(current) / "task" / str(current) / "children"
            pending.extend(int(value) for value in children.read_text().split())
        except (OSError, StopIteration, ValueError, IndexError):
            continue
    return total


class ResourceController:
    """Conservative AIMD process target driven by local resource samples.

    The target can fall to zero to pause new admissions.  Existing processes
    are never signalled here; lowering the target only stops future grants.
    """

    def __init__(
        self,
        *,
        reader: Callable[[], ResourceSnapshot] = read_resources,
        rss_reader: Callable[[int], int] = process_tree_rss,
        clock: Callable[[], float] = time.monotonic,
        hard_cap: int = 0,
        initial_memory_bytes: int = 256 * 1024**2,
        sample_seconds: float = 2.0,
    ) -> None:
        self._reader = reader
        self._rss_reader = rss_reader
        self._clock = clock
        self._hard_cap = max(0, hard_cap)
        self._sample_seconds = max(0.1, sample_seconds)
        self._last_sample = float("-inf")
        self._last_cpu: tuple[float, float] | None = None
        self._target = 1.0
        self._ceiling = 1.0
        self._initial_memory = float(max(1, initial_memory_bytes))
        self._process_memory = self._initial_memory
        self._memory_samples = 0
        self._snapshot: ResourceSnapshot | None = None
        self._last_adjustment = "initial"
        self._active_pids: dict[int, int] = {}
        self._queue_pressure = False

    @property
    def sample_seconds(self) -> float:
        """The minimum interval between resource samples."""
        return self._sample_seconds

    def configure(self, *, hard_cap: int) -> None:
        """Apply an operator ceiling without killing active work."""
        hard_cap = max(0, hard_cap)
        if hard_cap != self._hard_cap:
            self._hard_cap = hard_cap
            self._last_sample = float("-inf")
            self._last_cpu = None
        if self._hard_cap:
            self._ceiling = min(self._ceiling, float(self._hard_cap))
            self._target = min(self._target, self._ceiling)

    def register(self, pid: int, started_ticks: int = 0) -> None:
        """Include one new child, identified by PID and procfs start time."""
        self._active_pids[pid] = started_ticks

    def unregister(self, pid: int, started_ticks: int = 0) -> None:
        """Forget a stopped child only if its identity still matches."""
        if self._active_pids.get(pid) == started_ticks:
            self._active_pids.pop(pid, None)

    def _sample(self, now: float, queue_pressure: bool) -> None:
        snap = self._reader()
        self._snapshot = snap
        current_cpu = (
            (snap.cpu_usage, snap.cpu_throttled)
            if snap.cpu_usage is not None and snap.cpu_throttled is not None
            else None
        )
        cpu_busy = 0.0
        throttled = 0.0
        if (
            current_cpu is not None
            and self._last_cpu is not None
            and self._last_sample != float("-inf")
        ):
            elapsed = max(0.001, now - self._last_sample)
            cpu_busy = max(0.0, current_cpu[0] - self._last_cpu[0]) / elapsed
            throttled = max(0.0, current_cpu[1] - self._last_cpu[1]) / elapsed
        self._last_cpu = current_cpu

        observed = []
        for pid, started_ticks in list(self._active_pids.items()):
            if started_ticks and process_start_ticks(pid) != started_ticks:
                self._active_pids.pop(pid, None)
                continue
            observed.append(self._rss_reader(pid))
        positive = [value for value in observed if value > 0]
        if positive:
            # Keep a high-water estimate while children are active.  A short
            # sample must not immediately admit another large process.
            self._process_memory = max(self._process_memory, float(max(positive)))
            self._memory_samples += 1
        elif not self._active_pids:
            # Once the lane is idle, decay slowly towards the initial estimate
            # instead of pinning capacity at a one-off historical maximum.
            self._process_memory = max(self._initial_memory, self._process_memory * 0.9)

        cpus = max(0.1, snap.cpus or 1.0)
        cpu_cap = max(0.0, cpus * 0.75)
        memory_cap: float | None = None
        if snap.memory_limit and snap.memory_current is not None:
            reserve = max(self._process_memory * 1.5, snap.memory_limit * 0.1)
            available = snap.memory_limit - snap.memory_current - reserve
            # memory.current already includes our active children.  Convert
            # remaining headroom back to a *total* process target, not an
            # additional target that would shrink as existing children grow.
            memory_cap = max(0.0, available / self._process_memory) + len(
                self._active_pids
            )
        elif snap.memory_available is not None:
            available = snap.memory_available - self._process_memory * 1.5
            memory_cap = max(0.0, available / self._process_memory) + len(
                self._active_pids
            )
        if not self._active_pids:
            # No process is running, so one must fit before the first grant.
            # Otherwise a sub-1.0 CPU quota would be rounded down to zero and
            # the lane could never start its first child.
            fits_one = memory_cap is None or memory_cap >= 1.0
            resource_cap = max(1.0, cpu_cap) if fits_one else 0.0
        else:
            resource_cap = cpu_cap if memory_cap is None else min(cpu_cap, memory_cap)
        if self._hard_cap:
            resource_cap = min(resource_cap, float(self._hard_cap))
        self._ceiling = max(0.0, resource_cap)

        pressure_known = (
            (current_cpu is not None and self._last_sample != float("-inf"))
            or snap.cpu_pressure is not None
            or snap.memory_pressure is not None
        )
        pressure = max(
            cpu_busy / cpus,
            throttled,
            snap.cpu_pressure or 0.0,
            snap.memory_pressure or 0.0,
        )
        if pressure_known and pressure >= 0.70:
            self._target = max(0.0, min(self._target * 0.5, self._ceiling))
            self._last_adjustment = "decrease"
        elif (
            pressure_known
            and pressure <= 0.35
            and queue_pressure
            and self._target < self._ceiling
        ):
            # Additive increase, at most one process per sample.  Demand must
            # be queued; an idle lane does not grow its target speculatively.
            self._target = min(self._ceiling, self._target + 1.0)
            self._last_adjustment = "increase"
        else:
            self._last_adjustment = "hold"
        self._target = max(0.0, min(self._target, self._ceiling))
        self._last_sample = now

    def limit(self, *, queue_pressure: bool | None = None) -> int:
        """Return the current whole-process admission target."""
        if queue_pressure is not None:
            self._queue_pressure = queue_pressure
        now = self._clock()
        if now - self._last_sample >= self._sample_seconds:
            self._sample(now, self._queue_pressure)
        return max(0, int(self._target))

    def snapshot(self) -> dict[str, Any]:
        """Return the current target and its latest resource evidence."""
        return {
            "target": max(0, int(self._target)),
            "ceiling": self._ceiling,
            "hard_cap": self._hard_cap,
            "active_processes": len(self._active_pids),
            "process_memory_bytes": int(self._process_memory),
            "process_memory_source": "process-tree RSS high-water; not PSS",
            "memory_samples": self._memory_samples,
            "adjustment": self._last_adjustment,
            "resources": self._snapshot.as_profile() if self._snapshot else None,
        }
