"""Cold Start repository on the existing loopback-only disposable *_test database.

Reuses the profile fixture (full unchanged migration, Auth roles). No Router, scheduler or
AI server is involved; Supabase and the AI service are never contacted. Run sequentially.
Vectors that PostgreSQL itself rejects (wrong dimension, NaN, Infinity) cannot be stored,
so they are covered by the pure validator tests (test_ai_contract.py), not here.
"""

import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Barrier

import psycopg
import pytest
from psycopg.rows import dict_row
from pydantic import ValidationError, model_validator

from ai_helpers import like as ai_like, snapshot as ai_snapshot, unit
from classicfy_backend.cold_start_questions import COLD_START_QUESTIONS, PREVIOUS_QUESTIONS, question_for
from classicfy_backend.config import Settings
from classicfy_backend.db import DatabaseQueryError
from classicfy_backend.repositories import cold_start as cold_repository
from classicfy_backend.repositories.cold_start import (
    ColdStartRepository, ColdStartResult, PersonalizationExists, PerformanceNotApproved,
)
from classicfy_backend.repositories.embeddings import EmbeddingRepository
from classicfy_backend.repositories.likes import LikeRepository, ProfileNotFound
from classicfy_backend.schemas.ai import EraResult
from classicfy_backend.schemas.cold_start import ColdStartSelectionResponse
from conftest import USER_A, USER_B
from test_likes_sql import snapshot  # noqa: F401  (all-table dump through a fresh connection)
from test_users_sql import profile_database  # noqa: F401  (fixture: schema, roles, cleanup)

ERAS = ("baroque", "classical_transition", "romantic_impressionist")
INITIAL = (False, True, False, None)
COMPLETED = (True, False, True, "already_completed")
BLOCKED_NO_EMBEDDING = (False, False, False, "personalization_exists")
BLOCKED_WITH_EMBEDDING = (False, False, True, "personalization_exists")
PERFORMANCE_VECTORS = {}
for position, era in enumerate(ERAS):
    PERFORMANCE_VECTORS[question_for(era).option_a] = unit(10 + 2 * position)
    PERFORMANCE_VECTORS[question_for(era).option_b] = unit(11 + 2 * position)
OPTIONS = [(era, label) for era in ERAS for label in ("A", "B")]
# Previous (restore-only) options: loaded in the catalog with their own vectors.
PREVIOUS_VECTORS = {}
for position, era in enumerate(ERAS):
    for question in PREVIOUS_QUESTIONS[era]:
        PREVIOUS_VECTORS[question.option_a] = unit(20 + 2 * position)
        PREVIOUS_VECTORS[question.option_b] = unit(21 + 2 * position)


def option_id(era, label):
    question = question_for(era)
    return question.option_a if label == "A" else question.option_b


def previous_option_id(era, label):
    question = PREVIOUS_QUESTIONS[era][0]
    return question.option_a if label == "A" else question.option_b


@pytest.fixture
def cold_sql(profile_database):
    url = profile_database
    with psycopg.connect(url) as connection:
        connection.execute("TRUNCATE public.user_profile CASCADE")
        connection.execute("DELETE FROM public.performance")
        connection.execute("DELETE FROM public.composition")
        connection.execute('INSERT INTO public.user_profile ("userID") VALUES (%s), (%s)', (USER_A, USER_B))
        for index, era in enumerate(ERAS):
            for composition in (question_for(era).composition_id, f"other-c{index}"):
                connection.execute('''INSERT INTO public.composition ("compositionID", "title", "composerID", "eraGroup")
                    VALUES (%s, %s, 'co1', %s)''', (composition, composition, era))
            for performance, composition, vector in (
                    (question_for(era).option_a, question_for(era).composition_id, PERFORMANCE_VECTORS[question_for(era).option_a]),
                    (question_for(era).option_b, question_for(era).composition_id, PERFORMANCE_VECTORS[question_for(era).option_b]),
                    (f"other-{index}-1", f"other-c{index}", unit(30 + index)),
                    (f"other-{index}-2", f"other-c{index}", unit(33 + index))):
                connection.execute('''INSERT INTO public.performance
                    ("performanceID", "compositionID", "artistID", "eraGroup", "performanceEmbedding")
                    VALUES (%s, %s, 'a1', %s, %s::extensions.vector)''',
                    (performance, composition, era, json.dumps(vector)))
            for question in PREVIOUS_QUESTIONS[era]:
                connection.execute('''INSERT INTO public.composition ("compositionID", "title", "composerID", "eraGroup")
                    VALUES (%s, %s, 'co1', %s)''', (question.composition_id, question.composition_id, era))
                for performance in question.performance_ids:
                    connection.execute('''INSERT INTO public.performance
                        ("performanceID", "compositionID", "artistID", "eraGroup", "performanceEmbedding")
                        VALUES (%s, %s, 'a1', %s, %s::extensions.vector)''',
                        (performance, question.composition_id, era, json.dumps(PREVIOUS_VECTORS[performance])))
    return url, ColdStartRepository(Settings(database_url=url))


# ---- helpers ------------------------------------------------------------------------
def states(repository, user=USER_A):
    return {item.eraGroup: (item.isCompleted, item.canStart, item.hasEmbedding, item.reason)
            for item in repository.get_status(user).eras}


def put_row(url, era, embedding, ab, user=USER_A):
    with psycopg.connect(url) as connection:
        connection.execute('''INSERT INTO public.user_era_embedding
            ("userID", "eraGroup", "embedding", "abInitialEmbedding", "updatedAt")
            VALUES (%s, %s, %s::extensions.vector, %s::extensions.vector, '2026-01-01T00:00:00Z')''',
            (user, era, None if embedding is None else json.dumps(embedding),
             None if ab is None else json.dumps(ab)))


def set_flag(url, era, value=1, user=USER_A):
    with psycopg.connect(url) as connection:
        connection.execute(f'UPDATE public.user_profile SET "isEraColdStart"[{ERAS.index(era) + 1}] = %s WHERE "userID" = %s',
                           (value, user))


def add_like(url, performance_id, user=USER_A):
    with psycopg.connect(url) as connection:
        connection.execute('INSERT INTO public.user_like ("performanceID", "userID", "createdAt") VALUES (%s, %s, now())',
                           (performance_id, user))


def stored_rows(url, user=USER_A):
    with psycopg.connect(url, row_factory=dict_row) as connection:
        rows = connection.execute('''SELECT "eraGroup", "embedding"::text AS e, "abInitialEmbedding"::text AS ab, "updatedAt"
            FROM public.user_era_embedding WHERE "userID" = %s ORDER BY "eraGroup"''', (user,)).fetchall()
    return {row["eraGroup"]: {"embedding": json.loads(row["e"]) if row["e"] else None,
                              "ab": json.loads(row["ab"]) if row["ab"] else None,
                              "updatedAt": row["updatedAt"]} for row in rows}


def profile_row(url, user=USER_A):
    with psycopg.connect(url, row_factory=dict_row) as connection:
        return connection.execute('SELECT * FROM public.user_profile WHERE "userID" = %s', (user,)).fetchone()


def run_all(calls, timeout=20):
    """Start every call at the same moment; return results or the raised exceptions."""
    barrier = Barrier(len(calls))
    def run(call):
        barrier.wait(timeout=10)
        try:
            return call()
        except Exception as exc:  # noqa: BLE001 - outcome is asserted by the caller
            return exc
    with ThreadPoolExecutor(max_workers=len(calls)) as executor:
        futures = [executor.submit(run, call) for call in calls]
        return [future.result(timeout=timeout) for future in futures]


# ---- status -------------------------------------------------------------------------
def test_status_initial_has_three_eras_questions_and_is_read_only(cold_sql):
    url, repository = cold_sql
    before = snapshot(url)
    status = repository.get_status(USER_A)
    assert [item.eraGroup for item in status.eras] == list(ERAS)
    for item in status.eras:
        question = COLD_START_QUESTIONS[item.eraGroup]
        assert (item.isCompleted, item.canStart, item.hasEmbedding, item.reason) == INITIAL
        assert item.question.compositionID == question.composition_id
        assert [(option.label, option.performanceID) for option in item.question.options] == [
            ("A", question.option_a), ("B", question.option_b)]
    assert snapshot(url) == before


@pytest.mark.parametrize("name, setup, expected", [
    ("likes_only", lambda url: add_like(url, "other-0-1"), BLOCKED_NO_EMBEDDING),
    ("likes_and_row", lambda url: (add_like(url, "other-0-1"), put_row(url, "baroque", unit(1), None)), BLOCKED_WITH_EMBEDDING),
    ("row_without_likes", lambda url: put_row(url, "baroque", unit(1), None), BLOCKED_WITH_EMBEDDING),
    ("row_without_likes_or_embedding", lambda url: put_row(url, "baroque", None, None), BLOCKED_NO_EMBEDDING),
    ("completed", lambda url: (set_flag(url, "baroque"), put_row(url, "baroque", unit(1), unit(2))), COMPLETED),
])
def test_status_state_combinations_are_per_era_and_do_not_modify(cold_sql, caplog, name, setup, expected):
    url, repository = cold_sql
    setup(url)
    before = snapshot(url)
    with caplog.at_level(logging.WARNING, logger="classicfy.cold_start"):
        result = states(repository)
    assert result["baroque"] == expected
    assert result["classical_transition"] == result["romantic_impressionist"] == INITIAL
    assert states(repository, USER_B) == {era: INITIAL for era in ERAS}
    warned = [record for record in caplog.records if "without likes" in record.message]
    assert bool(warned) is (name.startswith("row_without_likes"))
    assert snapshot(url) == before


COMPLETED_ANOMALIES = {
    "no_row": None,
    "initial_null": (unit(1), None),
    "current_null": (None, unit(2)),
    "initial_zero_vector": (unit(1), [0.0] * 64),
    "current_not_normalized": ([2.0] + [0.0] * 63, unit(2)),
}


@pytest.mark.parametrize("anomaly", COMPLETED_ANOMALIES)
def test_completed_era_with_abnormal_storage_is_an_error_for_status_and_submit(cold_sql, anomaly):
    url, repository = cold_sql
    set_flag(url, "baroque")
    if COMPLETED_ANOMALIES[anomaly] is not None:
        put_row(url, "baroque", *COMPLETED_ANOMALIES[anomaly])
    before = snapshot(url)
    with pytest.raises(DatabaseQueryError):
        repository.get_status(USER_A)
    for label in ("A", "B"):
        with pytest.raises(DatabaseQueryError):
            repository.submit_selection(USER_A, "baroque", option_id("baroque", label))
    assert snapshot(url) == before


def test_missing_profile_and_inconsistent_likes(cold_sql):
    url, repository = cold_sql
    missing = "00000000-0000-0000-0000-00000000dead"
    with pytest.raises(ProfileNotFound):
        repository.get_status(missing)
    with pytest.raises(ProfileNotFound):
        repository.submit_selection(missing, "baroque", option_id("baroque", "A"))
    add_like(url, "other-1-1")
    with psycopg.connect(url) as connection:
        connection.execute('UPDATE public.performance SET "eraGroup" = NULL WHERE "performanceID" = %s', ("other-1-1",))
    before = snapshot(url)
    with pytest.raises(DatabaseQueryError):
        repository.get_status(USER_A)
    # An inconsistent like in any era fails the whole operation instead of being ignored.
    with pytest.raises(DatabaseQueryError):
        repository.submit_selection(USER_A, "baroque", option_id("baroque", "A"))
    assert snapshot(url) == before


# ---- first completion ---------------------------------------------------------------
@pytest.mark.parametrize("era, label", OPTIONS)
def test_first_completion_stores_both_vectors_and_changes_only_this_era(cold_sql, era, label):
    url, repository = cold_sql
    other_era = ERAS[(ERAS.index(era) + 1) % 3]
    add_like(url, f"other-{ERAS.index(other_era)}-1")
    put_row(url, other_era, unit(5), None)
    with psycopg.connect(url) as connection:
        connection.execute('UPDATE public.user_profile SET "eraKeyword" = %s WHERE "userID" = %s',
                           ([["x"], [None]], USER_A))
    before, other_user_before = snapshot(url), profile_row(url, USER_B)
    rows_before, version_before = stored_rows(url), profile_row(url)["requestVersion"]

    result = repository.submit_selection(USER_A, era, option_id(era, label))

    assert isinstance(result, ColdStartResult)
    assert result.response.model_dump() == {"eraGroup": era, "isCompleted": True, "changed": True}
    assert result.request_version == version_before + 1 == profile_row(url)["requestVersion"]
    rows = stored_rows(url)
    vector = PERFORMANCE_VECTORS[option_id(era, label)]
    assert rows[era]["embedding"] == rows[era]["ab"] == vector
    assert rows[era]["updatedAt"] is not None
    assert rows[other_era] == rows_before[other_era]
    assert set(rows) == {era, other_era}
    after = snapshot(url)
    expected_flags = [1 if name == era else 0 for name in ERAS]
    assert after["profiles"][0]["isEraColdStart"] == expected_flags
    assert after["profiles"][0]["eraKeyword"] == before["profiles"][0]["eraKeyword"]
    assert after["likes"] == before["likes"]
    assert after["profiles"][1] == other_user_before == before["profiles"][1]
    assert states(repository)[era] == COMPLETED
    ab_profiles = EmbeddingRepository(Settings(database_url=url)).load_snapshot(USER_A).ab_profiles
    assert ab_profiles == {era: vector}


def test_each_era_can_be_completed_independently(cold_sql):
    url, repository = cold_sql
    versions = [repository.submit_selection(USER_A, era, option_id(era, "A")).request_version for era in ERAS]
    assert versions == [1, 2, 3]
    assert profile_row(url)["isEraColdStart"] == [1, 1, 1]
    assert states(repository) == {era: COMPLETED for era in ERAS}
    assert snapshot(url)["likes"] == []  # an A/B choice never becomes a like


@pytest.mark.parametrize("first, second", [("A", "A"), ("A", "B"), ("B", "A")])
def test_resubmission_after_completion_changes_nothing(cold_sql, first, second):
    url, repository = cold_sql
    repository.submit_selection(USER_A, "classical_transition", option_id("classical_transition", first))
    before = snapshot(url)
    for _ in range(2):
        result = repository.submit_selection(USER_A, "classical_transition", option_id("classical_transition", second))
        assert result.response.model_dump() == {"eraGroup": "classical_transition", "isCompleted": True, "changed": False}
        assert result.request_version is None
    assert snapshot(url) == before
    assert stored_rows(url)["classical_transition"]["ab"] == PERFORMANCE_VECTORS[option_id("classical_transition", first)]


# ---- rejections ---------------------------------------------------------------------
@pytest.mark.parametrize("era, performance_id", [
    ("baroque", option_id("classical_transition", "A")),
    ("baroque", "other-0-1"),
    ("baroque", "performance_2076"),
    ("baroque", " performance_2075"),
    ("baroque", "performance_2075 "),
    ("baroque", "PERFORMANCE_2075"),
    ("baroque", ""),
    ("unknown", "performance_2075"),
])
def test_unapproved_performance_is_rejected_without_touching_the_database(cold_sql, era, performance_id):
    url, repository = cold_sql
    before = snapshot(url)
    with pytest.raises(PerformanceNotApproved):
        repository.submit_selection(USER_A, era, performance_id)
    # The approval check needs no database at all.
    with pytest.raises(PerformanceNotApproved):
        ColdStartRepository(Settings(database_url=None)).submit_selection(USER_A, era, performance_id)
    assert snapshot(url) == before


@pytest.mark.parametrize("name, setup", [
    ("likes_only", lambda url: add_like(url, "other-0-1")),
    ("row_only", lambda url: put_row(url, "baroque", unit(1), None)),
    ("row_without_embedding", lambda url: put_row(url, "baroque", None, None)),
    ("likes_and_row", lambda url: (add_like(url, "other-0-2"), put_row(url, "baroque", unit(1), None))),
])
def test_existing_personalization_blocks_only_that_era(cold_sql, name, setup):
    url, repository = cold_sql
    setup(url)
    before = snapshot(url)
    with pytest.raises(PersonalizationExists) as raised:
        repository.submit_selection(USER_A, "baroque", option_id("baroque", "A"))
    assert raised.value.detail == "personalization exists"
    assert snapshot(url) == before
    assert repository.submit_selection(USER_A, "classical_transition", option_id("classical_transition", "B")).response.changed
    assert repository.submit_selection(USER_B, "baroque", option_id("baroque", "A")).response.changed


def test_ab_is_allowed_again_after_all_likes_and_the_embedding_row_are_removed(cold_sql):
    url, repository = cold_sql
    likes = LikeRepository(Settings(database_url=url))
    likes.put(USER_A, "other-0-1")
    likes.put(USER_A, "other-0-2")
    put_row(url, "baroque", unit(1), None)  # what a like-based AI result looks like
    with pytest.raises(PersonalizationExists):
        repository.submit_selection(USER_A, "baroque", option_id("baroque", "A"))
    likes.delete(USER_A, "other-0-1")
    with pytest.raises(PersonalizationExists):
        repository.submit_selection(USER_A, "baroque", option_id("baroque", "A"))
    likes.delete(USER_A, "other-0-2")  # last like: the incomplete era's row is removed too
    assert stored_rows(url) == {}
    assert states(repository)["baroque"] == INITIAL
    version = profile_row(url)["requestVersion"]
    assert repository.submit_selection(USER_A, "baroque", option_id("baroque", "B")).request_version == version + 1
    assert stored_rows(url)["baroque"]["ab"] == PERFORMANCE_VECTORS[option_id("baroque", "B")]


def test_likes_after_completion_are_allowed_and_keep_the_initial_vector(cold_sql):
    url, repository = cold_sql
    likes = LikeRepository(Settings(database_url=url))
    repository.submit_selection(USER_A, "baroque", option_id("baroque", "A"))
    rows = stored_rows(url)
    assert likes.put(USER_A, "other-0-1").changed
    assert repository.submit_selection(USER_A, "baroque", option_id("baroque", "B")).response.changed is False
    assert likes.delete(USER_A, "other-0-1").changed
    assert stored_rows(url) == rows  # a completed era keeps both vectors
    assert profile_row(url)["isEraColdStart"] == [1, 0, 0]


APPROVED_DATA_PROBLEMS = {
    "performance_missing": 'DELETE FROM public.performance WHERE "performanceID" = %(p)s',
    "other_composition": 'UPDATE public.performance SET "compositionID" = \'other-c0\' WHERE "performanceID" = %(p)s',
    "performance_era_mismatch": 'UPDATE public.performance SET "eraGroup" = \'classical_transition\' WHERE "performanceID" = %(p)s',
    "performance_era_null": 'UPDATE public.performance SET "eraGroup" = NULL WHERE "performanceID" = %(p)s',
    "composition_era_null": 'UPDATE public.composition SET "eraGroup" = NULL WHERE "compositionID" = %(c)s',
    "embedding_null": 'UPDATE public.performance SET "performanceEmbedding" = NULL WHERE "performanceID" = %(p)s',
    "embedding_zero": 'UPDATE public.performance SET "performanceEmbedding" = (SELECT array_fill(0, ARRAY[64])::extensions.vector) WHERE "performanceID" = %(p)s',
    "embedding_not_normalized": 'UPDATE public.performance SET "performanceEmbedding" = (SELECT (\'[2\' || repeat(\',0\', 63) || \']\')::extensions.vector) WHERE "performanceID" = %(p)s',
}


@pytest.mark.parametrize("completed", [False, True])
@pytest.mark.parametrize("problem", APPROVED_DATA_PROBLEMS)
def test_invalid_approved_performance_data_is_a_server_error_without_changes(cold_sql, problem, completed):
    url, repository = cold_sql
    if completed:
        repository.submit_selection(USER_A, "baroque", option_id("baroque", "B"))
    with psycopg.connect(url) as connection:
        connection.execute(APPROVED_DATA_PROBLEMS[problem],
                           {"p": option_id("baroque", "A"), "c": question_for("baroque").composition_id})
    before = snapshot(url)
    with pytest.raises(DatabaseQueryError):
        repository.submit_selection(USER_A, "baroque", option_id("baroque", "A"))
    assert snapshot(url) == before
    if completed and problem != "composition_era_null":
        # The other approved performance is still valid, so the no-change success remains.
        assert repository.submit_selection(USER_A, "baroque", option_id("baroque", "B")).request_version is None


# ---- rollback -----------------------------------------------------------------------
@pytest.mark.parametrize("stage", ["insert_conflict", "flag_update", "version", "overflow", "response"])
def test_failure_after_real_changes_rolls_back_everything(cold_sql, monkeypatch, stage):
    url, repository = cold_sql
    add_like(url, "other-1-1")
    put_row(url, "classical_transition", unit(5), None)
    if stage == "overflow":
        with psycopg.connect(url) as connection:
            connection.execute('UPDATE public.user_profile SET "requestVersion" = 2147483647 WHERE "userID" = %s', (USER_A,))
    before = snapshot(url)
    reached = []
    original_write = cold_repository.write_connection

    class Injecting:
        def __init__(self, real):
            self.real = real

        def execute(self, statement, params=None):
            if stage == "insert_conflict" and statement.startswith("INSERT INTO public.user_era_embedding"):
                self.real.execute(statement, params)  # row now exists inside this transaction
                reached.append(stage)                 # the identical INSERT below violates the primary key
            elif stage == "flag_update" and statement.startswith('UPDATE public.user_profile SET "isEraColdStart"'):
                assert self.real.execute('SELECT count(*) AS n FROM public.user_era_embedding WHERE "userID" = %s',
                                         (USER_A,)).fetchone()["n"] == 2
                self.real.execute('UPDATE public.user_profile SET "isEraColdStart"[1] = 1 WHERE "userID" = %s', (USER_A,))
                reached.append(stage)  # the guarded UPDATE now matches no row
            elif stage == "version" and statement.startswith('UPDATE public.user_profile SET "requestVersion"'):
                state = self.real.execute('SELECT "isEraColdStart" AS flags FROM public.user_profile WHERE "userID" = %s',
                                          (USER_A,)).fetchone()
                assert state["flags"] == [1, 0, 0]
                assert self.real.execute('SELECT count(*) AS n FROM public.user_era_embedding WHERE "userID" = %s',
                                         (USER_A,)).fetchone()["n"] == 2
                reached.append(stage)
                self.real.execute("SELECT 1 / 0")  # a real PostgreSQL failure after real changes
            return self.real.execute(statement, params)

    @contextmanager
    def failing_write(settings):
        with original_write(settings) as connection:
            yield Injecting(connection)

    monkeypatch.setattr(cold_repository, "write_connection", failing_write)
    if stage == "response":
        class Rejected(ColdStartSelectionResponse):
            @model_validator(mode="after")
            def reject(self):
                reached.append(stage)
                raise ValueError("private rejection")
        monkeypatch.setattr(cold_repository, "ColdStartSelectionResponse", Rejected)
    expected = ValidationError if stage == "response" else DatabaseQueryError
    with pytest.raises(expected):
        repository.submit_selection(USER_A, "baroque", option_id("baroque", "A"))
    assert reached == ([] if stage == "overflow" else [stage])
    assert snapshot(url) == before
    if stage != "overflow":  # the overflowed version counter cannot be incremented by design
        monkeypatch.undo()
        assert repository.submit_selection(USER_A, "baroque", option_id("baroque", "A")).response.changed is True


# ---- concurrency --------------------------------------------------------------------
def test_same_era_concurrent_submissions_complete_exactly_once(cold_sql):
    url, repository = cold_sql
    labels = ["A", "B"] * 4
    results = run_all([lambda label=label: repository.submit_selection(USER_A, "baroque", option_id("baroque", label))
                       for label in labels])
    assert all(isinstance(result, ColdStartResult) for result in results), results
    changed = [result for result in results if result.response.changed]
    assert len(changed) == 1 and changed[0].request_version == 1
    assert all(result.request_version is None for result in results if not result.response.changed)
    rows = stored_rows(url)
    assert list(rows) == ["baroque"] and rows["baroque"]["ab"] == rows["baroque"]["embedding"]
    assert rows["baroque"]["ab"] in (PERFORMANCE_VECTORS[option_id("baroque", "A")], PERFORMANCE_VECTORS[option_id("baroque", "B")])
    assert profile_row(url)["requestVersion"] == 1 and profile_row(url)["isEraColdStart"] == [1, 0, 0]


@pytest.mark.parametrize("eras", [("baroque", "romantic_impressionist"), ERAS])
def test_different_era_concurrent_submissions_all_complete(cold_sql, eras):
    url, repository = cold_sql
    results = run_all([lambda era=era: repository.submit_selection(USER_A, era, option_id(era, "A")) for era in eras])
    assert all(isinstance(result, ColdStartResult) and result.response.changed for result in results), results
    assert sorted(result.request_version for result in results) == list(range(1, len(eras) + 1))
    assert profile_row(url)["requestVersion"] == len(eras)
    assert profile_row(url)["isEraColdStart"] == [1 if era in eras else 0 for era in ERAS]
    assert set(stored_rows(url)) == set(eras)


def test_concurrent_like_and_submission_leave_a_consistent_state(cold_sql):
    url, repository = cold_sql
    likes = LikeRepository(Settings(database_url=url))
    submitted, liked = run_all([
        lambda: repository.submit_selection(USER_A, "baroque", option_id("baroque", "A")),
        lambda: likes.put(USER_A, "other-0-1"),
    ])
    assert liked.changed is True
    rows, version = stored_rows(url), profile_row(url)["requestVersion"]
    if isinstance(submitted, PersonalizationExists):
        # The like committed first: no completion, no embedding row, only the like's version.
        assert (version, rows, profile_row(url)["isEraColdStart"]) == (1, {}, [0, 0, 0])
    else:
        # Completion first: the like is then a normal like of a completed era.
        assert isinstance(submitted, ColdStartResult) and submitted.response.changed
        assert version == 2 and profile_row(url)["isEraColdStart"] == [1, 0, 0]
        assert rows["baroque"]["ab"] == PERFORMANCE_VECTORS[option_id("baroque", "A")]
    assert [row["performanceID"] for row in snapshot(url)["likes"]] == ["other-0-1"]


def wait_for_profile_lock(url):
    deadline = time.monotonic() + 3
    with psycopg.connect(url, autocommit=True) as observer:
        while time.monotonic() < deadline:
            if observer.execute('''SELECT EXISTS (SELECT 1 FROM pg_stat_activity
                    WHERE datname = current_database() AND wait_event_type = 'Lock'
                    AND query LIKE 'SELECT "isEraColdStart" FROM public.user_profile%FOR UPDATE')''').fetchone()[0]:
                return True
            time.sleep(0.02)
    return False


def test_profile_lock_is_taken_first_and_blocks_before_any_change(cold_sql):
    url, repository = cold_sql
    before = snapshot(url)
    with ThreadPoolExecutor(max_workers=2) as executor:
        with psycopg.connect(url) as blocker:
            blocker.execute('SELECT 1 FROM public.user_profile WHERE "userID" = %s FOR UPDATE', (USER_A,))
            future = executor.submit(repository.submit_selection, USER_A, "baroque", option_id("baroque", "A"))
            try:
                assert wait_for_profile_lock(url)
                assert not future.done()
                assert snapshot(url) == before
                other = executor.submit(repository.submit_selection, USER_B, "baroque", option_id("baroque", "A"))
                assert other.result(timeout=4).response.changed
            finally:
                blocker.rollback()
        assert future.result(timeout=10).request_version == 1
    assert profile_row(url, USER_B)["requestVersion"] == 1


# ---- interaction with AI result storage ---------------------------------------------
def classical_results():
    return [EraResult("classical_transition", unit(9), 1, 1, 0.0)]


def classical_snapshot(version):
    return ai_snapshot(likes=[ai_like("other-1-1", "other-c1", "classical_transition")], version=version)


def test_stale_ai_result_cannot_overwrite_a_new_completion(cold_sql):
    url, repository = cold_sql
    ai_repository = EmbeddingRepository(Settings(database_url=url))
    old_snapshot = classical_snapshot(profile_row(url)["requestVersion"])
    completion = repository.submit_selection(USER_A, "baroque", option_id("baroque", "A"))
    rows = stored_rows(url)
    outcome = ai_repository.save_results(old_snapshot, classical_results())
    assert (outcome.stored, outcome.current_version) == (False, completion.request_version)
    assert stored_rows(url) == rows and profile_row(url)["requestVersion"] == completion.request_version


def test_completion_after_an_ai_save_keeps_that_result_and_ai_never_changes_the_initial_vector(cold_sql):
    url, repository = cold_sql
    ai_repository = EmbeddingRepository(Settings(database_url=url))
    assert ai_repository.save_results(classical_snapshot(0), classical_results()).stored
    classical = stored_rows(url)["classical_transition"]
    completion = repository.submit_selection(USER_A, "baroque", option_id("baroque", "A"))
    rows = stored_rows(url)
    assert rows["classical_transition"] == classical and set(rows) == {"classical_transition", "baroque"}
    # The AI result for the completed era (a snapshot taken after completion) replaces only `embedding`.
    fresh = ai_repository.load_snapshot(USER_A)
    assert fresh.version == completion.request_version and set(fresh.ab_profiles) == {"baroque"}
    assert ai_repository.save_results(fresh, [EraResult("baroque", unit(40), 0, 0, 1.0)]).stored
    after = stored_rows(url)
    assert after["baroque"]["embedding"] == unit(40)
    assert after["baroque"]["ab"] == PERFORMANCE_VECTORS[option_id("baroque", "A")]
    assert after["classical_transition"] == classical
