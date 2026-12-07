"""Real SQL on the existing loopback-only disposable *_test database fixture.

Reusing the profile fixture runs the unchanged full migration and owns its Auth
roles/resources. Module fixtures run sequentially; do not run these with xdist
against one shared DB. No production DB or real Auth service is contacted.
"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from threading import Barrier, Event
import time

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
import pytest
from fastapi.testclient import TestClient
from pydantic import model_validator

from classicfy_backend.config import Settings
from classicfy_backend.db import DatabaseQueryError, DatabaseUnavailable
from classicfy_backend.main import app
from classicfy_backend.repositories import likes as likes_repository
from classicfy_backend.repositories.likes import LikeRepository, PerformanceNotFound, ProfileNotFound
from classicfy_backend.schemas.likes import LikeMutationResponse
from conftest import AUTH_HEADERS, USER_A, USER_B
from test_users_sql import profile_database  # Reuse safety checks and resource ownership.

BASE = "/api/v1/users/me/likes"
# Expectations follow the supplied specification, independently of the implementation.
# External team agreement on this order still needs confirmation (CHECK-01).
ERAS = ("baroque", "classical_transition", "romantic_impressionist")


@pytest.fixture
def likes_sql(profile_database, monkeypatch, mock_auth):
    monkeypatch.setenv("CLASSICFY_DATABASE_URL", profile_database)
    with psycopg.connect(profile_database) as connection:
        connection.execute("TRUNCATE public.user_profile CASCADE")
        connection.execute("DELETE FROM public.performance")
        connection.execute("DELETE FROM public.composition")
        connection.execute('UPDATE public.composer SET "name" = %s WHERE "composerID" = %s', ("Bach", "co1"))
        connection.execute('UPDATE public.artist SET "name" = %s WHERE "artistID" = %s', ("Artist", "a1"))
        connection.execute('INSERT INTO public.user_profile ("userID") VALUES (%s), (%s)', (USER_A, USER_B))
        for index, era in enumerate(ERAS):
            connection.execute('''INSERT INTO public.composition
                ("compositionID", "title", "composerID", "eraGroup") VALUES (%s, %s, 'co1', %s)''',
                (f"c{index}", f"Work {index}", era))
            for number in range(1, 9):
                connection.execute('''INSERT INTO public.performance
                    ("performanceID", "compositionID", "artistID", "eraGroup") VALUES (%s, %s, 'a1', %s)''',
                    (f"r{index}-{number}", f"c{index}", era))
    with TestClient(app, headers=AUTH_HEADERS) as client:
        yield client, profile_database, LikeRepository(Settings(database_url=profile_database))


def snapshot(url):
    """Always use a new connection so uncommitted/partial state cannot pass."""
    with psycopg.connect(url, row_factory=dict_row) as connection:
        return {
            "likes": connection.execute('SELECT * FROM public.user_like ORDER BY "userID", "performanceID"').fetchall(),
            "profiles": connection.execute('SELECT * FROM public.user_profile ORDER BY "userID"').fetchall(),
            "embeddings": connection.execute('SELECT * FROM public.user_era_embedding ORDER BY "userID", "eraGroup"').fetchall(),
        }


def user_state(url, user_id=USER_A):
    state = snapshot(url)
    ids = {row["performanceID"] for row in state["likes"] if row["userID"] == user_id}
    version = next(row["requestVersion"] for row in state["profiles"] if row["userID"] == user_id)
    return ids, version


def seed_embeddings(url):
    embedding = [0.125] * 64
    ab_initial_embedding = [0.125] * 32 + [-0.125] * 32
    with psycopg.connect(url) as connection:
        for user_id in (USER_A, USER_B):
            for era in ERAS:
                connection.execute('''INSERT INTO public.user_era_embedding
                    ("userID", "eraGroup", "embedding", "abInitialEmbedding", "updatedAt")
                    VALUES (%s, %s, %s, %s, clock_timestamp())''',
                    (user_id, era, str(embedding), str(ab_initial_embedding)))


def test_sql_lifecycle(likes_sql):
    _client, url, repository = likes_sql
    assert user_state(url) == (set(), 0)
    before = snapshot(url)
    assert repository.list(USER_A).model_dump() == {"items": [], "total": 0}
    assert snapshot(url) == before
    fixed_timestamp = datetime(2000, 1, 1, tzinfo=timezone.utc)
    steps = [
        ("put", "r0-1", True, {"r0-1"}, 1),
        ("put", "r0-1", False, {"r0-1"}, 1),
        ("put", "r0-2", True, {"r0-1", "r0-2"}, 2),
        ("delete", "r0-1", True, {"r0-2"}, 3),
        ("delete", "r0-1", False, {"r0-2"}, 3),
        ("delete", "r0-2", True, set(), 4),
        ("put", "r0-1", True, {"r0-1"}, 5),
    ]
    for step_number, (method, pid, changed, ids, version) in enumerate(steps):
        result = getattr(repository, method)(USER_A, pid)
        assert result.changed is changed
        assert user_state(url) == (ids, version)
        if method == "put":
            assert isinstance(result.createdAt, datetime)
            assert result.createdAt.utcoffset().total_seconds() == 0
            with psycopg.connect(url) as connection:
                stored = connection.execute('''SELECT "createdAt" FROM public.user_like
                    WHERE "userID" = %s AND "performanceID" = %s''', (USER_A, pid)).fetchone()[0]
                assert stored == result.createdAt
                if step_number == 0:
                    connection.execute('''UPDATE public.user_like SET "createdAt" = %s
                        WHERE "userID" = %s AND "performanceID" = %s''', (fixed_timestamp, USER_A, pid))
            if not changed:
                assert result.createdAt == fixed_timestamp
            elif pid == "r0-1" and version == 5:
                assert result.createdAt != fixed_timestamp
    # Same composition, different performances remain independent; default flags are all 0.
    assert snapshot(url)["profiles"][0]["isEraColdStart"] == [0, 0, 0]


def test_sql_list_order_metadata_read_only_and_user_isolation(likes_sql):
    client, url, repository = likes_sql
    for pid in ("r0-1", "r0-2", "r1-1"):
        repository.put(USER_A, pid)
    repository.put(USER_B, "r2-1")
    normal = client.get(BASE)
    assert normal.status_code == 200
    assert normal.json()["total"] == 3
    for row in normal.json()["items"]:
        assert row["compositionTitle"] == {"c0": "Work 0", "c1": "Work 1"}[row["compositionID"]]
        assert row["composerName"] == "Bach"
        assert row["artistName"] == "Artist"
    with psycopg.connect(url) as connection:
        connection.execute('UPDATE public.user_like SET "createdAt" = %s WHERE "userID" = %s',
                           (datetime(2026, 1, 1, tzinfo=timezone.utc), USER_A))
        connection.execute('''UPDATE public.user_like SET "createdAt" = %s
            WHERE "userID" = %s AND "performanceID" = 'r1-1' ''',
            (datetime(2026, 2, 1, tzinfo=timezone.utc), USER_A))
        connection.execute('UPDATE public.composer SET "name" = NULL')
        connection.execute('UPDATE public.artist SET "name" = NULL')
        connection.execute('UPDATE public.composition SET "title" = NULL')
    seed_embeddings(url)
    before = snapshot(url)
    response = client.get(BASE, params={"userID": str(USER_B), "eraGroup": "romantic_impressionist", "limit": 1})
    assert response.status_code == 200
    listing = response.json()
    assert listing["total"] == len(listing["items"]) == 3
    assert [row["performanceID"] for row in listing["items"]] == ["r1-1", "r0-1", "r0-2"]
    for row in listing["items"]:
        assert set(row) == {"performanceID", "compositionID", "compositionTitle", "composerID", "composerName",
                            "artistID", "artistName", "eraGroup", "createdAt", "features", "keywords"}
        assert row["compositionTitle"] is row["composerName"] is row["artistName"] is None
        assert row["features"] is row["keywords"] is None  # features not loaded in this fixture
        assert row["createdAt"].endswith("Z")
    b_headers = {"Authorization": "Bearer test-user-b"}
    assert [row["performanceID"] for row in client.get(BASE, headers=b_headers).json()["items"]] == ["r2-1"]
    assert snapshot(url) == before
    assert repository.delete(USER_A, "r2-1").changed is False
    assert snapshot(url) == before
    assert client.delete(BASE + "/r0-1", params={"userID": str(USER_B)}).json()["changed"]
    after = snapshot(url)
    for table in before:
        assert [row for row in after[table] if row["userID"] == USER_B] == [row for row in before[table] if row["userID"] == USER_B]


@pytest.mark.parametrize("method", ["put", "delete", "list"])
def test_sql_missing_profile_does_not_create(likes_sql, method):
    _client, url, repository = likes_sql
    with psycopg.connect(url) as connection:
        connection.execute('DELETE FROM public.user_profile WHERE "userID" = %s', (USER_B,))
    before = snapshot(url)
    with pytest.raises(ProfileNotFound):
        getattr(repository, method)(USER_B, *([] if method == "list" else ["r0-1"]))
    assert snapshot(url) == before


@pytest.mark.parametrize("method", ["put", "delete"])
def test_sql_missing_performance_changes_nothing(likes_sql, method):
    _client, url, repository = likes_sql
    seed_embeddings(url)
    before = snapshot(url)
    with pytest.raises(PerformanceNotFound):
        getattr(repository, method)(USER_A, "missing'; DELETE FROM public.user_like;--")
    assert snapshot(url) == before


def test_sql_untrusted_inputs_and_nul_never_control_writes(likes_sql):
    client, url, _repository = likes_sql
    untrusted = {"userID": str(USER_B), "requestVersion": 999, "createdAt": "1900-01-01T00:00:00Z",
                 "eraGroup": "romantic_impressionist", "isEraColdStart": [1, 1, 1], "performanceEmbedding": [99]}
    response = client.put(BASE + "/r0-1", json=untrusted, params={"userID": str(USER_B)})
    assert response.status_code == 201
    assert response.json()["createdAt"] != untrusted["createdAt"]
    assert user_state(url, USER_A) == ({"r0-1"}, 1)
    assert user_state(url, USER_B) == (set(), 0)
    assert all(row["isEraColdStart"] == [0, 0, 0] for row in snapshot(url)["profiles"])
    before = snapshot(url)
    for method in ("PUT", "DELETE"):
        assert client.request(method, BASE + "/r0%00-1").status_code == 422
    assert snapshot(url) == before
    assert client.request("DELETE", BASE + "/r0-1", json=untrusted, params={"userID": str(USER_B)}).json()["changed"]
    assert user_state(url, USER_A) == (set(), 2)
    assert user_state(url, USER_B) == (set(), 0)


@pytest.mark.parametrize("index", range(3))
@pytest.mark.parametrize("complete,remaining", [(False, True), (False, False), (True, True), (True, False)])
def test_sql_embedding_policy_and_mixed_indices(likes_sql, index, complete, remaining):
    _client, url, repository = likes_sql
    # Other positions are opposite, catching incorrect array indexing.
    flags = [int(not complete)] * 3
    flags[index] = int(complete)
    with psycopg.connect(url) as connection:
        connection.execute('UPDATE public.user_profile SET "isEraColdStart" = %s WHERE "userID" = %s', (flags, USER_A))
    seed_embeddings(url)
    before = snapshot(url)["embeddings"]
    target = f"r{index}-1"
    repository.put(USER_A, target)
    if remaining:
        repository.put(USER_A, f"r{index}-2")
    assert snapshot(url)["embeddings"] == before  # PUT never computes/updates embeddings.
    assert repository.delete(USER_A, target).changed
    expected = [row for row in before if not (
        not complete and not remaining and row["userID"] == USER_A and row["eraGroup"] == ERAS[index])]
    assert snapshot(url)["embeddings"] == expected
    after = snapshot(url)
    assert not repository.delete(USER_A, target).changed
    assert snapshot(url) == after


@pytest.mark.parametrize("index", range(3))
def test_sql_absent_embedding_and_repeated_delete_preserve_existing(likes_sql, index):
    _client, url, repository = likes_sql
    pid = f"r{index}-1"
    repository.put(USER_A, pid)
    assert repository.delete(USER_A, pid).changed  # No embedding row is a normal state.
    seed_embeddings(url)
    before = snapshot(url)
    assert not repository.delete(USER_A, pid).changed
    assert snapshot(url) == before  # Even a stale embedding survives a duplicate DELETE.


@contextmanager
def temporarily_drop_check(url, table, constraint):
    """Corruption injection only in the explicitly guarded disposable DB."""
    with psycopg.connect(url) as connection:
        definition = connection.execute('''SELECT pg_get_constraintdef(oid) FROM pg_constraint
            WHERE conrelid = %s::regclass AND conname = %s''', (f"public.{table}", constraint)).fetchone()[0]
        connection.execute(sql.SQL("ALTER TABLE public.{} DROP CONSTRAINT {}").format(
            sql.Identifier(table), sql.Identifier(constraint)))
    try:
        yield
    finally:
        with psycopg.connect(url) as connection:
            if table == "user_profile":
                connection.execute('UPDATE public.user_profile SET "isEraColdStart" = ARRAY[0,0,0]::smallint[]')
            else:
                connection.execute('''UPDATE public.performance p SET "eraGroup" = c."eraGroup"
                    FROM public.composition c WHERE p."compositionID" = c."compositionID"''')
            connection.execute(sql.SQL("ALTER TABLE public.{} ADD CONSTRAINT {} ").format(
                sql.Identifier(table), sql.Identifier(constraint)) + sql.SQL(definition))


def seed_separate_remaining_like(url, repository, owner):
    """Keep the cancellation target's composition independent of corruption."""
    with psycopg.connect(url) as connection:
        connection.execute('''INSERT INTO public.composition
            ("compositionID", "title", "composerID", "eraGroup")
            VALUES ('c-remaining', 'Remaining work', 'co1', 'romantic_impressionist')''')
        connection.execute('''INSERT INTO public.performance
            ("performanceID", "compositionID", "artistID", "eraGroup")
            VALUES ('r-remaining', 'c-remaining', 'a1', 'romantic_impressionist')''')
    repository.put(USER_A, "r2-1")
    repository.put(owner, "r-remaining")
    seed_embeddings(url)


@pytest.mark.parametrize("owner", [USER_A, USER_B], ids=["own", "other-user"])
@pytest.mark.parametrize("corruption", ["performance-null", "composition-null", "unsupported", "mismatch"])
def test_sql_remaining_like_integrity_rollback_and_user_scope(likes_sql, monkeypatch, owner, corruption):
    client, url, repository = likes_sql
    seed_separate_remaining_like(url, repository, owner)
    guard = (temporarily_drop_check(url, "performance", "performance_era_group_check")
             if corruption == "unsupported" else nullcontext())
    with guard:
        with psycopg.connect(url) as connection:
            if corruption == "composition-null":
                connection.execute('''UPDATE public.composition SET "eraGroup" = NULL
                    WHERE "compositionID" = 'c-remaining' ''')
            else:
                bad_era = {"performance-null": None, "unsupported": "unsupported", "mismatch": "baroque"}[corruption]
                connection.execute('''UPDATE public.performance SET "eraGroup" = %s
                    WHERE "performanceID" = 'r-remaining' ''', (bad_era,))
        before = snapshot(url)
        old_version = next(row["requestVersion"] for row in before["profiles"] if row["userID"] == USER_A)
        target_validated, version_incremented, integrity_errors = [], [], []
        original_get_era = likes_repository.get_performance_era
        original_increase_version = likes_repository.increase_version

        def observe_target(connection, performance_id):
            era = original_get_era(connection, performance_id)
            target_validated.append((performance_id, era))
            return era

        def observe_version(connection, user_id):
            original_increase_version(connection, user_id)
            assert connection.execute('''SELECT 1 FROM public.user_like
                WHERE "userID" = %s AND "performanceID" = 'r2-1' ''', (user_id,)).fetchone() is None
            assert connection.execute('''SELECT "requestVersion" FROM public.user_profile
                WHERE "userID" = %s''', (user_id,)).fetchone()["requestVersion"] == old_version + 1
            version_incremented.append(user_id)

        class ObservedIntegrityError(DatabaseQueryError):
            def __init__(self):
                super().__init__()
                integrity_errors.append(True)

        monkeypatch.setattr(likes_repository, "get_performance_era", observe_target)
        monkeypatch.setattr(likes_repository, "increase_version", observe_version)
        monkeypatch.setattr(likes_repository, "DatabaseQueryError", ObservedIntegrityError)
        response = client.delete(BASE + "/r2-1")
        # Both checks prove we reached the new post-DELETE integrity path, rather
        # than rejecting the target itself or failing the version UPDATE.
        assert target_validated == [("r2-1", "romantic_impressionist")]
        assert version_incremented == [USER_A]
        if owner == USER_A:
            assert response.status_code == 500
            assert response.json() == {"detail": "Internal server error"}
            assert integrity_errors == [True]
            assert snapshot(url) == before  # Fresh connection; all users and all columns.
        else:
            assert response.status_code == 200
            assert response.json()["changed"] is True
            assert integrity_errors == []
            expected = {
                "likes": [row for row in before["likes"] if not (
                    row["userID"] == USER_A and row["performanceID"] == "r2-1")],
                "profiles": [{**row, "requestVersion": row["requestVersion"] + 1}
                             if row["userID"] == USER_A else row for row in before["profiles"]],
                "embeddings": [row for row in before["embeddings"] if not (
                    row["userID"] == USER_A and row["eraGroup"] == "romantic_impressionist")],
            }
            assert snapshot(url) == expected


@pytest.mark.parametrize("mode", ["completed", "duplicate"])
def test_sql_remaining_integrity_check_only_on_actual_incomplete_delete(likes_sql, mode):
    client, url, repository = likes_sql
    seed_separate_remaining_like(url, repository, USER_A)
    if mode == "duplicate":
        assert repository.delete(USER_A, "r2-1").changed
    with psycopg.connect(url) as connection:
        if mode == "completed":
            connection.execute('''UPDATE public.user_profile SET "isEraColdStart" = ARRAY[0,0,1]::smallint[]
                WHERE "userID" = %s''', (USER_A,))
        connection.execute('''UPDATE public.performance SET "eraGroup" = NULL
            WHERE "performanceID" = 'r-remaining' ''')
    before = snapshot(url)
    response = client.delete(BASE + "/r2-1")
    assert response.status_code == 200
    assert response.json()["changed"] is (mode == "completed")
    if mode == "duplicate":
        assert snapshot(url) == before
    else:
        expected = {
            **before,
            "likes": [row for row in before["likes"] if row["performanceID"] != "r2-1"],
            "profiles": [{**row, "requestVersion": row["requestVersion"] + 1}
                         if row["userID"] == USER_A else row for row in before["profiles"]],
        }
        assert snapshot(url) == expected  # Completed era keeps its entire embedding row.


@pytest.mark.parametrize("bad_era", [None, "unsupported", "classical_transition"])
@pytest.mark.parametrize("method", ["PUT", "DELETE", "GET"])
def test_sql_invalid_eras_fail_without_mutation(likes_sql, bad_era, method):
    client, url, repository = likes_sql
    repository.put(USER_A, "r0-1")
    seed_embeddings(url)
    with temporarily_drop_check(url, "performance", "performance_era_group_check"):
        with psycopg.connect(url) as connection:
            connection.execute('UPDATE public.performance SET "eraGroup" = %s WHERE "performanceID" = %s', (bad_era, "r0-1"))
        before = snapshot(url)
        response = client.request(method, BASE + ("" if method == "GET" else "/r0-1"))
        assert response.status_code == 500
        assert response.json() == {"detail": "Internal server error"}
        assert snapshot(url) == before


@pytest.mark.parametrize("method", ["PUT", "DELETE", "GET"])
def test_sql_null_composition_era_fails_without_mutation(likes_sql, method):
    client, url, repository = likes_sql
    repository.put(USER_A, "r0-1")
    seed_embeddings(url)
    with psycopg.connect(url) as connection:
        connection.execute('UPDATE public.composition SET "eraGroup" = NULL WHERE "compositionID" = %s', ("c0",))
    before = snapshot(url)
    assert client.request(method, BASE + ("" if method == "GET" else "/r0-1")).status_code == 500
    assert snapshot(url) == before


@pytest.mark.parametrize("method", ["PUT", "DELETE"])
@pytest.mark.parametrize("flags", [[0, 1], [[0, 1, 0]], [0, None, 0], [0, 2, 0]])
def test_sql_invalid_cold_start_fails_safely(likes_sql, method, flags):
    client, url, repository = likes_sql
    repository.put(USER_A, "r0-1")
    seed_embeddings(url)
    with temporarily_drop_check(url, "user_profile", "user_profile_cold_start_check"):
        with psycopg.connect(url) as connection:
            connection.execute('UPDATE public.user_profile SET "isEraColdStart" = %s WHERE "userID" = %s', (flags, USER_A))
        before = snapshot(url)
        assert client.request(method, BASE + "/r0-1").status_code == 500
        assert snapshot(url) == before


def test_sql_null_created_at_policy(likes_sql):
    client, url, repository = likes_sql
    repository.put(USER_A, "r0-1")
    with psycopg.connect(url) as connection:
        connection.execute('UPDATE public.user_like SET "createdAt" = NULL')
    before = snapshot(url)
    assert client.put(BASE + "/r0-1").status_code == 500
    assert client.get(BASE).status_code == 500
    assert snapshot(url) == before
    assert client.delete(BASE + "/r0-1").json()["changed"]
    assert client.put(BASE + "/r0-1").status_code == 201
    assert repository.list(USER_A).items[0].createdAt is not None
    assert user_state(url) == ({"r0-1"}, 3)


def concurrent_requests(operations):
    barrier = Barrier(len(operations))
    def run(operation):
        method, user_id, pid, repository = operation
        barrier.wait(timeout=10)
        return getattr(repository, method)(user_id, pid)
    with ThreadPoolExecutor(max_workers=len(operations)) as executor:
        futures = [executor.submit(run, operation) for operation in operations]
        return [future.result(timeout=20) for future in futures]


@pytest.mark.parametrize("method", ["put", "delete"])
@pytest.mark.parametrize("same", [True, False])
def test_sql_eight_concurrent_mutations(likes_sql, method, same):
    _client, url, repository = likes_sql
    ids = ["r0-1"] * 8 if same else [f"r0-{index}" for index in range(1, 9)]
    if method == "delete":
        for pid in set(ids):
            repository.put(USER_A, pid)
    _old_ids, old_version = user_state(url)
    results = concurrent_requests([(method, USER_A, pid, repository) for pid in ids])
    actual_changes = 1 if same else 8
    assert sum(result.changed for result in results) == actual_changes
    expected = set(ids) if method == "put" else set()
    assert user_state(url) == (expected, old_version + actual_changes)
    if method == "put" and same:
        assert len({result.createdAt for result in results}) == 1


@pytest.mark.parametrize("initially_liked", [False, True])
def test_sql_concurrent_put_delete_serializable_outcomes(likes_sql, initially_liked):
    _client, url, repository = likes_sql
    if initially_liked:
        repository.put(USER_A, "r0-1")
    results = concurrent_requests([("put", USER_A, "r0-1", repository), ("delete", USER_A, "r0-1", repository)])
    added, removed = (result.changed for result in results)
    liked = bool(int(initially_liked) + int(added) - int(removed))
    assert (added, removed, liked) in (
        [(True, True, False), (True, False, True)] if not initially_liked
        else [(False, True, False), (True, True, True)])
    assert user_state(url) == ({"r0-1"} if liked else set(), int(initially_liked) + added + removed)


def test_sql_concurrent_users_are_independent(likes_sql):
    _client, url, repository = likes_sql
    operations = [("put", user_id, f"r0-{number}", repository)
                  for user_id in (USER_A, USER_B) for number in range(1, 5)]
    assert all(result.changed for result in concurrent_requests(operations))
    for user_id in (USER_A, USER_B):
        assert user_state(url, user_id) == ({f"r0-{number}" for number in range(1, 5)}, 4)


def test_sql_last_delete_and_new_like_same_era(likes_sql):
    _client, url, repository = likes_sql
    repository.put(USER_A, "r0-1")
    seed_embeddings(url)
    before = snapshot(url)["embeddings"]
    results = concurrent_requests([("delete", USER_A, "r0-1", repository), ("put", USER_A, "r0-2", repository)])
    assert all(result.changed for result in results)
    assert user_state(url) == ({"r0-2"}, 3)
    after = snapshot(url)["embeddings"]
    # Delete first removes the embedding; put first leaves it. PUT never recomputes it.
    without_target = [row for row in before if not (row["userID"] == USER_A and row["eraGroup"] == "baroque")]
    assert after in (before, without_target)


def wait_for_profile_lock(url):
    deadline = time.monotonic() + 3
    with psycopg.connect(url, autocommit=True) as observer:
        while time.monotonic() < deadline:
            blocked = observer.execute('''SELECT EXISTS (SELECT 1 FROM pg_stat_activity
                WHERE datname = current_database() AND wait_event_type = 'Lock'
                AND query LIKE 'SELECT "isEraColdStart" FROM public.user_profile%FOR UPDATE')''').fetchone()[0]
            if blocked:
                return True
            time.sleep(0.02)
    return False


def test_sql_profile_lock_blocks_before_any_mutation_and_not_other_user(likes_sql):
    _client, url, repository = likes_sql
    with ThreadPoolExecutor(max_workers=2) as executor:
        with psycopg.connect(url) as blocker:
            blocker.execute('SELECT 1 FROM public.user_profile WHERE "userID" = %s FOR UPDATE', (USER_A,))
            future = executor.submit(repository.put, USER_A, "r0-1")
            try:
                assert wait_for_profile_lock(url)
                assert not future.done()
                assert user_state(url) == (set(), 0)
                assert executor.submit(repository.put, USER_B, "r0-1").result(timeout=4).changed
            finally:
                blocker.rollback()  # Release before waiting for worker cleanup, even on failure.
        assert future.result(timeout=10).changed
    assert user_state(url) == ({"r0-1"}, 1)


def test_sql_profile_lock_timeout_rolls_back(likes_sql, monkeypatch):
    _client, url, repository = likes_sql
    seed_embeddings(url)
    before = snapshot(url)
    original = likes_repository.write_connection
    @contextmanager
    def shorter_timeout(settings):
        with original(settings) as connection:
            connection.execute("SET LOCAL lock_timeout = '100ms'")
            yield connection
    monkeypatch.setattr(likes_repository, "write_connection", shorter_timeout)
    with ThreadPoolExecutor(max_workers=1) as executor:
        with psycopg.connect(url) as blocker:
            blocker.execute('SELECT 1 FROM public.user_profile WHERE "userID" = %s FOR UPDATE', (USER_A,))
            future = executor.submit(repository.put, USER_A, "r0-1")
            try:
                # Keep db.py's existing OperationalError -> DatabaseUnavailable policy.
                with pytest.raises(DatabaseUnavailable):
                    future.result(timeout=5)
            finally:
                blocker.rollback()
    assert snapshot(url) == before


@pytest.mark.parametrize("stage", ["insert_version", "delete_version", "embedding", "put_response", "delete_response", "constraint", "overflow"])
def test_sql_failure_after_real_changes_rolls_back_all_tables(likes_sql, monkeypatch, stage):
    client, url, repository = likes_sql
    deleting = stage in ("delete_version", "embedding", "delete_response")
    if deleting:
        repository.put(USER_A, "r0-1")
    seed_embeddings(url)
    if stage == "overflow":
        with psycopg.connect(url) as connection:
            connection.execute('UPDATE public.user_profile SET "requestVersion" = 2147483647 WHERE "userID" = %s', (USER_A,))
    before = snapshot(url)
    reached = Event()
    original_write = likes_repository.write_connection
    if stage == "constraint":
        def violate_existing_check(connection, user_id):
            assert connection.execute('SELECT count(*) AS n FROM public.user_like WHERE "userID" = %s', (user_id,)).fetchone()["n"] == 1
            reached.set()
            connection.execute('UPDATE public.user_profile SET "requestVersion" = -1 WHERE "userID" = %s', (user_id,))
        monkeypatch.setattr(likes_repository, "increase_version", violate_existing_check)
    elif stage in ("insert_version", "delete_version", "embedding"):
        class FailingConnection:
            def __init__(self, real):
                self.real = real
            def execute(self, statement, params=None):
                if ((stage.endswith("version") and statement.startswith("UPDATE public.user_profile"))
                        or (stage == "embedding" and statement.startswith("DELETE FROM public.user_era_embedding"))):
                    # Assert the real mutation is visible inside the uncommitted transaction.
                    exists = self.real.execute('SELECT EXISTS (SELECT 1 FROM public.user_like WHERE "userID" = %s)', (USER_A,)).fetchone()["exists"]
                    assert exists is (not deleting)
                    if stage == "embedding":
                        assert self.real.execute('SELECT "requestVersion" FROM public.user_profile WHERE "userID" = %s', (USER_A,)).fetchone()["requestVersion"] == 2
                    reached.set()
                    self.real.execute("SELECT 1 / 0")  # Actual PostgreSQL failure after mutation.
                return self.real.execute(statement, params)
        @contextmanager
        def failing_write(settings):
            with original_write(settings) as connection:
                yield FailingConnection(connection)
        monkeypatch.setattr(likes_repository, "write_connection", failing_write)
    elif stage.endswith("response"):
        class RejectedResponse(LikeMutationResponse):
            @model_validator(mode="after")
            def reject(self):
                reached.set()
                raise ValueError("private response rejection")
        monkeypatch.setattr(likes_repository, "LikeMutationResponse", RejectedResponse)
    response = client.request("DELETE" if deleting else "PUT", BASE + "/r0-1")
    assert response.status_code == 500
    assert response.json() == {"detail": "Internal server error"}
    if stage != "overflow":
        assert reached.is_set()
    assert snapshot(url) == before
