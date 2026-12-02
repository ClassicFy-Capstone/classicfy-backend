"""Scheduler state snapshot and ensure_current as used by the recommendation API.

Uses the real scheduler with the scripted fake service from test_embedding_scheduler; the
snapshot is read from a worker thread exactly like a synchronous router would.
"""

import asyncio
import dataclasses

import pytest

from ai_helpers import wait_idle
from classicfy_backend.services.ai_client import PermanentEmbeddingError
from classicfy_backend.services.embedding_scheduler import EmbeddingScheduler, UserStateSnapshot
from classicfy_backend.services.ranking import decide_freshness
from conftest import USER_A, USER_B
from test_embedding_scheduler import FakeHttp, FakeService, run, settings


async def read(scheduler, user=USER_A):
    return await asyncio.to_thread(scheduler.state_snapshot, user)


def test_snapshot_is_none_before_start_after_stop_and_for_unknown_users():
    async def main():
        service = FakeService()
        service.db_version[USER_A] = 1
        scheduler = EmbeddingScheduler(settings(), service, FakeHttp())
        assert scheduler.state_snapshot(USER_A) is None            # not started
        await scheduler.start()
        assert scheduler.state_snapshot(USER_A) is None            # no state for this user
        scheduler.notify(USER_A, 1)
        await wait_idle(scheduler)
        assert scheduler.state_snapshot(USER_A) is not None
        await scheduler.stop()
        assert scheduler.state_snapshot(USER_A) is None            # closing
    asyncio.run(main())


def test_snapshot_is_an_immutable_copy_and_status_is_unchanged():
    async def scenario(scheduler, service):
        service.db_version[USER_A] = 2
        scheduler.notify(USER_A, 2)
        await wait_idle(scheduler)
        snapshot = await read(scheduler)
        assert snapshot == UserStateSnapshot(latest_version=2, done_version=2, failed_version=None, running=False)
        with pytest.raises(dataclasses.FrozenInstanceError):
            snapshot.done_version = 99
        live = scheduler.status(USER_A)
        assert live.done_version == 2 and live.task is None        # existing interface still works
        scheduler.notify(USER_A, 3)
        assert snapshot.done_version == 2                           # old copy never changes
    run(scenario)


def test_running_state_is_visible_without_waiting_for_the_ai_call():
    async def scenario(scheduler, service):
        service.gate = asyncio.Event()
        service.db_version[USER_A] = 4
        scheduler.ensure_current(USER_A, 4)
        await asyncio.wait_for(service.entered.wait(), 5)
        snapshot = await read(scheduler)                            # returns while process() is blocked
        assert snapshot.running and snapshot.latest_version == 4 and snapshot.done_version == -1
        assert decide_freshness(snapshot, 4) == "refreshing"
        service.gate.set()
        await wait_idle(scheduler)
        assert decide_freshness(await read(scheduler), 4) == "confirmed_current"
    run(scenario)


def test_repeated_ensure_current_for_one_version_computes_once():
    async def scenario(scheduler, service):
        service.db_version[USER_A] = 7
        for _ in range(5):
            scheduler.ensure_current(USER_A, 7)
        await wait_idle(scheduler)
        scheduler.ensure_current(USER_A, 7)                         # already done
        await wait_idle(scheduler)
        assert service.calls == [(USER_A, 7)]
    run(scenario)


def test_a_failed_version_is_reported_and_not_forced_again():
    async def scenario(scheduler, service):
        service.db_version[USER_A] = 3
        service.script = [PermanentEmbeddingError("bad")]
        scheduler.notify(USER_A, 3)
        await wait_idle(scheduler)
        snapshot = await read(scheduler)
        assert snapshot.failed_version == 3 and not snapshot.running
        assert decide_freshness(snapshot, 3) == "refresh_failed"
        scheduler.ensure_current(USER_A, 3)                         # recommendation request, same version
        await wait_idle(scheduler)
        assert len(service.calls) == 1
        assert decide_freshness(await read(scheduler), 3) == "refresh_failed"
        # an older failure is not mistaken for the current version
        service.db_version[USER_A] = 4
        service.script = []
        scheduler.notify(USER_A, 4)
        await wait_idle(scheduler)
        assert decide_freshness(await read(scheduler), 4) == "confirmed_current"
        assert decide_freshness(await read(scheduler), 5) == "unknown"
    run(scenario)


def test_state_read_before_the_db_snapshot_never_confirms_a_newer_version():
    async def scenario(scheduler, service):
        service.db_version[USER_A] = 5
        scheduler.notify(USER_A, 5)
        await wait_idle(scheduler)
        before_db_snapshot = await read(scheduler)                  # router reads state first
        db_version_seen_by_request = 6                              # a like committed meanwhile
        assert decide_freshness(before_db_snapshot, db_version_seen_by_request) == "unknown"
        assert decide_freshness(before_db_snapshot, 5) == "confirmed_current"
    run(scenario)


def test_after_a_restart_nothing_is_confirmed_and_a_refresh_can_be_requested():
    async def main():
        first_service = FakeService()
        first =  EmbeddingScheduler(settings(), first_service, FakeHttp())
        await first.start()
        first_service.db_version[USER_A] = 9
        first.notify(USER_A, 9)
        await wait_idle(first)
        assert decide_freshness(await read(first), 9) == "confirmed_current"
        await first.stop()

        second_service = FakeService()                              # new process, empty memory
        second = EmbeddingScheduler(settings(), second_service, FakeHttp())
        await second.start()
        try:
            assert await read(second) is None
            assert decide_freshness(await read(second), 9) == "unknown"
            second_service.db_version[USER_A] = 9
            second.ensure_current(USER_A, 9)
            await wait_idle(second)
            assert second_service.calls == [(USER_A, 9)]
            assert decide_freshness(await read(second), 9) == "confirmed_current"
        finally:
            await second.stop()
    asyncio.run(main())


def test_states_of_different_users_stay_separate():
    async def scenario(scheduler, service):
        service.db_version.update({USER_A: 1, USER_B: 8})
        scheduler.notify(USER_B, 8)
        await wait_idle(scheduler)
        assert await read(scheduler, USER_A) is None
        assert (await read(scheduler, USER_B)).done_version == 8
    run(scenario)
