"""Real SQL + scheduler end-to-end on the isolated loopback *_test database.

Reuses the likes fixture (full migration, Auth roles, cleanup). The AI server is always
an httpx.MockTransport; no real Supabase or AI service is contacted. Run sequentially.
"""

import asyncio
import json
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone

import httpx
import psycopg
import pytest
from psycopg.rows import dict_row

from ai_helpers import unit
from classicfy_backend import main
from classicfy_backend.config import Settings
from classicfy_backend.repositories.embeddings import EmbeddingRepository, SnapshotDataError
from classicfy_backend.repositories.likes import LikeRepository
from classicfy_backend.schemas.ai import EraResult
from classicfy_backend.services.ai_client import AIClient
from classicfy_backend.services.embedding_scheduler import EmbeddingScheduler
from classicfy_backend.services.embedding_service import EmbeddingService
from conftest import AUTH_HEADERS, USER_A, USER_B
from test_likes_sql import ERAS, likes_sql, snapshot as dump_db, seed_embeddings  # noqa: F401
from test_users_sql import profile_database  # noqa: F401  (fixture dependency of likes_sql)

BASE = "/api/v1/users/me/likes"
PERFORMANCE_VECTOR = unit(2)


@pytest.fixture
def db(likes_sql):
    client, url, likes = likes_sql
    with psycopg.connect(url) as connection:
        connection.execute('UPDATE public.performance SET "performanceEmbedding" = %s',
                           (json.dumps(PERFORMANCE_VECTOR),))
    return client, url, likes, EmbeddingRepository(Settings(database_url=url))


def complete_era(url, user, era, position):
    """Mark an A/B era complete with a fixed initial vector (what Cold Start would store)."""
    index = ERAS.index(era) + 1
    with psycopg.connect(url) as connection:
        connection.execute(f'UPDATE public.user_profile SET "isEraColdStart"[{index}] = 1 WHERE "userID" = %s', (user,))
        connection.execute(
            '''INSERT INTO public.user_era_embedding ("userID", "eraGroup", "embedding", "abInitialEmbedding", "updatedAt")
               VALUES (%s, %s, %s, %s, '2026-01-01T00:00:00Z')
               ON CONFLICT ("userID", "eraGroup") DO UPDATE SET "abInitialEmbedding" = EXCLUDED."abInitialEmbedding"''',
            (user, era, json.dumps(unit(position)), json.dumps(unit(position))))


def stored(url, user=USER_A):
    with psycopg.connect(url, row_factory=dict_row) as connection:
        rows = connection.execute(
            '''SELECT "eraGroup", "embedding"::text AS e, "abInitialEmbedding"::text AS ab, "updatedAt"
               FROM public.user_era_embedding WHERE "userID" = %s ORDER BY "eraGroup"''', (user,)).fetchall()
    return {row["eraGroup"]: {"embedding": json.loads(row["e"]) if row["e"] else None,
                              "ab": json.loads(row["ab"]) if row["ab"] else None,
                              "updatedAt": row["updatedAt"]} for row in rows}


def version(url, user=USER_A):
    with psycopg.connect(url) as connection:
        return connection.execute('SELECT "requestVersion" FROM public.user_profile WHERE "userID" = %s', (user,)).fetchone()[0]


def result(era, like_count, work_count, ab_weight, position=9):
    return EraResult(era, unit(position), like_count, work_count, ab_weight)


# ---- snapshot ------------------------------------------------------------------------
def test_snapshot_reads_version_ab_and_all_likes_consistently(db):
    _client, url, likes, repo = db
    complete_era(url, USER_A, "baroque", 4)
    for pid in ("r0-1", "r0-2", "r2-1"):  # r0-1 and r0-2 are performances of the same work
        likes.put(USER_A, pid)
    likes.put(USER_B, "r1-1")
    snap = repo.load_snapshot(USER_A)
    assert snap.version == version(url) == 3
    assert snap.ab_profiles == {"baroque": unit(4)}
    assert {(item.performance_id, item.composition_id, item.era_group) for item in snap.likes} == {
        ("r0-1", "c0", "baroque"), ("r0-2", "c0", "baroque"), ("r2-1", "c2", "romantic_impressionist")}
    assert all(item.embedding == PERFORMANCE_VECTOR and item.created_at.tzinfo for item in snap.likes)
    assert snap.target_eras == {"baroque", "romantic_impressionist"}  # union, classical absent


def test_snapshot_is_one_repeatable_read_only_transaction(db, monkeypatch):
    _client, _url, likes, repo = db
    likes.put(USER_A, "r0-1")
    seen = {}
    from classicfy_backend.repositories import embeddings as module
    real = module.read_connection

    @contextmanager
    def spying(settings):
        with real(settings) as connection:
            yield connection
            seen["isolation"] = connection.execute("SHOW transaction_isolation").fetchone()["transaction_isolation"]
            seen["read_only"] = connection.execute("SHOW transaction_read_only").fetchone()["transaction_read_only"]
    monkeypatch.setattr(module, "read_connection", spying)
    repo.load_snapshot(USER_A)
    assert seen == {"isolation": "repeatable read", "read_only": "on"}


def test_relike_sends_the_latest_created_at(db):
    _client, url, likes, repo = db
    first = likes.put(USER_A, "r0-1").createdAt
    likes.delete(USER_A, "r0-1")
    time.sleep(0.01)
    second = likes.put(USER_A, "r0-1").createdAt
    snap = repo.load_snapshot(USER_A)
    assert snap.likes[0].created_at == second and second > first


def test_empty_preferences_make_an_empty_snapshot(db):
    _client, _url, likes, repo = db
    assert repo.load_snapshot(USER_A).is_empty
    likes.put(USER_A, "r0-1")
    likes.delete(USER_A, "r0-1")
    snap = repo.load_snapshot(USER_A)
    assert snap.is_empty and snap.version == 2


def test_snapshot_with_unknown_profile_raises_not_found(db):
    from classicfy_backend.repositories.likes import ProfileNotFound
    from uuid import uuid4
    with pytest.raises(ProfileNotFound):
        db[3].load_snapshot(uuid4())


@pytest.mark.parametrize("damage", ["missing_ab", "null_embedding", "zero_embedding", "era_mismatch", "null_created"])
def test_bad_stored_data_is_an_error_not_silently_dropped(db, damage):
    _client, url, likes, repo = db
    likes.put(USER_A, "r0-1")
    with psycopg.connect(url) as connection:
        if damage == "missing_ab":
            connection.execute('''UPDATE public.user_profile SET "isEraColdStart" = ARRAY[0,1,0]::smallint[]
                                  WHERE "userID" = %s''', (USER_A,))
        elif damage == "null_embedding":
            connection.execute('''UPDATE public.performance SET "performanceEmbedding" = NULL WHERE "performanceID" = 'r0-1' ''')
        elif damage == "zero_embedding":
            connection.execute('''UPDATE public.performance SET "performanceEmbedding" = %s
                                  WHERE "performanceID" = 'r0-1' ''', (json.dumps([0.0] * 64),))
        elif damage == "era_mismatch":
            connection.execute('''UPDATE public.composition SET "eraGroup" = 'baroque' WHERE "compositionID" = 'c0' ''')
            connection.execute('''UPDATE public.performance SET "eraGroup" = 'classical_transition'
                                  WHERE "performanceID" = 'r0-1' ''')
        else:
            connection.execute('UPDATE public.user_like SET "createdAt" = NULL WHERE "userID" = %s', (USER_A,))
    with pytest.raises(SnapshotDataError):
        repo.load_snapshot(USER_A)


# ---- save ----------------------------------------------------------------------------
def test_save_upserts_preserves_ab_initial_and_never_changes_version(db):
    _client, url, likes, repo = db
    complete_era(url, USER_A, "baroque", 4)
    likes.put(USER_A, "r2-1")
    seed = stored(url, USER_B)  # untouched control user
    snap = repo.load_snapshot(USER_A)
    before = version(url)
    outcome = repo.save_results(snap, [result("baroque", 0, 0, 1.0), result("romantic_impressionist", 1, 1, 0.0)])
    assert outcome.stored and version(url) == before == snap.version
    rows = stored(url)
    assert rows["baroque"]["embedding"] == unit(9) and rows["baroque"]["ab"] == unit(4)  # ab fixed
    assert rows["baroque"]["updatedAt"] > datetime(2026, 1, 1, tzinfo=timezone.utc)  # DB save time, not seed
    assert rows["romantic_impressionist"]["embedding"] == unit(9)
    assert rows["romantic_impressionist"]["ab"] is None  # like-only era: ab stays NULL
    assert "classical_transition" not in rows            # non-target era untouched
    assert stored(url, USER_B) == seed
    with psycopg.connect(url) as connection:
        assert connection.execute('SELECT "isEraColdStart" FROM public.user_profile WHERE "userID" = %s',
                                  (USER_A,)).fetchone()[0] == [1, 0, 0]


def test_save_updates_existing_like_only_row_and_other_users_are_isolated(db):
    _client, url, likes, repo = db
    seed_embeddings(url)                       # both users have all three eras
    likes.put(USER_A, "r0-1")
    likes.put(USER_B, "r1-1")
    control = stored(url, USER_B)
    snap = repo.load_snapshot(USER_A)
    assert repo.save_results(snap, [result("baroque", 1, 1, 0.0)]).stored
    assert stored(url)["baroque"]["embedding"] == unit(9)
    assert stored(url)["classical_transition"]["embedding"] == [0.125] * 64  # non-target kept
    assert stored(url, USER_B) == control


def test_stale_version_is_rejected_without_any_write(db):
    _client, url, likes, repo = db
    likes.put(USER_A, "r0-1")
    snap = repo.load_snapshot(USER_A)
    likes.put(USER_A, "r0-2")                  # real change after the snapshot
    before = dump_db(url)
    outcome = repo.save_results(snap, [result("baroque", 1, 1, 0.0)])
    assert not outcome.stored and outcome.current_version == snap.version + 1
    assert dump_db(url) == before


def test_failure_on_a_later_era_rolls_back_every_era(db):
    _client, url, likes, repo = db
    seed_embeddings(url)
    likes.put(USER_A, "r0-1")
    likes.put(USER_A, "r1-1")
    snap = repo.load_snapshot(USER_A)
    before = dump_db(url)
    broken = EraResult("classical_transition", [1.0] * 3, 1, 1, 0.0)  # pgvector rejects wrong dimension
    from classicfy_backend.db import DatabaseQueryError
    with pytest.raises(DatabaseQueryError):
        repo.save_results(snap, [result("baroque", 1, 1, 0.0), broken])
    assert dump_db(url) == before             # the successful first UPSERT was rolled back too


def test_save_requires_results_for_exactly_the_snapshot_eras(db):
    _client, url, likes, repo = db
    likes.put(USER_A, "r0-1")
    from classicfy_backend.schemas.ai import ContractError
    with pytest.raises(ContractError):
        repo.save_results(repo.load_snapshot(USER_A), [result("classical_transition", 1, 1, 0.0)])
    assert stored(url) == {}


def test_late_response_cannot_recreate_a_row_deleted_with_the_last_like(db):
    _client, url, likes, repo = db
    likes.put(USER_A, "r0-1")
    assert repo.save_results(repo.load_snapshot(USER_A), [result("baroque", 1, 1, 0.0)]).stored
    snap = repo.load_snapshot(USER_A)         # in-flight calculation for this snapshot
    likes.delete(USER_A, "r0-1")              # incomplete era: row deleted by policy
    assert "baroque" not in stored(url)
    assert not repo.save_results(snap, [result("baroque", 1, 1, 0.0, 12)]).stored
    assert "baroque" not in stored(url)


def test_completed_era_survives_last_like_delete_and_gets_ab_only_result(db):
    _client, url, likes, repo = db
    complete_era(url, USER_A, "baroque", 4)
    likes.put(USER_A, "r0-1")
    likes.delete(USER_A, "r0-1")
    assert stored(url)["baroque"]["ab"] == unit(4)       # policy: preserved
    snap = repo.load_snapshot(USER_A)
    assert snap.target_eras == {"baroque"} and snap.likes == []
    assert repo.save_results(snap, [result("baroque", 0, 0, 1.0, 17)]).stored
    row = stored(url)["baroque"]
    assert row["embedding"] == unit(17) and row["ab"] == unit(4)


# ---- no DB resources held while waiting for the AI ------------------------------------
def test_no_transaction_or_profile_lock_is_held_during_the_ai_call(db):
    _client, url, likes, repo = db
    likes.put(USER_A, "r0-1")
    observed = {}

    def handler(request):
        body = json.loads(request.content)
        with psycopg.connect(url, autocommit=False) as other:
            other.execute('SELECT 1 FROM public.user_profile WHERE "userID" = %s FOR UPDATE NOWAIT', (USER_A,))
            observed["idle_in_tx"] = other.execute(
                '''SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()
                   AND pid <> pg_backend_pid() AND state LIKE 'idle in transaction%%' ''').fetchone()[0]
            observed["other_sessions"] = other.execute(
                '''SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()
                   AND pid <> pg_backend_pid() AND state <> 'idle' ''').fetchone()[0]
        observed["sent"] = body["requestVersion"]
        return httpx.Response(200, json=ok_response(body))

    async def main():
        http = httpx.AsyncClient(base_url="http://ai.test", transport=httpx.MockTransport(handler))
        try:
            return await EmbeddingService(repo, AIClient(http)).process(USER_A)
        finally:
            await http.aclose()
    outcome = asyncio.run(main())
    assert outcome.status == "stored" and observed["idle_in_tx"] == 0 and observed["other_sessions"] == 0
    assert observed["sent"] == 1


# ---- end to end: HTTP like -> debounce -> AI (mock) -> DB ----------------------------
def ok_response(body):
    """Independent reimplementation of the contract rules for the mock AI server."""
    ab = {item["eraGroup"] for item in body["abProfiles"]}
    eras = sorted(ab | {item["eraGroup"] for item in body["likes"]})
    entries = []
    for era in eras:
        in_era = [item for item in body["likes"] if item["eraGroup"] == era]
        works = len({item["compositionID"] for item in in_era})
        weight = 0.0 if era not in ab else (1.0 if works == 0 else 0.3 if works == 1 else 0.0)
        entries.append({"eraGroup": era, "embedding": unit(30 + len(in_era)), "likeCount": len(in_era),
                        "workCount": works, "abWeight": weight})
    return {"userID": body["userID"], "requestVersion": body["requestVersion"],
            "computedAt": "2026-12-01T01:00:00Z", "eraEmbeddings": entries}


class MockAI:
    def __init__(self):
        self.requests = []
        self.hook = None
        self.status = 200

    def __call__(self, request):
        body = json.loads(request.content)
        self.requests.append(body)
        if self.hook:
            self.hook(body)
        if self.status != 200:
            return httpx.Response(self.status)
        return httpx.Response(200, json=ok_response(body))


def wait_for(condition, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def pipeline(monkeypatch):
    """Start the real scheduler (mock AI transport) before the app client is created."""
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
    return ai, holder


def test_end_to_end_store_without_touching_version_and_only_for_real_changes(pipeline, db):
    ai, holder = pipeline
    client, url, _likes, _repo = db
    assert client.put(BASE + "/r0-1").status_code == 201
    assert wait_for(lambda: "baroque" in stored(url))
    assert stored(url)["baroque"]["embedding"] == unit(31) and stored(url)["baroque"]["ab"] is None
    assert version(url) == 1 and len(ai.requests) == 1
    assert ai.requests[0]["likes"][0]["performanceID"] == "r0-1"
    assert set(ai.requests[0]) == {"userID", "requestVersion", "abProfiles", "likes"}
    # duplicate PUT, missing DELETE and GET create no AI work
    client.put(BASE + "/r0-1"); client.delete(BASE + "/r0-2"); client.get(BASE)
    time.sleep(0.5)
    assert len(ai.requests) == 1 and version(url) == 1
    # last like of an incomplete era removed: row deleted by policy, empty snapshot => no AI call
    client.delete(BASE + "/r0-1")
    time.sleep(0.6)
    assert "baroque" not in stored(url) and len(ai.requests) == 1 and version(url) == 2


def test_five_rapid_changes_cause_one_ai_request(pipeline, db, monkeypatch):
    """The quiet period is held open by a test gate (not by wall-clock luck): five real
    changes are committed and registered first, then the gate releases ONE calculation.
    Real-timer trailing-edge behaviour is covered in test_embedding_scheduler.py."""
    ai, holder = pipeline
    client, url, _likes, _repo = db
    scheduler = holder["scheduler"]
    gate = threading.Event()

    async def gated_debounce(_state):
        while not gate.is_set():
            await asyncio.sleep(0.01)
    monkeypatch.setattr(scheduler, "_debounce", gated_debounce)
    for number in range(1, 6):
        assert client.put(BASE + f"/r0-{number}").status_code == 201
    assert wait_for(lambda: getattr(scheduler.status(USER_A), "latest_version", None) == 5)
    assert ai.requests == [] and stored(url) == {}
    gate.set()
    assert wait_for(lambda: "baroque" in stored(url), 20)
    assert wait_for(lambda: scheduler.status(USER_A).task is None)
    assert len(ai.requests) == 1 and ai.requests[0]["requestVersion"] == 5 and len(ai.requests[0]["likes"]) == 5
    assert version(url) == 5


def test_change_during_ai_call_discards_stale_result_and_stores_the_latest(pipeline, db):
    ai, _holder = pipeline
    client, url, likes, _repo = db
    fired = []

    def hook(body):
        if not fired:
            fired.append(1)
            likes.put(USER_A, "r0-2")      # real change while the first calculation is in flight
    ai.hook = hook
    client.put(BASE + "/r0-1")
    assert wait_for(lambda: stored(url).get("baroque", {}).get("embedding") == unit(32))
    assert [r["requestVersion"] for r in ai.requests] == [1, 2]
    assert len(ai.requests[1]["likes"]) == 2 and version(url) == 2


def test_last_like_deleted_during_ai_call_does_not_resurrect_the_row(pipeline, db):
    ai, _holder = pipeline
    client, url, likes, _repo = db
    client.put(BASE + "/r0-1")
    assert wait_for(lambda: "baroque" in stored(url))
    fired = []

    def hook(body):
        if not fired:
            fired.append(1)
            likes.delete(USER_A, "r0-1")   # last baroque like (A/B incomplete): row deleted by policy
    ai.hook = hook
    client.put(BASE + "/r1-1")             # second calculation covers baroque + classical
    assert wait_for(lambda: stored(url).get("classical_transition", {}).get("embedding") == unit(31))
    assert "baroque" not in stored(url)    # the stale v2 response was discarded, not stored
    assert [request["requestVersion"] for request in ai.requests] == [1, 2, 3]
    assert [item["eraGroup"] for item in ai.requests[2]["likes"]] == ["classical_transition"]
    assert version(url) == 3


def test_persistent_ai_failure_keeps_old_embeddings_and_likes(pipeline, db):
    ai, _holder = pipeline
    client, url, _likes, _repo = db
    client.put(BASE + "/r0-1")
    assert wait_for(lambda: "baroque" in stored(url))
    good = stored(url)["baroque"]
    ai.status = 500
    client.put(BASE + "/r0-2")
    assert wait_for(lambda: len(ai.requests) == 4)       # 1 success + first try + 2 retries
    time.sleep(0.4)
    assert len(ai.requests) == 4 and stored(url)["baroque"] == good
    assert client.get(BASE).json()["total"] == 2 and version(url) == 2
    ai.status = 200
    client.put(BASE + "/r0-3")                            # a new real change resumes normal work
    assert wait_for(lambda: stored(url)["baroque"]["embedding"] == unit(33))


def test_two_users_are_calculated_and_stored_independently(pipeline, db):
    ai, _holder = pipeline
    client, url, _likes, _repo = db
    client.put(BASE + "/r0-1")
    client.put(BASE + "/r2-1", headers={"Authorization": "Bearer test-user-b"})
    assert wait_for(lambda: "baroque" in stored(url) and "romantic_impressionist" in stored(url, USER_B))
    assert set(stored(url)) == {"baroque"} and set(stored(url, USER_B)) == {"romantic_impressionist"}
    assert {request["userID"] for request in ai.requests} == {str(USER_A), str(USER_B)}


def test_save_waits_for_the_profile_lock_then_rechecks_the_version(db):
    """Version check + writes happen under the row lock: a change committed while the
    save is blocked on that lock must make the save a no-op."""
    from concurrent.futures import ThreadPoolExecutor
    _client, url, likes, repo = db
    likes.put(USER_A, "r0-1")
    snap = repo.load_snapshot(USER_A)
    holder = psycopg.connect(url)
    try:
        holder.execute('SELECT 1 FROM public.user_profile WHERE "userID" = %s FOR UPDATE', (USER_A,))
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(repo.save_results, snap, [result("baroque", 1, 1, 0.0)])
            time.sleep(0.4)
            assert not future.done()                 # blocked behind the taste writer's lock
            holder.execute('UPDATE public.user_profile SET "requestVersion" = "requestVersion" + 1 '
                           'WHERE "userID" = %s', (USER_A,))
            holder.commit()
            outcome = future.result(timeout=10)
    finally:
        holder.close()
    assert not outcome.stored and outcome.current_version == snap.version + 1
    assert stored(url) == {}
