"""Real Router + Repository + scheduler on the isolated *_test database; the AI is a MockTransport.

No real Supabase or AI service is contacted. Repository-level concurrency is covered in
test_cold_start_sql.py; this file checks the HTTP -> COMMIT -> notify -> AI -> save chain.
"""

import asyncio
import json
import threading
import time
from contextlib import contextmanager

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

from ai_helpers import unit
from classicfy_backend import main
from classicfy_backend.config import Settings
from classicfy_backend.main import app
from classicfy_backend.repositories.cold_start import ColdStartRepository
from conftest import AUTH_HEADERS, USER_A
from test_cold_start_sql import (  # noqa: F401  (fixtures and helpers)
    PERFORMANCE_VECTORS, cold_sql, option_id, profile_row, stored_rows,
)
from test_embedding_sql import MockAI, wait_for
from test_users_sql import profile_database  # noqa: F401  (fixture dependency of cold_sql)

BASE = "/api/v1/users/me/cold-start"
LIKES = "/api/v1/users/me/likes"
A_BAROQUE = option_id("baroque", "A")
VECTOR = PERFORMANCE_VECTORS[A_BAROQUE]


def select(client, era="baroque", performance_id=A_BAROQUE):
    return client.post(f"{BASE}/{era}/selection", json={"performanceID": performance_id})


@pytest.fixture
def system(cold_sql, mock_auth, monkeypatch):
    """Real scheduler with a mock AI transport, started before the app client."""
    url, repository = cold_sql
    ai = MockAI()
    holder = {}

    def build(_settings):
        from classicfy_backend.services.embedding_service import build_scheduler
        scheduler = build_scheduler(Settings(
            ai_server_url="http://ai.test", ai_debounce_seconds=0.1,
            ai_retry_delays_seconds=(0.0, 0.0)), transport=httpx.MockTransport(ai))
        holder["scheduler"] = scheduler
        return scheduler
    monkeypatch.setattr(main, "build_scheduler", build)
    monkeypatch.setenv("CLASSICFY_DATABASE_URL", url)
    with TestClient(app, headers=AUTH_HEADERS) as client:
        yield client, url, ai, repository, holder["scheduler"]


def settled(scheduler):
    state = scheduler.status(USER_A)
    return state is not None and state.task is None


@contextmanager
def held_debounce(scheduler, monkeypatch):
    """Keep the scheduler's quiet period open until the test releases it.

    Notifies are still registered, but no AI call and no result save can happen while the
    gate is closed, so the freshly committed state can be read without a timing race. The
    wait is async (the event loop is never blocked) and is always released on exit; shutting
    the scheduler down also cancels a still-waiting task.
    """
    gate = threading.Event()

    async def gated(_state):
        while not gate.is_set():
            await asyncio.sleep(0.01)
    monkeypatch.setattr(scheduler, "_debounce", gated)
    try:
        yield gate
    finally:
        gate.set()


def observe_notifies(scheduler, url, monkeypatch):
    """Record what an independent connection sees at the moment of every real notify.

    Only committed data is visible to another connection, so this proves COMMIT happened
    first. Problems are recorded, never raised: the router swallows scheduler exceptions,
    so assertions must be made in the test body on the returned list.
    """
    seen, original = [], scheduler.notify

    def notify(user_id, version):
        entry = {"user": user_id, "version": version}
        try:
            with psycopg.connect(url, row_factory=dict_row) as connection:
                profile = connection.execute(
                    'SELECT "isEraColdStart" AS flags, "requestVersion" AS version '
                    'FROM public.user_profile WHERE "userID" = %s', (user_id,)).fetchone()
                rows = connection.execute(
                    '''SELECT "eraGroup", "embedding"::text AS e, "abInitialEmbedding"::text AS ab
                       FROM public.user_era_embedding WHERE "userID" = %s''', (user_id,)).fetchall()
            entry.update(flags=profile["flags"], db_version=profile["version"], rows={
                row["eraGroup"]: (json.loads(row["e"]) if row["e"] else None,
                                  json.loads(row["ab"]) if row["ab"] else None) for row in rows})
        except Exception as exc:  # noqa: BLE001 - reported through the entry
            entry["error"] = type(exc).__name__
        seen.append(entry)
        original(user_id, version)  # the real scheduler still receives the notify
        entry["forwarded"] = True
    monkeypatch.setattr(scheduler, "notify", notify)
    return seen


def test_completion_stores_both_vectors_then_the_ai_snapshot_carries_the_initial_vector(system, monkeypatch):
    client, url, ai, _repository, scheduler = system
    before = profile_row(url)["requestVersion"]
    with held_debounce(scheduler, monkeypatch) as gate:
        response = select(client)
        assert response.status_code == 201
        assert response.json() == {"eraGroup": "baroque", "isCompleted": True, "changed": True}
        # The AI is held back, so this read cannot see an AI result: both vectors are still
        # the approved performance's vector, and the scheduler has only registered the change.
        provisional = stored_rows(url)["baroque"]
        assert provisional["ab"] == provisional["embedding"] == VECTOR and provisional["updatedAt"] is not None
        assert profile_row(url)["requestVersion"] == before + 1
        assert wait_for(lambda: getattr(scheduler.status(USER_A), "latest_version", None) == before + 1)
        assert ai.requests == []
        gate.set()
        assert wait_for(lambda: stored_rows(url)["baroque"]["embedding"] == unit(30))
        assert wait_for(lambda: settled(scheduler))
    assert len(ai.requests) == 1
    request = ai.requests[0]
    assert request["requestVersion"] == before + 1 and request["likes"] == []
    assert request["abProfiles"] == [{"eraGroup": "baroque", "embedding": VECTOR}]
    after = stored_rows(url)["baroque"]
    assert after["ab"] == VECTOR  # the AI result replaced only the current embedding
    assert after["embedding"] == unit(30) != VECTOR
    # updatedAt is the time of the last write: the AI save is later than the Cold Start insert.
    assert after["updatedAt"] > provisional["updatedAt"]
    assert profile_row(url)["requestVersion"] == before + 1  # saving never touches the version
    status = client.get(BASE).json()["eras"][0]
    assert (status["isCompleted"], status["canStart"], status["hasEmbedding"], status["reason"]) == (
        True, False, True, "already_completed")


def test_notify_happens_only_after_the_real_commit_and_reaches_the_real_scheduler(system, monkeypatch):
    client, url, ai, _repository, scheduler = system
    seen = observe_notifies(scheduler, url, monkeypatch)
    before = profile_row(url)["requestVersion"]
    with held_debounce(scheduler, monkeypatch):
        assert select(client).status_code == 201
        assert len(seen) == 1, seen
        entry = seen[0]
        assert "error" not in entry and entry["forwarded"] is True
        assert entry["user"] == USER_A and entry["version"] == before + 1
        # An independent connection saw the committed completion at the moment of the notify.
        assert entry["flags"] == [1, 0, 0] and entry["db_version"] == entry["version"]
        assert entry["rows"] == {"baroque": (VECTOR, VECTOR)}
        # The real scheduler registered exactly that version.
        assert wait_for(lambda: getattr(scheduler.status(USER_A), "latest_version", None) == before + 1)
        # Requests that change nothing never notify again.
        assert select(client).status_code == 200
        assert select(client, performance_id=option_id("baroque", "B")).status_code == 200
        assert select(client, performance_id=option_id("classical_transition", "A")).status_code == 422
        assert client.get(BASE).status_code == 200
        assert len(seen) == 1
        assert ai.requests == []


def test_a_rejected_completion_does_not_notify_after_a_like_did(system, monkeypatch):
    client, url, ai, _repository, scheduler = system
    seen = observe_notifies(scheduler, url, monkeypatch)
    with held_debounce(scheduler, monkeypatch):
        assert client.put(f"{LIKES}/other-0-1").status_code == 201
        assert len(seen) == 1 and "error" not in seen[0] and seen[0]["flags"] == [0, 0, 0]
        assert select(client).status_code == 409
        assert len(seen) == 1 and seen[0]["version"] == seen[0]["db_version"] == 1
        assert profile_row(url)["requestVersion"] == 1
        assert ai.requests == []


def test_get_and_resubmission_create_no_ai_work_and_keep_the_version(system):
    client, url, ai, _repository, scheduler = system
    assert select(client).status_code == 201
    assert wait_for(lambda: len(ai.requests) == 1 and settled(scheduler))
    snapshot = (stored_rows(url), profile_row(url)["requestVersion"])
    assert client.get(BASE).status_code == 200
    for performance_id in (A_BAROQUE, option_id("baroque", "B"), A_BAROQUE):
        again = select(client, performance_id=performance_id)
        assert again.status_code == 200 and again.json()["changed"] is False
    assert select(client, performance_id=option_id("classical_transition", "A")).status_code == 422
    time.sleep(0.6)  # several debounce periods: nothing may have been scheduled
    assert len(ai.requests) == 1
    assert (stored_rows(url), profile_row(url)["requestVersion"]) == snapshot


def test_a_like_after_completion_uses_the_existing_ai_path_and_keeps_the_initial_vector(system):
    client, url, ai, _repository, scheduler = system
    assert select(client).status_code == 201
    assert wait_for(lambda: len(ai.requests) == 1 and settled(scheduler))
    assert client.get(BASE).json()["eras"][0]["canStart"] is False
    assert client.put(f"{LIKES}/other-0-1").status_code == 201  # a normal like of a completed era
    assert wait_for(lambda: len(ai.requests) == 2 and settled(scheduler))
    request = ai.requests[1]
    assert request["abProfiles"] == [{"eraGroup": "baroque", "embedding": VECTOR}]
    assert [item["performanceID"] for item in request["likes"]] == ["other-0-1"]
    assert wait_for(lambda: stored_rows(url)["baroque"]["embedding"] == unit(31))
    assert stored_rows(url)["baroque"]["ab"] == VECTOR
    assert [row["performanceID"] for row in _likes(url)] == ["other-0-1"]  # only the explicit like exists


def _likes(url):
    import psycopg
    from psycopg.rows import dict_row
    with psycopg.connect(url, row_factory=dict_row) as connection:
        return connection.execute('SELECT "performanceID" FROM public.user_like').fetchall()


def test_blocked_era_does_not_schedule_and_other_eras_still_complete(system):
    client, url, ai, _repository, scheduler = system
    assert client.put(f"{LIKES}/other-0-1").status_code == 201
    assert wait_for(lambda: len(ai.requests) == 1 and settled(scheduler))
    assert wait_for(lambda: "baroque" in stored_rows(url))
    rows, version = stored_rows(url), profile_row(url)["requestVersion"]
    blocked = select(client)
    assert blocked.status_code == 409 and blocked.json() == {"detail": "personalization exists"}
    assert (stored_rows(url), profile_row(url)["requestVersion"]) == (rows, version)
    time.sleep(0.4)
    assert len(ai.requests) == 1
    state = client.get(BASE).json()["eras"]
    assert [(item["canStart"], item["hasEmbedding"], item["reason"]) for item in state] == [
        (False, True, "personalization_exists"), (True, False, None), (True, False, None)]
    assert select(client, "classical_transition", option_id("classical_transition", "B")).status_code == 201
    assert wait_for(lambda: len(ai.requests) == 2 and settled(scheduler))
    assert {item["eraGroup"] for item in ai.requests[1]["abProfiles"]} == {"classical_transition"}


def test_ai_failure_keeps_the_completion_flag_and_the_provisional_embedding(system):
    client, url, ai, _repository, scheduler = system
    ai.status = 500
    assert select(client).status_code == 201
    assert wait_for(lambda: len(ai.requests) == 3)      # first attempt + two retries
    assert wait_for(lambda: settled(scheduler))
    time.sleep(0.4)
    assert len(ai.requests) == 3
    row = stored_rows(url)["baroque"]
    assert row["ab"] == row["embedding"] == VECTOR     # not recalculated, still usable and still fixed
    assert profile_row(url)["isEraColdStart"] == [1, 0, 0]
    assert client.get(BASE).json()["eras"][0]["isCompleted"] is True
    assert select(client).json()["changed"] is False


def test_without_an_ai_server_completion_is_201_and_everything_is_stored(cold_sql, mock_auth, monkeypatch):
    url, _repository = cold_sql
    monkeypatch.delenv("CLASSICFY_AI_SERVER_URL", raising=False)
    monkeypatch.setenv("CLASSICFY_DATABASE_URL", url)
    with TestClient(app, headers=AUTH_HEADERS) as client:
        assert app.state.embedding_scheduler is None
        assert select(client).status_code == 201
    row = stored_rows(url)["baroque"]
    assert row["ab"] == row["embedding"] == VECTOR
    assert profile_row(url)["isEraColdStart"] == [1, 0, 0] and profile_row(url)["requestVersion"] == 1


def test_a_stale_ai_response_is_discarded_and_the_new_completion_is_included(system):
    client, url, ai, repository, scheduler = system
    fired = []

    def complete_during_the_first_call(_body):
        if not fired:
            fired.append(1)  # a real completion commits while the first calculation is in flight
            repository.submit_selection(USER_A, "baroque", A_BAROQUE)
    ai.hook = complete_during_the_first_call
    assert client.put(f"{LIKES}/other-1-1").status_code == 201
    assert wait_for(lambda: len(ai.requests) == 2 and settled(scheduler))
    assert [request["requestVersion"] for request in ai.requests] == [1, 2]
    assert ai.requests[0]["abProfiles"] == []
    assert ai.requests[1]["abProfiles"] == [{"eraGroup": "baroque", "embedding": VECTOR}]
    assert wait_for(lambda: set(stored_rows(url)) == {"baroque", "classical_transition"})
    rows = stored_rows(url)
    assert rows["baroque"]["ab"] == VECTOR and rows["baroque"]["embedding"] == unit(30)
    assert profile_row(url)["requestVersion"] == 2
