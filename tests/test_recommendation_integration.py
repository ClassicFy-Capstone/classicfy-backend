"""Recommendation GET -> real scheduler -> Mock AI -> isolated PostgreSQL, plus snapshot/race checks.

Reuses the embedding end-to-end fixtures (full unchanged migration, Auth roles, seeded works
c0/c1/c2 with performances r{era}-1..8). The AI server is always an httpx.MockTransport; no real
Supabase or AI service is contacted. The scheduler's quiet period is held open by a test gate
(no wall-clock luck). Run sequentially against the single isolated database.

Candidate vectors of work c0 are one-hot: r0-n = unit(n). A user vector unit(k) therefore ranks
r0-k first (cosine 1) and all others tie at 0, ordered by performanceID, so a changed
embedding visibly changes the ranking.
"""

import asyncio
import json
import logging
import threading
import time
from contextlib import contextmanager

import httpx
import psycopg
import pytest

from ai_helpers import unit
from classicfy_backend import main
from classicfy_backend.config import Settings
from classicfy_backend.main import app
from classicfy_backend.repositories import recommendations as recommendation_module
from classicfy_backend.repositories.recommendations import RecommendationRepository
from classicfy_backend.services.embedding_scheduler import UserStateSnapshot
from conftest import USER_A
from test_embedding_sql import MockAI, complete_era, db, ok_response, stored, version, wait_for  # noqa: F401
from test_likes_sql import likes_sql  # noqa: F401  (fixture dependency of db)
from test_users_sql import profile_database  # noqa: F401  (fixture dependency of likes_sql)

URL = "/api/v1/compositions/c0/recommendations"
TIED = ["r0-1", "r0-2", "r0-3", "r0-4", "r0-5", "r0-6", "r0-7", "r0-8"]


def order(body):
    return [item["performanceID"] for item in body["items"]]


def expected_order(top):
    return [f"r0-{top}"] + [pid for pid in TIED if pid != f"r0-{top}"]


class ScriptedAI(MockAI):
    """Contract-correct Mock AI whose returned user vector is chosen per requestVersion."""

    def __init__(self):
        super().__init__()
        self.positions = {}

    def __call__(self, request):
        body = json.loads(request.content)
        self.requests.append(body)
        if self.hook:
            self.hook(body)
        payload = ok_response(body)
        for entry in payload["eraEmbeddings"]:
            entry["embedding"] = unit(self.positions[body["requestVersion"]])
        return httpx.Response(200, json=payload)


class Gate:
    """Holds each scheduler quiet period open until the test releases it."""

    def __init__(self, count=2):
        self.events = [threading.Event() for _ in range(count)]
        self.entered = [threading.Event() for _ in range(count)]
        self.calls = 0

    async def debounce(self, _state):
        index = min(self.calls, len(self.events) - 1)
        self.calls += 1
        self.entered[index].set()
        while not self.events[index].is_set():
            await asyncio.sleep(0.01)


@pytest.fixture
def rec_env(monkeypatch):
    """Install the real scheduler (Mock AI transport, gated debounce); request before `db`."""
    ai, gate, holder = ScriptedAI(), Gate(), {}

    def build(_settings):
        from classicfy_backend.services.embedding_service import build_scheduler
        scheduler = build_scheduler(Settings(
            ai_server_url="http://ai.test", ai_debounce_seconds=0.1,
            ai_retry_delays_seconds=(0.0, 0.0)), transport=httpx.MockTransport(ai))
        scheduler._debounce = gate.debounce
        holder["scheduler"] = scheduler
        return scheduler
    monkeypatch.setattr(main, "build_scheduler", build)
    return ai, gate, holder


def prepare(url, likes):
    """Work c0 candidates r0-n = unit(n); baroque A/B completed with unit(4); one like -> version 1."""
    with psycopg.connect(url) as connection:
        for number in range(1, 9):
            connection.execute('UPDATE public.performance SET "performanceEmbedding" = %s '
                               'WHERE "performanceID" = %s', (json.dumps(unit(number)), f"r0-{number}"))
    complete_era(url, USER_A, "baroque", 4)
    likes.put(USER_A, "r0-1")      # repository call: commits the change but notifies no scheduler
    assert version(url) == 1


# ---- E: GET -> scheduler -> Mock AI -> PostgreSQL --------------------------------------
def test_get_ranks_with_the_stored_embedding_then_refresh_updates_database_and_ranking(rec_env, db):
    ai, gate, holder = rec_env
    client, url, likes, _repo = db
    prepare(url, likes)
    ai.positions = {1: 6}
    scheduler = holder["scheduler"]

    first = client.get(URL).json()                                  # restart-like: state unknown
    assert first["personalizationStatus"] == "personalized" and first["embeddingFreshness"] == "unknown"
    assert order(first) == expected_order(4) and first["items"][0]["similarityScore"] == 1.0
    assert ai.requests == [] and stored(url)["baroque"]["embedding"] == unit(4)   # did not wait for AI
    assert wait_for(lambda: gate.entered[0].is_set())

    second = client.get(URL).json()                                 # refresh pending: no duplicate work
    assert second["embeddingFreshness"] == "refreshing" and order(second) == expected_order(4)
    assert ai.requests == []

    gate.events[0].set()
    assert wait_for(lambda: stored(url)["baroque"]["embedding"] == unit(6))
    assert wait_for(lambda: scheduler.status(USER_A).task is None)
    assert stored(url)["baroque"]["ab"] == unit(4)                  # initial embedding preserved
    assert version(url) == 1                                        # requestVersion untouched by the AI save

    third = client.get(URL).json()
    assert order(third) == expected_order(6) and third["items"][0]["rank"] == 1
    assert third["embeddingFreshness"] == "confirmed_current"
    for _ in range(3):
        client.get(URL)
    time.sleep(0.3)
    assert len(ai.requests) == 1 and scheduler.status(USER_A).task is None   # same version: no new AI call
    request = ai.requests[0]
    assert request["requestVersion"] == 1 and request["abProfiles"][0]["embedding"] == unit(4)
    assert [like["performanceID"] for like in request["likes"]] == ["r0-1"]


def test_user_without_any_input_never_reaches_the_scheduler(rec_env, db):
    ai, gate, holder = rec_env
    client, url, likes, _repo = db
    body = client.get(URL).json()
    assert body["unavailableReason"] == "no_taste_input" and body["embeddingFreshness"] == "unknown"
    time.sleep(0.3)
    assert holder["scheduler"].status(USER_A) is None and ai.requests == [] and not gate.entered[0].is_set()


def test_deleting_every_like_does_not_schedule_even_though_the_version_is_raised(rec_env, db):
    ai, gate, holder = rec_env
    client, url, likes, _repo = db
    likes.put(USER_A, "r0-1")
    likes.delete(USER_A, "r0-1")
    assert version(url) == 2
    body = client.get(URL).json()
    assert body["unavailableReason"] == "no_taste_input"
    time.sleep(0.3)
    assert holder["scheduler"].status(USER_A) is None and ai.requests == []


# ---- F: like change during the refresh ---------------------------------------------------
def test_like_change_during_refresh_never_stores_a_stale_result_or_confirms_the_old_embedding(rec_env, db):
    ai, gate, holder = rec_env
    client, url, likes, _repo = db
    prepare(url, likes)
    ai.positions = {1: 6, 2: 7}
    fired = []

    def hook(_body):
        if not fired:
            fired.append(1)
            likes.put(USER_A, "r0-2")          # a real change commits while the version-1 call is in flight
    ai.hook = hook

    client.get(URL)
    gate.events[0].set()
    assert wait_for(lambda: len(ai.requests) == 1 and gate.entered[1].is_set())   # v1 discarded, v2 waiting
    assert version(url) == 2 and stored(url)["baroque"]["embedding"] == unit(4)   # stale v1 result not stored

    during = client.get(URL).json()            # old embedding, newer DB version
    assert order(during) == expected_order(4)
    assert during["embeddingFreshness"] == "refreshing"                          # never confirmed_current

    gate.events[1].set()
    assert wait_for(lambda: stored(url)["baroque"]["embedding"] == unit(7))
    assert wait_for(lambda: holder["scheduler"].status(USER_A).task is None)
    assert [request["requestVersion"] for request in ai.requests] == [1, 2]
    assert stored(url)["baroque"]["ab"] == unit(4) and version(url) == 2
    final = client.get(URL).json()
    assert order(final) == expected_order(7) and final["embeddingFreshness"] == "confirmed_current"


# ---- G: snapshot consistency and the state/DB race -------------------------------------
class InterferingConnection:
    """After the first statement (snapshot taken) another transaction commits changes."""

    def __init__(self, connection, interfere):
        self.connection, self.interfere, self.done = connection, interfere, False

    def execute(self, *args, **kwargs):
        result = self.connection.execute(*args, **kwargs)
        if not self.done:
            self.done = True
            self.interfere()
        return result


def test_all_repository_reads_share_one_snapshot_when_another_transaction_commits_midway(db, monkeypatch):
    _client, url, likes, _repo = db
    prepare(url, likes)
    real = recommendation_module.read_connection

    def interfere():
        with psycopg.connect(url) as connection:
            connection.execute('UPDATE public.user_era_embedding SET "embedding" = %s WHERE "userID" = %s',
                               (json.dumps(unit(9)), USER_A))
            connection.execute('UPDATE public.performance SET "performanceEmbedding" = %s '
                               'WHERE "performanceID" = %s', (json.dumps(unit(9)), "r0-8"))
        likes.put(USER_A, "r0-2")               # own transaction: new like and requestVersion 2

    @contextmanager
    def interfering(settings):
        with real(settings) as connection:
            yield InterferingConnection(connection, interfere)

    repository = RecommendationRepository(Settings(database_url=url))
    monkeypatch.setattr(recommendation_module, "read_connection", interfering)
    during = repository.load(USER_A, "c0")
    monkeypatch.setattr(recommendation_module, "read_connection", real)
    assert version(url) == 2                                              # the other change did commit
    assert during.request_version == 1                                    # ...but is invisible to this read
    assert json.loads(during.user_embedding) == unit(4)
    assert json.loads(next(row for row in during.candidates if row["performanceID"] == "r0-8")["embedding"]) == unit(8)
    after = repository.load(USER_A, "c0")
    assert after.request_version == 2 and json.loads(after.user_embedding) == unit(9)


def test_state_read_before_the_db_snapshot_never_confirms_a_version_committed_in_between(db):
    client, url, likes, _repo = db
    prepare(url, likes)

    class RacingScheduler:
        def __init__(self):
            self.calls = []

        def state_snapshot(self, _user):
            state = UserStateSnapshot(latest_version=1, done_version=1, failed_version=None, running=False)
            likes.put(USER_A, "r0-2")          # commits after the state was read, before the DB snapshot
            return state

        def ensure_current(self, user, requested_version):
            self.calls.append((user, requested_version))

    racing = RacingScheduler()
    app.state.embedding_scheduler = racing
    body = client.get(URL).json()
    assert version(url) == 2
    assert body["embeddingFreshness"] == "unknown" and racing.calls == [(USER_A, 2)]


def test_completed_cold_start_without_an_embedding_row_is_reported_for_operators(db, caplog):
    client, url, _likes, _repo = db
    with psycopg.connect(url) as connection:   # inconsistent state no flow produces
        connection.execute('UPDATE public.user_profile SET "isEraColdStart"[1] = 1 WHERE "userID" = %s', (USER_A,))
    with caplog.at_level(logging.WARNING, logger="classicfy.recommendation"):
        body = client.get(URL).json()
    assert body["personalizationStatus"] == "unavailable" and body["unavailableReason"] == "not_computed"
    assert body["total"] == 8 and body["rankedCount"] == 0           # general browsing still works
    assert any("cold start completed" in record.getMessage() for record in caplog.records)
    assert "0.0, 0.0" not in caplog.text                              # IDs only, never vectors
