"""Deterministic elastic queue, fairness and conversation admission tests."""

from __future__ import annotations

import asyncio
import time

import pytest
from llm_rosetta_ext.claude.transport._compat import LaneSaturatedError
from llm_rosetta_ext.claude.transport.admission import _Admission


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
    timeout: float | None = 1.0,
    deadline: float | None = None,
    elastic: bool = True,
):
    return await admission.acquire(
        provider,
        limit=limit,
        global_limit=global_limit,
        max_pending=max_pending,
        global_max_pending=32,
        timeout=timeout,
        deadline=deadline,
        session=session,
        elastic=elastic,
    )


async def test_new_arrival_cannot_bypass_an_older_waiter():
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


async def test_shared_capacity_round_robins_provider_fifos():
    resources = FakeResources(1)
    admission = _Admission(resources)  # type: ignore[arg-type]
    first = await _acquire(admission, "one", session="active")
    order = []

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


async def test_blocked_conversation_does_not_block_another_provider():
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


async def test_blocked_session_does_not_block_another_session_on_same_provider():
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


async def test_same_session_serializes_and_cancellation_releases_its_gate():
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
    finally:
        if not waiting.done():
            waiting.cancel()
        first.release()


async def test_lowering_target_preserves_active_and_zero_pauses_new_grants():
    resources = FakeResources(2)
    admission = _Admission(resources)  # type: ignore[arg-type]
    first = await _acquire(admission, session="first")
    second = await _acquire(admission, session="second")
    resources.target = 0
    admission.refresh_resources()
    waiting = asyncio.create_task(
        _acquire(
            admission, session="third", timeout=None, deadline=time.monotonic() + 0.03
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


async def test_growth_wakes_existing_waiter_without_another_arrival():
    resources = FakeResources(1)
    admission = _Admission(resources)  # type: ignore[arg-type]
    first = await _acquire(admission, session="first")
    waiting = asyncio.create_task(_acquire(admission, session="second", timeout=None))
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


async def test_explicit_hard_cap_wins_over_larger_elastic_target():
    resources = FakeResources(8)
    admission = _Admission(resources)  # type: ignore[arg-type]
    first = await _acquire(admission, "one", session="first", limit=1, global_limit=1)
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


async def test_fixed_mode_does_not_consult_resource_controller():
    resources = FakeResources(0)
    admission = _Admission(resources)  # type: ignore[arg-type]
    first = await _acquire(admission, session="first", limit=1, elastic=False)
    second = await _acquire(admission, "two", session="second", limit=1, elastic=False)
    try:
        assert admission.snapshot()["global"]["active"] == 2
        assert resources.calls == 0
        assert admission.snapshot()["resources"] is None
    finally:
        first.release()
        second.release()


async def test_fixed_override_after_elastic_disables_shared_resource_limit():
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


async def test_worker_sample_does_not_mutate_queue_until_event_loop_applies():
    resources = FakeResources(1)
    admission = _Admission(resources)  # type: ignore[arg-type]
    first = await _acquire(admission, session="first")
    waiting = asyncio.create_task(_acquire(admission, session="second", timeout=None))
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


async def test_upstream_status_is_not_a_local_capacity_input():
    """The controller has no upstream-status input; saturation stays local."""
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
