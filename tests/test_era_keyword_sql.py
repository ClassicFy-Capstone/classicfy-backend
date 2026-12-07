"""eraKeyword on the isolated loopback *_test database: real Cold Start, likes, snapshot and save.

Reuses the Cold Start fixture (full migration incl. feature columns, approved A/B performances).
The AI server is an httpx.MockTransport answering from the request itself. Run sequentially.
"""

import asyncio
import json

import httpx
import psycopg
import pytest
from psycopg.rows import dict_row

from ai_helpers import unit
from classicfy_backend.cold_start_questions import question_for
from classicfy_backend.config import Settings
from classicfy_backend.era_taste import AbSelectionError, snapshot_keywords
from classicfy_backend.repositories.embeddings import EmbeddingRepository
from classicfy_backend.repositories.era_keywords import recover_ab_performance_id
from classicfy_backend.repositories.likes import LikeRepository
from classicfy_backend.services.ai_client import AIClient
from classicfy_backend.services.embedding_service import EmbeddingService
from conftest import USER_A, USER_B
from classicfy_backend.repositories.cold_start import PerformanceNotApproved
from test_cold_start_sql import (  # noqa: F401
    ERAS, PREVIOUS_VECTORS, cold_sql, option_id, previous_option_id, profile_row, put_row, set_flag, stored_rows,
)
from test_users_sql import profile_database  # noqa: F401

POS, NEG = (0.4, 0.3, 0.2, 0.1, 0.5), (-0.4, -0.3, -0.2, -0.1, -0.5)
COLUMNS = ("featureTempo", "featureDynamics", "featureRubato", "featureArticulation", "featurePedaling")
ALL_POSITIVE, ALL_NEGATIVE = ["역동적인", "밀당하는", "부드러운"], ["차분한", "정석적인", "또렷한"]
NONE3 = [None, None, None]


def set_features(url, performance_id, values):
    with psycopg.connect(url) as connection:
        connection.execute('UPDATE public.performance SET ' + ", ".join(f'"{c}" = %s' for c in COLUMNS)
                           + ' WHERE "performanceID" = %s', (*values, performance_id))


@pytest.fixture
def taste(cold_sql):  # noqa: F811
    url, cold = cold_sql
    for era in ERAS:  # option A all negative, option B all positive; others positive
        set_features(url, option_id(era, "A"), NEG)
        set_features(url, option_id(era, "B"), POS)
        index = ERAS.index(era)
        set_features(url, f"other-{index}-1", POS)
        set_features(url, f"other-{index}-2", POS)
    settings = Settings(database_url=url)
    return url, cold, LikeRepository(settings), EmbeddingRepository(settings)


def ai_handler(request):
    """Contract-correct AI answer derived from the request (embedding content is irrelevant here)."""
    body = json.loads(request.content)
    ab = {item["eraGroup"] for item in body["abProfiles"]}
    eras = ab | {item["eraGroup"] for item in body["likes"]}
    entries = []
    for era in sorted(eras):
        likes = [item for item in body["likes"] if item["eraGroup"] == era]
        works = len({item["compositionID"] for item in likes})
        weight = 0.0 if era not in ab else {0: 1.0, 1: 0.3}.get(works, 0.0)
        entries.append({"eraGroup": era, "embedding": unit(50), "likeCount": len(likes),
                        "workCount": works, "abWeight": weight})
    return httpx.Response(200, json={"userID": body["userID"], "requestVersion": body["requestVersion"],
                                     "computedAt": "2026-12-05T00:00:00Z", "eraEmbeddings": entries})


def process(repository, user=USER_A):
    async def main():
        http = httpx.AsyncClient(base_url="http://ai.test", transport=httpx.MockTransport(ai_handler))
        try:
            return await EmbeddingService(repository, AIClient(http)).process(user)
        finally:
            await http.aclose()
    return asyncio.run(main())


def keywords(url, user=USER_A):
    return profile_row(url, user)["eraKeyword"]


def test_ab_selection_is_recovered_exactly_from_the_stored_initial_vector(taste):
    url, cold, _likes, repo = taste
    cold.submit_selection(USER_A, "baroque", option_id("baroque", "B"))
    snap = repo.load_snapshot(USER_A)
    with psycopg.connect(url, row_factory=dict_row) as connection:
        assert recover_ab_performance_id(connection, "baroque", snap.ab_profiles["baroque"]) == option_id("baroque", "B")
        with pytest.raises(AbSelectionError):  # matches neither option
            recover_ab_performance_id(connection, "baroque", unit(63))
    with psycopg.connect(url) as connection:  # both options now share the stored vector
        connection.execute('''UPDATE public.performance SET "performanceEmbedding" =
            (SELECT "performanceEmbedding" FROM public.performance WHERE "performanceID" = %s)
            WHERE "performanceID" = %s''', (option_id("baroque", "B"), option_id("baroque", "A")))
    with psycopg.connect(url, row_factory=dict_row) as connection:
        with pytest.raises(AbSelectionError):
            recover_ab_performance_id(connection, "baroque", snap.ab_profiles["baroque"])


def test_cold_start_then_likes_then_delete_restores_ab_taste(taste):
    url, cold, likes, repo = taste
    assert keywords(url) is None
    cold.submit_selection(USER_A, "baroque", option_id("baroque", "A"))  # A is all negative
    assert process(repo).status == "stored"
    assert keywords(url) == [ALL_NEGATIVE, NONE3, NONE3]
    version = profile_row(url)["requestVersion"]

    likes.put(USER_A, "other-0-1")  # one liked work (all positive): 0.3 * -1 + 0.7 * +1 > 0
    assert process(repo).status == "stored"
    assert keywords(url) == [ALL_POSITIVE, NONE3, NONE3]
    assert profile_row(url)["requestVersion"] == version + 1  # saving never bumps the version

    likes.delete(USER_A, "other-0-1")  # A/B era keeps its row; recompute from A/B only
    assert set(stored_rows(url)) == {"baroque"}
    assert process(repo).status == "stored"
    assert keywords(url) == [ALL_NEGATIVE, NONE3, NONE3]
    assert stored_rows(url)["baroque"]["ab"] == unit(10)  # abInitialEmbedding untouched


def test_eras_are_independent_and_an_era_without_input_is_cleared(taste):
    url, cold, likes, repo = taste
    cold.submit_selection(USER_A, "baroque", option_id("baroque", "B"))
    likes.put(USER_A, "other-2-1")  # romantic, no A/B
    assert process(repo).status == "stored"
    assert keywords(url) == [ALL_POSITIVE, NONE3, ALL_POSITIVE]

    likes.delete(USER_A, "other-2-1")  # last like of a non-A/B era: row and keywords go together
    assert set(stored_rows(url)) == {"baroque"}
    assert keywords(url) == [ALL_POSITIVE, NONE3, NONE3]
    assert process(repo).status == "stored"
    assert keywords(url) == [ALL_POSITIVE, NONE3, NONE3]
    assert keywords(url, USER_B) is None  # other users untouched


def test_only_likes_user_and_empty_snapshot_after_last_delete(taste):
    url, _cold, likes, repo = taste
    likes.put(USER_A, "other-1-1")
    assert process(repo).status == "stored"
    assert keywords(url) == [NONE3, ALL_POSITIVE, NONE3]
    likes.delete(USER_A, "other-1-1")
    assert keywords(url) == [NONE3, NONE3, NONE3]  # cleared in the delete transaction
    assert process(repo).status == "empty"


def test_stale_result_stores_neither_embeddings_nor_keywords(taste):
    url, _cold, likes, repo = taste
    likes.put(USER_A, "other-1-1")
    old = repo.load_snapshot(USER_A)
    likes.put(USER_A, "other-1-2")  # version moves
    from classicfy_backend.schemas.ai import EraResult
    outcome = repo.save_results(old, [EraResult("classical_transition", unit(5), 1, 1, 0.0)],
                                snapshot_keywords(old))
    assert not outcome.stored
    assert keywords(url) is None and stored_rows(url) == {}


def test_missing_features_or_unrecoverable_ab_keep_stored_keywords_and_save_embeddings(taste):
    url, cold, likes, repo = taste
    cold.submit_selection(USER_A, "baroque", option_id("baroque", "A"))
    likes.put(USER_A, "other-2-1")
    assert process(repo).status == "stored"
    assert keywords(url) == [ALL_NEGATIVE, NONE3, ALL_POSITIVE]
    before = stored_rows(url)

    with psycopg.connect(url) as connection:
        connection.execute('UPDATE public.performance SET ' + ", ".join(f'"{c}" = NULL' for c in COLUMNS)
                           + ' WHERE "performanceID" = %s', (option_id("baroque", "A"),))
    likes.put(USER_A, "other-2-2")  # new input, but baroque's A/B features are unavailable
    assert process(repo).status == "stored"
    after = stored_rows(url)
    assert after["romantic_impressionist"]["updatedAt"] > before["romantic_impressionist"]["updatedAt"]
    assert after["baroque"]["updatedAt"] > before["baroque"]["updatedAt"]  # embedding still saved
    assert keywords(url) == [ALL_NEGATIVE, NONE3, ALL_POSITIVE]  # baroque kept, never guessed


def test_backfill_dry_run_writes_nothing_and_apply_writes_only_keywords(taste, monkeypatch):
    import importlib.util
    from pathlib import Path
    url, cold, likes, repo = taste
    cold.submit_selection(USER_A, "baroque", option_id("baroque", "A"))
    likes.put(USER_A, "other-1-1")
    assert keywords(url) is None  # never computed (no embedding pass ran)
    rows, version = stored_rows(url), profile_row(url)["requestVersion"]
    spec = importlib.util.spec_from_file_location(
        "era_backfill", Path(__file__).resolve().parents[1] / "scripts/backfill/era_keywords.py")
    backfill = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(backfill)
    settings = Settings(database_url=url)

    report = backfill.run(apply=False, settings=settings)
    assert report == {"mode": "dry-run", "users": 2, "unchanged": 1, "would_change": 1}
    assert keywords(url) is None and stored_rows(url) == rows

    report = backfill.run(apply=True, settings=settings)
    assert report["written"] == 1 and report["would_change"] == 1
    assert keywords(url) == [ALL_NEGATIVE, ALL_POSITIVE, NONE3]
    assert keywords(url, USER_B) is None  # no input: stays NULL
    assert stored_rows(url) == rows and profile_row(url)["requestVersion"] == version
    assert backfill.run(apply=True, settings=settings) == {"mode": "applied", "users": 2, "unchanged": 2}

    # A version change between computing and writing skips that user.
    real_save = backfill.EmbeddingRepository.save_era_keywords

    def racing(self, snapshot, updates):
        likes.put(USER_A, "other-1-2")
        return real_save(self, snapshot, updates)
    with psycopg.connect(url) as connection:
        connection.execute('UPDATE public.user_profile SET "eraKeyword" = NULL WHERE "userID" = %s', (USER_A,))
    monkeypatch.setattr(backfill.EmbeddingRepository, "save_era_keywords", racing)
    report = backfill.run(apply=True, settings=settings)
    assert report["skipped_version_changed"] == 1 and keywords(url) is None


def test_keywords_kept_on_temporary_problem_are_recomputed_by_the_next_normal_update(taste):
    url, cold, likes, repo = taste
    cold.submit_selection(USER_A, "baroque", option_id("baroque", "A"))
    assert process(repo).status == "stored"
    assert keywords(url) == [ALL_NEGATIVE, NONE3, NONE3]
    set_features(url, option_id("baroque", "A"), (None,) * 5)  # temporarily unavailable
    likes.put(USER_A, "other-0-1")
    assert process(repo).status == "stored"
    assert keywords(url) == [ALL_NEGATIVE, NONE3, NONE3]  # kept, not cleared or guessed
    set_features(url, option_id("baroque", "A"), NEG)     # data available again
    likes.put(USER_A, "other-0-2")                         # next normal taste update
    assert process(repo).status == "stored"
    # A/B weight 0 with two liked works: likes only (all positive).
    assert keywords(url) == [ALL_POSITIVE, NONE3, NONE3]


def status_by_era(cold, user=USER_A):
    return {item.eraGroup: item for item in cold.get_status(user).eras}


@pytest.mark.parametrize("label", ["A", "B"])
def test_status_returns_the_exactly_recovered_selection(taste, label):
    _url, cold, likes, _repo = taste
    cold.submit_selection(USER_A, "classical_transition", option_id("classical_transition", label))
    likes.put(USER_A, "other-1-1")
    likes.put(USER_A, "other-1-2")  # A/B weight 0 now: the selection is still reported
    status = status_by_era(cold)
    assert status["classical_transition"].selectedPerformanceID == option_id("classical_transition", label)
    assert status["baroque"].selectedPerformanceID is None and status["baroque"].canStart
    assert status_by_era(cold, USER_B)["classical_transition"].selectedPerformanceID is None


@pytest.mark.parametrize("damage", ["both_match", "none_match"])
def test_status_never_guesses_an_unrecoverable_selection(taste, damage, caplog):
    url, cold, _likes, _repo = taste
    cold.submit_selection(USER_A, "baroque", option_id("baroque", "A"))
    with psycopg.connect(url) as connection:
        if damage == "both_match":
            connection.execute('''UPDATE public.performance SET "performanceEmbedding" =
                (SELECT "performanceEmbedding" FROM public.performance WHERE "performanceID" = %s)
                WHERE "performanceID" = %s''', (option_id("baroque", "A"), option_id("baroque", "B")))
        else:
            connection.execute('UPDATE public.performance SET "performanceEmbedding" = %s WHERE "performanceID" = %s',
                               (json.dumps(unit(60)), option_id("baroque", "A")))
    era = status_by_era(cold)["baroque"]
    assert (era.isCompleted, era.reason, era.selectedPerformanceID) == (True, "already_completed", None)
    assert "A/B selection not recoverable" in caplog.text


def test_http_status_response_matches_the_documented_shape(taste, mock_auth, monkeypatch):
    from fastapi.testclient import TestClient
    from classicfy_backend.main import app
    from conftest import AUTH_HEADERS
    url, cold, _likes, _repo = taste
    monkeypatch.setenv("CLASSICFY_DATABASE_URL", url)
    cold.submit_selection(USER_A, "romantic_impressionist", option_id("romantic_impressionist", "B"))
    response = TestClient(app).get("/api/v1/users/me/cold-start", headers=AUTH_HEADERS)
    assert response.status_code == 200
    eras = response.json()["eras"]
    assert [list(era) for era in eras] == [["eraGroup", "isCompleted", "canStart", "hasEmbedding", "reason",
                                            "question", "selectedPerformanceID"]] * 3
    assert [era["selectedPerformanceID"] for era in eras] == [None, None, option_id("romantic_impressionist", "B")]


# ---- previous (restore-only) A/B options --------------------------------------------
def existing_previous_record(url, era, label):
    """An A/B record made while the previous question was live (stored as that flow did)."""
    vector = PREVIOUS_VECTORS[previous_option_id(era, label)]
    set_flag(url, era)
    put_row(url, era, vector, vector)
    return vector


@pytest.mark.parametrize("era", ERAS)
@pytest.mark.parametrize("label", ["A", "B"])
def test_previous_option_record_is_recovered_exactly_and_reported(taste, era, label):
    url, cold, _likes, repo = taste
    vector = existing_previous_record(url, era, label)
    with psycopg.connect(url, row_factory=dict_row) as connection:
        assert recover_ab_performance_id(connection, era, vector) == previous_option_id(era, label)
    rows = stored_rows(url)
    item = next(e for e in cold.get_status(USER_A).eras if e.eraGroup == era)
    assert item.isCompleted and item.selectedPerformanceID == previous_option_id(era, label)
    assert [o.performanceID for o in item.question.options] == [option_id(era, "A"), option_id(era, "B")]
    assert stored_rows(url) == rows  # status is read-only


@pytest.mark.parametrize("era", ERAS)
@pytest.mark.parametrize("label", ["A", "B"])
def test_current_option_record_is_still_recovered_with_previous_candidates_loaded(taste, era, label):
    url, cold, _likes, repo = taste
    cold.submit_selection(USER_A, era, option_id(era, label))
    snap = repo.load_snapshot(USER_A)
    with psycopg.connect(url, row_factory=dict_row) as connection:
        assert recover_ab_performance_id(connection, era, snap.ab_profiles[era]) == option_id(era, label)


@pytest.mark.parametrize("era", ERAS)
def test_previous_option_is_rejected_for_a_new_submission_without_changes(taste, era):
    url, cold, _likes, _repo = taste
    before = (stored_rows(url), profile_row(url))
    for label in ("A", "B"):
        with pytest.raises(PerformanceNotApproved):
            cold.submit_selection(USER_A, era, previous_option_id(era, label))
    assert (stored_rows(url), profile_row(url)) == before


def test_previous_option_features_drive_the_era_keywords_and_records_are_kept(taste):
    url, _cold, _likes, repo = taste
    set_features(url, previous_option_id("baroque", "A"), NEG)
    vector = existing_previous_record(url, "baroque", "A")
    assert process(repo).status == "stored"
    assert keywords(url) == [ALL_NEGATIVE, NONE3, NONE3]
    assert stored_rows(url)["baroque"]["ab"] == vector  # abInitialEmbedding never rewritten
    assert profile_row(url)["isEraColdStart"] == [1, 0, 0]


def test_previous_option_with_partial_keywords_keeps_the_partial_result(taste):
    url, _cold, _likes, repo = taste
    set_features(url, previous_option_id("baroque", "B"), (0.0, 0.3, -0.2, 0.1, -0.5))  # energy/texture unclear
    existing_previous_record(url, "baroque", "B")
    assert process(repo).status == "stored"
    assert keywords(url) == [[None, "정석적인", None], NONE3, NONE3]  # never forced to three


def test_previous_option_without_loaded_features_leaves_era_keyword_untouched(taste):
    url, _cold, _likes, repo = taste
    existing_previous_record(url, "baroque", "A")  # previous option features stay NULL
    assert process(repo).status == "stored"
    assert keywords(url) is None


def test_record_matching_a_current_and_a_previous_option_is_not_guessed(taste):
    url, cold, _likes, repo = taste
    with psycopg.connect(url) as connection:  # a previous option now shares current A's stored vector
        connection.execute('''UPDATE public.performance SET "performanceEmbedding" =
            (SELECT "performanceEmbedding" FROM public.performance WHERE "performanceID" = %s)
            WHERE "performanceID" = %s''', (option_id("baroque", "A"), previous_option_id("baroque", "A")))
    cold.submit_selection(USER_A, "baroque", option_id("baroque", "A"))
    snap = repo.load_snapshot(USER_A)
    with psycopg.connect(url, row_factory=dict_row) as connection:
        with pytest.raises(AbSelectionError):
            recover_ab_performance_id(connection, "baroque", snap.ab_profiles["baroque"])
    item = next(e for e in cold.get_status(USER_A).eras if e.eraGroup == "baroque")
    assert item.isCompleted and item.selectedPerformanceID is None


def test_record_matching_no_current_or_previous_option_stays_unrecovered(taste):
    url, cold, _likes, repo = taste
    set_flag(url, "baroque")
    put_row(url, "baroque", unit(62), unit(62))
    item = next(e for e in cold.get_status(USER_A).eras if e.eraGroup == "baroque")
    assert item.isCompleted and item.selectedPerformanceID is None
    assert process(repo).status == "stored"
    assert keywords(url) is None  # not recoverable: stored eraKeyword is not touched
