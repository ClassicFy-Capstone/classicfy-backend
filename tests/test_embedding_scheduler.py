"""Scheduler behaviour with a scripted fake service (no DB, no HTTP, tiny real timers)."""

import asyncio
import threading
from uuid import UUID

import pytest

from ai_helpers import wait_idle
from classicfy_backend.config import Settings
from classicfy_backend.services.ai_client import PermanentEmbeddingError, TransientEmbeddingError
from classicfy_backend.services.embedding_scheduler import EmbeddingScheduler
from classicfy_backend.services.embedding_service import ProcessOutcome
from conftest import USER_A, USER_B

USER_C = UUID("550e8400-e29b-41d4-a716-446655440002")


class FakeService:
    """process() returns scripted outcomes; default: stored at the DB version it 'reads'."""

    def __init__(self):
        self.db_version = {}          # user -> current DB version (what a fresh snapshot sees)
        self.calls = []               # (user, snapshot version)
        self.script = []              # optional queue of outcomes/exceptions
        self.gate = None              # asyncio.Event to hold calls in flight
        self.entered = asyncio.Event()
        self.running = {}
        self.max_per_user = 0

    async def process(self, user_id):
        version = self.db_version.get(user_id, 0)
        self.calls.append((user_id, version))
        self.running[user_id] = self.running.get(user_id, 0) + 1
        self.max_per_user = max(self.max_per_user, self.running[user_id])
        self.entered.set()
        try:
            if self.gate is not None:
                await self.gate.wait()
            if self.script:
                item = self.script.pop(0)
                if isinstance(item, Exception):
                    raise item
                return item
            return ProcessOutcome("stored", version)
        finally:
            self.running[user_id] -= 1


def settings(**overrides):
    values = dict(ai_debounce_seconds=0.05, ai_retry_delays_seconds=(0.0, 0.0), ai_max_retries=2,
                  ai_max_concurrency=2)
    values.update(overrides)
    return Settings(**values)


async def settle(scheduler):
    await wait_idle(scheduler)


class FakeHttp:
    closed = False

    async def aclose(self):
        self.closed = True


def run(scenario, **overrides):
    async def main():
        service = FakeService()
        scheduler = EmbeddingScheduler(settings(**overrides), service, FakeHttp())
        await scheduler.start()
        try:
            await scenario(scheduler, service)
        finally:
            await scheduler.stop()
    asyncio.run(main())


def test_five_changes_in_one_window_trigger_one_calculation():
    async def scenario(scheduler, service):
        for version in range(1, 6):
            service.db_version[USER_A] = version
            scheduler.notify(USER_A, version)
        await settle(scheduler)
        assert service.calls == [(USER_A, 5)]
        assert scheduler.status(USER_A).done_version == 5
    run(scenario)


def test_trailing_edge_debounce_restarts_on_each_real_change():
    async def scenario(scheduler, service):
        for version in (1, 2, 3):
            service.db_version[USER_A] = version
            scheduler.notify(USER_A, version)
            await asyncio.sleep(0.06)  # shorter than the window; each change restarts it
        await settle(scheduler)
        assert service.calls == [(USER_A, 3)]
    run(scenario, ai_debounce_seconds=0.15)


def test_notify_is_thread_safe_and_collapses_to_one_call():
    async def scenario(scheduler, service):
        service.db_version[USER_A] = 5

        def producer(version):
            scheduler.notify(USER_A, version)
        threads = [threading.Thread(target=producer, args=(v,)) for v in range(1, 6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        await asyncio.sleep(0)  # let the threadsafe callbacks run
        await settle(scheduler)
        assert service.calls == [(USER_A, 5)]
    run(scenario, ai_debounce_seconds=0.3)


def test_users_are_debounced_independently():
    async def scenario(scheduler, service):
        service.db_version.update({USER_A: 1, USER_B: 7})
        scheduler.notify(USER_A, 1)
        scheduler.notify(USER_B, 7)
        await settle(scheduler)
        assert sorted(service.calls, key=str) == [(USER_A, 1), (USER_B, 7)]
    run(scenario)


def test_reverse_order_and_duplicate_versions_do_not_reset_or_recompute():
    async def scenario(scheduler, service):
        service.db_version[USER_A] = 5
        scheduler.notify(USER_A, 5)
        scheduler.notify(USER_A, 4)   # late older event
        scheduler.notify(USER_A, 5)   # duplicate
        await settle(scheduler)
        assert service.calls == [(USER_A, 5)]
        scheduler.notify(USER_A, 3)   # already covered by done_version
        scheduler.notify(USER_A, 5)
        await asyncio.sleep(0.15)
        await settle(scheduler)
        assert len(service.calls) == 1 and scheduler.status(USER_A).task is None
    run(scenario)


def test_snapshot_newer_than_event_makes_later_event_a_no_op():
    async def scenario(scheduler, service):
        service.db_version[USER_A] = 5       # commit 5 already visible; only event 4 arrived
        scheduler.notify(USER_A, 4)
        await settle(scheduler)
        scheduler.notify(USER_A, 5)          # the late event for what was already computed
        await asyncio.sleep(0.15)
        assert service.calls == [(USER_A, 5)]
    run(scenario)


def test_change_during_flight_is_computed_afterwards_and_never_overlaps():
    async def scenario(scheduler, service):
        service.gate = asyncio.Event()
        service.db_version[USER_A] = 1
        scheduler.notify(USER_A, 1)
        await asyncio.wait_for(service.entered.wait(), 5)
        service.db_version[USER_A] = 2
        scheduler.notify(USER_A, 2)          # arrives while version 1 is being computed
        await asyncio.sleep(0.15)
        assert len(service.calls) == 1       # not cancelled, not overlapped
        service.gate.set()
        await settle(scheduler)
        assert service.calls == [(USER_A, 1), (USER_A, 2)]
        assert service.max_per_user == 1
        assert scheduler.status(USER_A).done_version == 2
    run(scenario)


def test_global_concurrency_limit_and_one_in_flight_per_user():
    async def scenario(scheduler, service):
        service.gate = asyncio.Event()
        users = [UUID(int=i) for i in range(1, 6)]
        for user in users:
            service.db_version[user] = 1
            scheduler.notify(user, 1)
        await asyncio.sleep(0.3)
        assert scheduler.active == 2 and len(service.calls) == 2
        service.gate.set()
        await settle(scheduler)
        assert len(service.calls) == 5 and scheduler.max_active == 2
        assert service.max_per_user == 1
    run(scenario, ai_max_concurrency=2)


def test_transient_failures_are_retried_then_stop_and_a_new_change_resumes():
    async def scenario(scheduler, service):
        service.db_version[USER_A] = 1
        service.script = [TransientEmbeddingError("x")] * 3
        scheduler.notify(USER_A, 1)
        await settle(scheduler)
        assert len(service.calls) == 3            # first attempt + 2 retries, then give up
        assert scheduler.status(USER_A).failed_version == 1
        scheduler.notify(USER_A, 1)               # same failed version is not re-registered
        scheduler.ensure_current(USER_A, 1)
        await asyncio.sleep(0.15)
        assert len(service.calls) == 3
        service.db_version[USER_A] = 2            # a real new change starts a fresh job
        scheduler.notify(USER_A, 2)
        await settle(scheduler)
        assert len(service.calls) == 4 and scheduler.status(USER_A).done_version == 2
        assert scheduler.status(USER_A).failed_version is None
    run(scenario)


def test_transient_then_success_stops_retrying():
    async def scenario(scheduler, service):
        service.db_version[USER_A] = 1
        service.script = [TransientEmbeddingError("x")]
        scheduler.notify(USER_A, 1)
        await settle(scheduler)
        assert len(service.calls) == 2 and scheduler.status(USER_A).done_version == 1
    run(scenario)


def test_permanent_failure_is_not_retried():
    async def scenario(scheduler, service):
        service.db_version[USER_A] = 1
        service.script = [PermanentEmbeddingError("422")]
        scheduler.notify(USER_A, 1)
        await settle(scheduler)
        assert len(service.calls) == 1 and scheduler.status(USER_A).failed_version == 1
    run(scenario)


def test_new_change_during_retry_wait_replaces_the_old_retry():
    async def scenario(scheduler, service):
        service.db_version[USER_A] = 1
        service.script = [TransientEmbeddingError("x")]
        scheduler.notify(USER_A, 1)
        await asyncio.wait_for(service.entered.wait(), 5)
        await asyncio.sleep(0.12)                 # first attempt failed, now waiting to retry
        service.db_version[USER_A] = 2
        scheduler.notify(USER_A, 2)
        await settle(scheduler)
        assert service.calls == [(USER_A, 1), (USER_A, 2)]  # no stale retry of version 1
    run(scenario, ai_retry_delays_seconds=(0.3,))


def test_stale_outcome_recomputes_with_the_newer_version():
    async def scenario(scheduler, service):
        service.db_version[USER_A] = 1
        service.script = [ProcessOutcome("stale", 2)]
        scheduler.notify(USER_A, 1)
        await asyncio.wait_for(service.entered.wait(), 5)
        service.db_version[USER_A] = 2
        await settle(scheduler)
        assert service.calls == [(USER_A, 1), (USER_A, 2)]
        scheduler.notify(USER_A, 2)               # its own late event is now a no-op
        await asyncio.sleep(0.15)
        assert len(service.calls) == 2 and scheduler.status(USER_A).done_version == 2
    run(scenario)


def test_unexpected_exception_does_not_wedge_the_user():
    async def scenario(scheduler, service):
        service.db_version[USER_A] = 1
        service.script = [RuntimeError("bug")]
        scheduler.notify(USER_A, 1)
        await settle(scheduler)
        assert scheduler.status(USER_A).task is None
        service.db_version[USER_A] = 2
        scheduler.notify(USER_A, 2)
        await settle(scheduler)
        assert service.calls[-1] == (USER_A, 2) and scheduler.status(USER_A).done_version == 2
    run(scenario)


def test_ensure_current_schedules_unknown_state_once():
    async def scenario(scheduler, service):
        service.db_version[USER_A] = 4
        scheduler.ensure_current(USER_A, 4)
        scheduler.ensure_current(USER_A, 4)
        await settle(scheduler)
        scheduler.ensure_current(USER_A, 4)
        await asyncio.sleep(0.1)
        assert service.calls == [(USER_A, 4)]
    run(scenario)


def test_stop_cancels_in_flight_work_closes_http_and_ignores_later_events():
    async def main():
        service = FakeService()
        service.gate = asyncio.Event()                # never released
        http = FakeHttp()
        scheduler = EmbeddingScheduler(settings(), service, http)
        await scheduler.start()
        scheduler.notify(USER_A, 1)
        await asyncio.wait_for(service.entered.wait(), 5)
        await asyncio.wait_for(scheduler.stop(), 5)
        assert http.closed and scheduler.status(USER_A).task is None
        scheduler.notify(USER_A, 2)                   # no task, no exception
        scheduler.notify(USER_B, 1)
        await asyncio.sleep(0.1)
        assert len(service.calls) == 1 and USER_B not in scheduler.states
    asyncio.run(main())


def test_notify_after_loop_is_closed_is_swallowed():
    scheduler = EmbeddingScheduler(settings(), FakeService(), FakeHttp())
    asyncio.run(scheduler.start())  # loop is closed when asyncio.run returns
    scheduler.notify(USER_A, 1)
    scheduler.ensure_current(USER_A, 2)
    assert USER_A not in scheduler.states


def test_notify_before_start_is_ignored():
    scheduler = EmbeddingScheduler(settings(), FakeService(), FakeHttp())
    scheduler.notify(USER_A, 1)
    assert scheduler.states == {}


@pytest.mark.parametrize("name", ["ai_debounce_seconds", "ai_max_concurrency"])
def test_settings_defaults_match_the_agreed_proposal(name):
    defaults = Settings()
    assert (defaults.ai_debounce_seconds, defaults.ai_connect_timeout_seconds,
            defaults.ai_read_timeout_seconds, defaults.ai_max_retries,
            tuple(defaults.ai_retry_delays_seconds), defaults.ai_max_concurrency) == (2.0, 3.0, 15.0, 2, (2.0, 5.0), 2)
    assert getattr(defaults, name) is not None


def test_change_during_an_empty_snapshot_is_computed_afterwards():
    async def scenario(scheduler, service):
        service.gate = asyncio.Event()
        service.db_version[USER_A] = 5
        service.script = [ProcessOutcome("empty", 5)]
        scheduler.notify(USER_A, 5)
        await asyncio.wait_for(service.entered.wait(), 5)
        service.db_version[USER_A] = 6
        scheduler.notify(USER_A, 6)        # commit 6 lands while the empty snapshot (v5) is processed
        service.gate.set()
        await settle(scheduler)
        assert service.calls == [(USER_A, 5), (USER_A, 6)]
        assert scheduler.status(USER_A).done_version == 6
    run(scenario)


def test_event_arriving_after_an_empty_result_starts_a_new_job():
    async def scenario(scheduler, service):
        service.db_version[USER_A] = 5
        service.script = [ProcessOutcome("empty", 5)]
        scheduler.notify(USER_A, 5)
        await settle(scheduler)
        assert scheduler.status(USER_A).task is None and scheduler.status(USER_A).done_version == 5
        service.db_version[USER_A] = 6
        scheduler.notify(USER_A, 6)        # its event was slower than the empty run
        await settle(scheduler)
        assert service.calls == [(USER_A, 5), (USER_A, 6)]
    run(scenario)


class GatedService:
    """Per-user gates and call times, to hold the global concurrency slot deterministically."""

    def __init__(self):
        self.db_version = {}
        self.gates = {}
        self.calls = []            # (user, version, loop time)
        self.fail_once = set()

    async def process(self, user_id):
        version = self.db_version.get(user_id, 0)
        self.calls.append((user_id, version, asyncio.get_running_loop().time()))
        gate = self.gates.get(user_id)
        if gate is not None:
            await gate.wait()
        if user_id in self.fail_once:
            self.fail_once.discard(user_id)
            raise TransientEmbeddingError("x")
        return ProcessOutcome("stored", version)


def run_gated(scenario, **overrides):
    async def main():
        service = GatedService()
        scheduler = EmbeddingScheduler(settings(**overrides), service, FakeHttp())
        await scheduler.start()
        try:
            await scenario(scheduler, service)
        finally:
            await scheduler.stop()
    asyncio.run(main())


DEBOUNCE_TOLERANCE = 0.03  # Windows timer resolution


def test_change_while_waiting_for_a_global_slot_gets_a_fresh_debounce_window():
    async def scenario(scheduler, service):
        loop = asyncio.get_running_loop()
        service.gates[USER_B] = asyncio.Event()           # B occupies the only slot
        service.db_version.update({USER_A: 1, USER_B: 1})
        scheduler.notify(USER_B, 1)
        while not service.calls:
            await asyncio.sleep(0.01)
        scheduler.notify(USER_A, 1)
        await asyncio.sleep(0.6)                          # A's debounce is over; A waits for the slot
        assert [call[0] for call in service.calls] == [USER_B]
        service.db_version[USER_A] = 2
        scheduler.notify(USER_A, 2)                       # new real change while queued
        changed_at = loop.time()
        service.gates[USER_B].set()                       # slot released right after the change
        await settle(scheduler)
        a_calls = [call for call in service.calls if call[0] == USER_A]
        assert [call[1] for call in a_calls] == [2]       # one calculation with the latest version
        assert a_calls[0][2] >= changed_at + 0.3 - DEBOUNCE_TOLERANCE, "started before the new quiet period elapsed"
    run_gated(scenario, ai_debounce_seconds=0.3, ai_max_concurrency=1)


def test_change_while_a_retry_waits_for_a_global_slot_gets_a_fresh_debounce_window():
    async def scenario(scheduler, service):
        loop = asyncio.get_running_loop()
        service.fail_once.add(USER_A)
        service.db_version.update({USER_A: 1, USER_B: 1})
        scheduler.notify(USER_A, 1)                       # fails at once, then waits 0.8s to retry
        await asyncio.sleep(0.1)
        service.gates[USER_B] = asyncio.Event()
        scheduler.notify(USER_B, 1)                       # B takes the slot during A's retry wait
        await asyncio.sleep(1.2)                          # A's retry delay is over; A waits for the slot
        assert [call[0] for call in service.calls].count(USER_A) == 1
        service.db_version[USER_A] = 2
        scheduler.notify(USER_A, 2)
        changed_at = loop.time()
        service.gates[USER_B].set()
        await settle(scheduler)
        a_calls = [call for call in service.calls if call[0] == USER_A]
        assert [call[1] for call in a_calls] == [1, 2]    # no stale retry of v1, one calc of v2
        assert a_calls[1][2] >= changed_at + 0.2 - DEBOUNCE_TOLERANCE, "retry skipped the quiet period"
    run_gated(scenario, ai_debounce_seconds=0.2, ai_max_concurrency=1, ai_retry_delays_seconds=(0.8,))


def test_unexpected_error_on_an_old_version_does_not_lose_the_newer_registered_version():
    async def scenario(scheduler, service):
        service.gate = asyncio.Event()
        service.db_version[USER_A] = 1
        service.script = [RuntimeError("bug")]
        scheduler.notify(USER_A, 1)
        await asyncio.wait_for(service.entered.wait(), 5)
        service.db_version[USER_A] = 2
        scheduler.notify(USER_A, 2)                       # registered while v1 is in flight
        service.gate.set()
        await settle(scheduler)                           # no further events are sent
        assert service.calls == [(USER_A, 1), (USER_A, 2)]
        assert scheduler.status(USER_A).done_version == 2
        assert scheduler.status(USER_A).failed_version is None
    run(scenario)


def test_unexpected_error_marks_only_that_version_failed_without_retrying_it():
    async def scenario(scheduler, service):
        service.db_version[USER_A] = 1
        service.script = [RuntimeError("bug")]
        scheduler.notify(USER_A, 1)
        await settle(scheduler)
        assert scheduler.status(USER_A).failed_version == 1 and scheduler.status(USER_A).task is None
        scheduler.notify(USER_A, 1)
        scheduler.ensure_current(USER_A, 1)               # same version: never re-registered
        await asyncio.sleep(0.15)
        assert len(service.calls) == 1
        service.db_version[USER_A] = 2
        scheduler.notify(USER_A, 2)                       # a higher version resumes normal work
        await settle(scheduler)
        assert service.calls[-1] == (USER_A, 2) and scheduler.status(USER_A).done_version == 2
    run(scenario)
