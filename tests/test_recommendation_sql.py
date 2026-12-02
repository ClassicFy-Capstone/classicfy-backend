"""Recommendation repository and endpoint on the loopback-only disposable *_test database.

Reuses the Cold Start fixture (full unchanged migration, Auth roles, seeded works). Skipped
unless CLASSICFY_TEST_DATABASE_URL points at such a database; Supabase and the AI server are
never contacted. Run sequentially (no pytest-xdist on the same database).

Seed: composition `other-c{0,1,2}` (baroque / classical_transition / romantic_impressionist)
with performances `other-{i}-1` (unit(30+i)) and `other-{i}-2` (unit(33+i)).
"""

import json

import psycopg
import pytest
from fastapi.testclient import TestClient

from ai_helpers import unit
from classicfy_backend.config import Settings
from classicfy_backend.main import app
from classicfy_backend.repositories.likes import LikeRepository, ProfileNotFound
from classicfy_backend.repositories.recommendations import RecommendationRepository
from classicfy_backend.services.embedding_scheduler import UserStateSnapshot
from conftest import AUTH_HEADERS, USER_A, USER_B
from test_cold_start_sql import (  # noqa: F401  (cold_sql: fixture; the rest: helpers)
    ERAS, add_like, cold_sql, profile_row, put_row, set_flag, stored_rows,
)
from test_likes_sql import snapshot
from test_users_sql import profile_database  # noqa: F401


@pytest.fixture
def rec(cold_sql):
    url, _cold = cold_sql
    return url, RecommendationRepository(Settings(database_url=url))


def ids(data):
    return [row["performanceID"] for row in data.candidates]


def set_performance_embedding(url, performance_id, vector_text):
    with psycopg.connect(url) as connection:
        connection.execute('UPDATE public.performance SET "performanceEmbedding" = %s::extensions.vector '
                           'WHERE "performanceID" = %s', (vector_text, performance_id))


def test_only_the_works_own_performances_in_the_works_era_are_loaded(rec):
    url, repository = rec
    add_like(url, "other-0-1")
    put_row(url, "baroque", unit(33), None)
    put_row(url, "classical_transition", unit(34), None)
    data = repository.load(USER_A, "other-c0")
    assert sorted(ids(data)) == ["other-0-1", "other-0-2"]
    assert data.composition_era == "baroque" and data.era_has_taste_input
    assert json.loads(data.user_embedding) == unit(33)          # the baroque row, not classical's


def test_other_eras_embedding_is_never_used(rec):
    url, repository = rec
    add_like(url, "other-1-1")
    put_row(url, "classical_transition", unit(40), None)
    baroque = repository.load(USER_A, "other-c0")
    assert baroque.era_has_taste_input is False and baroque.user_embedding is None
    assert baroque.has_any_taste_input is True                  # input exists, in another era
    classical = repository.load(USER_A, "other-c1")
    assert classical.era_has_taste_input and json.loads(classical.user_embedding) == unit(40)


def test_other_users_data_is_isolated(rec):
    url, repository = rec
    add_like(url, "other-0-1", USER_A)
    put_row(url, "baroque", unit(33), None, USER_A)
    add_like(url, "other-0-2", USER_B)
    put_row(url, "baroque", unit(7), None, USER_B)
    assert json.loads(repository.load(USER_A, "other-c0").user_embedding) == unit(33)
    assert json.loads(repository.load(USER_B, "other-c0").user_embedding) == unit(7)


def test_ab_initial_embedding_is_not_used_and_completed_ab_counts_as_input(rec):
    url, repository = rec
    set_flag(url, "baroque")
    put_row(url, "baroque", unit(1), unit(2))
    data = repository.load(USER_A, "other-c0")
    assert data.era_has_taste_input and json.loads(data.user_embedding) == unit(1)
    with psycopg.connect(url) as connection:
        connection.execute('UPDATE public.user_era_embedding SET "embedding" = NULL WHERE "userID" = %s', (USER_A,))
    data = repository.load(USER_A, "other-c0")
    assert data.embedding_row_present and data.user_embedding is None   # abInitial is never substituted


def test_leftover_embedding_without_current_input_is_not_loaded(rec):
    url, repository = rec
    put_row(url, "baroque", unit(1), None)
    data = repository.load(USER_A, "other-c0")
    assert data.era_has_taste_input is False and data.user_embedding is None and not data.has_any_taste_input


def test_deleting_all_likes_removes_input_even_though_the_version_stays_raised(rec):
    url, repository = rec
    likes = LikeRepository(Settings(database_url=url))
    likes.put(USER_A, "other-0-1")
    likes.delete(USER_A, "other-0-1")
    data = repository.load(USER_A, "other-c0")
    assert data.request_version == 2 and not data.has_any_taste_input and not data.era_has_taste_input


def test_liked_performances_stay_candidates(rec):
    url, repository = rec
    add_like(url, "other-0-1")
    put_row(url, "baroque", unit(30), None)
    assert "other-0-1" in ids(repository.load(USER_A, "other-c0"))


def test_missing_composition_and_profile(rec):
    url, repository = rec
    assert repository.load(USER_A, "does-not-exist") is None
    with pytest.raises(ProfileNotFound):
        repository.load(__import__("uuid").UUID("550e8400-e29b-41d4-a716-4466554400ff"), "other-c0")


def test_candidates_use_catalog_order_and_carry_raw_embedding_text(rec):
    url, repository = rec
    data = repository.load(USER_A, "other-c0")
    assert ids(data) == ["other-0-1", "other-0-2"]
    assert all(row["embedding"].startswith("[") for row in data.candidates)


def test_the_read_never_changes_any_data(rec):
    url, repository = rec
    add_like(url, "other-0-1")
    put_row(url, "baroque", unit(33), unit(34))
    before = snapshot(url)
    for composition in ("other-c0", "other-c1", "other-c2"):
        repository.load(USER_A, composition)
    assert snapshot(url) == before


# ---- endpoint on the real repository ---------------------------------------------------
class RecordingScheduler:
    def __init__(self, state=None):
        self.state, self.calls = state, []

    def state_snapshot(self, _user):
        return self.state

    def ensure_current(self, user, version):
        self.calls.append((user, version))


@pytest.fixture
def client(rec, mock_auth, monkeypatch):
    url, _repository = rec
    monkeypatch.setenv("CLASSICFY_DATABASE_URL", url)
    with TestClient(app, headers=AUTH_HEADERS) as test_client:
        yield test_client, url


def test_end_to_end_ranking_with_a_real_database(client):
    test_client, url = client
    add_like(url, "other-0-1")
    put_row(url, "baroque", unit(33), None)
    scheduler = RecordingScheduler()
    app.state.embedding_scheduler = scheduler
    before = snapshot(url)
    body = test_client.get("/api/v1/compositions/other-c0/recommendations").json()
    assert body["personalizationStatus"] == "personalized" and body["eraGroup"] == "baroque"
    assert [(item["performanceID"], item["rank"], item["similarityScore"]) for item in body["items"]] == [
        ("other-0-2", 1, 1.0), ("other-0-1", 2, 0.0)]
    assert snapshot(url) == before                               # no direct data change
    assert scheduler.calls == [(USER_A, profile_row(url)["requestVersion"])]


def test_end_to_end_unavailable_states_and_unranked_candidates(client):
    test_client, url = client
    first = test_client.get("/api/v1/compositions/other-c0/recommendations").json()
    assert first["unavailableReason"] == "no_taste_input" and first["total"] == 2 and first["rankedCount"] == 0
    add_like(url, "other-0-1")
    assert test_client.get("/api/v1/compositions/other-c0/recommendations").json()["unavailableReason"] == "not_computed"
    put_row(url, "baroque", unit(33), None)
    set_performance_embedding(url, "other-0-1", json.dumps([2.0] + [0.0] * 63))   # not normalized
    body = test_client.get("/api/v1/compositions/other-c0/recommendations").json()
    assert [(item["performanceID"], item["rank"]) for item in body["items"]] == [("other-0-2", 1), ("other-0-1", None)]
    assert test_client.get("/api/v1/compositions/nope/recommendations").status_code == 404


def test_candidate_of_a_different_era_is_not_ranked(client):
    test_client, url = client
    add_like(url, "other-0-2")      # the like must stay a valid baroque input; the other candidate is altered
    put_row(url, "baroque", unit(33), None)
    with psycopg.connect(url) as connection:
        connection.execute('UPDATE public.performance SET "eraGroup" = %s WHERE "performanceID" = %s',
                           ("classical_transition", "other-0-1"))
    body = test_client.get("/api/v1/compositions/other-c0/recommendations").json()
    assert [(item["performanceID"], item["rank"]) for item in body["items"]] == [("other-0-2", 1), ("other-0-1", None)]


def test_confirmed_current_needs_the_scheduler_to_match_the_database_version(client):
    test_client, url = client
    add_like(url, "other-0-1")
    put_row(url, "baroque", unit(33), None)
    version = profile_row(url)["requestVersion"]
    scheduler = RecordingScheduler(UserStateSnapshot(version, version, None, False))
    app.state.embedding_scheduler = scheduler
    assert test_client.get("/api/v1/compositions/other-c0/recommendations").json()["embeddingFreshness"] == "confirmed_current"
    assert scheduler.calls == []
    scheduler.state = UserStateSnapshot(version - 1, version - 1, None, False)
    assert test_client.get("/api/v1/compositions/other-c0/recommendations").json()["embeddingFreshness"] == "unknown"
    assert scheduler.calls == [(USER_A, version)]
