"""HTTP contract of GET /api/v1/compositions/{compositionID}/recommendations (fake repository)."""

import json

import pytest
from fastapi.testclient import TestClient

from ai_helpers import unit
from classicfy_backend.db import DatabaseQueryError, DatabaseUnavailable
from classicfy_backend.main import app
from classicfy_backend.repositories.likes import ProfileNotFound
from classicfy_backend.repositories.recommendations import RecommendationData
from classicfy_backend.routers.recommendations import get_repository
from classicfy_backend.services.embedding_scheduler import UserStateSnapshot
from conftest import AUTH_HEADERS, USER_A, USER_B

URL = "/api/v1/compositions/c1/recommendations"
METADATA = {"performanceID", "artistID", "artistName", "albumName", "eraGroup", "youtubeVideoID",
            "clipStartSeconds", "clipEndSeconds", "fullDurationSeconds", "features", "keywords"}


def vector(cosine):
    import math
    values = [0.0] * 64
    values[0], values[1] = cosine, math.sqrt(1 - cosine * cosine)
    return values


def candidate(performance_id, embedding, era="baroque"):
    return {"performanceID": performance_id, "artistID": "a1", "artistName": "Artist", "albumName": "Album",
            "eraGroup": era, "youtubeVideoID": "yt", "clipStartSeconds": 1.5, "clipEndSeconds": 9.0,
            "fullDurationSeconds": 120.0, "embedding": None if embedding is None else json.dumps(embedding)}


def default_data(**overrides):
    values = dict(composition_era="baroque", request_version=3, has_any_taste_input=True,
                  era_has_taste_input=True, embedding_row_present=True, user_embedding=json.dumps(unit(0)),
                  candidates=[candidate("p1", vector(0.2)), candidate("p2", vector(0.8))])
    values.update(overrides)
    return RecommendationData(**values)


class FakeRepository:
    def __init__(self):
        self.data = default_data()
        self.failure = None
        self.calls = []

    def load(self, user_id, composition_id):
        self.calls.append((user_id, composition_id))
        if self.failure:
            raise self.failure
        return self.data


class FakeScheduler:
    def __init__(self, state=None):
        self.state = state
        self.ensure_calls = []
        self.ensure_failure = None
        self.state_failure = None

    def state_snapshot(self, user_id):
        if self.state_failure:
            raise self.state_failure
        return self.state

    def ensure_current(self, user_id, version):
        if self.ensure_failure:
            raise self.ensure_failure
        self.ensure_calls.append((user_id, version))


@pytest.fixture
def api(mock_auth):
    repository = FakeRepository()
    app.dependency_overrides[get_repository] = lambda: repository
    try:
        with TestClient(app, headers=AUTH_HEADERS) as client:
            yield client, repository
    finally:
        app.dependency_overrides.pop(get_repository, None)


def install(scheduler):
    app.state.embedding_scheduler = scheduler   # the lifespan resets it to None on shutdown


# ---- contract -------------------------------------------------------------------------
def test_personalized_response_shape_and_metadata(api):
    client, repository = api
    response = client.get(URL)
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"compositionID", "eraGroup", "personalizationStatus", "unavailableReason",
                         "embeddingFreshness", "total", "rankedCount", "items"}
    assert body["compositionID"] == "c1" and body["eraGroup"] == "baroque"
    assert body["personalizationStatus"] == "personalized" and body["unavailableReason"] is None
    assert body["embeddingFreshness"] == "unknown"
    assert (body["total"], body["rankedCount"]) == (2, 2)
    assert [(item["performanceID"], item["rank"], item["similarityScore"]) for item in body["items"]] == [
        ("p2", 1, 0.8), ("p1", 2, 0.2)]
    for item in body["items"]:
        assert set(item) == METADATA | {"rank", "similarityScore"}
        assert item["artistName"] == "Artist" and item["youtubeVideoID"] == "yt"
        assert item["clipStartSeconds"] == 1.5 and item["fullDurationSeconds"] == 120.0
    assert repository.calls == [(USER_A, "c1")]


def test_embeddings_never_appear_in_the_response(api):
    client, repository = api
    body = client.get(URL).json()
    keys = set(body) | {key for item in body["items"] for key in item}
    assert not {"embedding", "performanceEmbedding", "abInitialEmbedding"} & keys
    assert "[1.0, 0.0" not in client.get(URL).text and "0.0, 0.0" not in client.get(URL).text


@pytest.mark.parametrize("overrides,reason", [
    (dict(era_has_taste_input=False, has_any_taste_input=False, embedding_row_present=False,
          user_embedding=None), "no_taste_input"),
    (dict(embedding_row_present=False, user_embedding=None), "not_computed"),
    (dict(user_embedding=json.dumps([0.0] * 64)), "invalid_embedding"),
    (dict(composition_era=None), "era_unavailable"),
    (dict(candidates=[candidate("p1", None), candidate("p2", [0.0] * 64)]), "no_rankable_candidates"),
])
def test_unavailable_states_are_200_with_all_candidates_and_null_ranks(api, overrides, reason):
    client, repository = api
    repository.data = default_data(**overrides)
    response = client.get(URL)
    assert response.status_code == 200
    body = response.json()
    assert body["personalizationStatus"] == "unavailable" and body["unavailableReason"] == reason
    assert body["rankedCount"] == 0 and body["total"] == len(body["items"]) == len(repository.data.candidates)
    assert all(item["rank"] is None and item["similarityScore"] is None for item in body["items"])


def test_work_without_any_candidate_is_an_empty_200(api):
    client, repository = api
    repository.data = default_data(candidates=[])
    body = client.get(URL).json()
    assert body["items"] == [] and body["total"] == 0 and body["rankedCount"] == 0
    assert body["personalizationStatus"] == "unavailable"


def test_partly_rankable_candidates_keep_unranked_ones_last(api):
    client, repository = api
    repository.data = default_data(candidates=[
        candidate("bad", None), candidate("p1", vector(0.1)), candidate("other-era", vector(0.9), era="romantic_impressionist"),
        candidate("p2", vector(0.7))])
    body = client.get(URL).json()
    assert [(item["performanceID"], item["rank"]) for item in body["items"]] == [
        ("p2", 1), ("p1", 2), ("bad", None), ("other-era", None)]
    assert (body["total"], body["rankedCount"]) == (4, 2) and body["personalizationStatus"] == "personalized"
    assert body["items"][2]["similarityScore"] is None


def test_query_parameters_cannot_select_a_user_or_change_ordering(api):
    client, repository = api
    client.get(URL + "?userID=" + str(USER_B) + "&limit=1&sort=desc&topK=1")
    assert repository.calls == [(USER_A, "c1")]


# ---- errors ---------------------------------------------------------------------------
def test_authentication_required_and_anonymous_rejected(api, mock_auth):
    client, repository = api
    assert client.get(URL, headers={"Authorization": ""}).status_code == 401
    assert TestClient(app).get(URL).status_code == 401
    import httpx
    mock_auth["handler"] = lambda request: httpx.Response(200, json={"id": str(USER_A), "is_anonymous": True})
    assert client.get(URL).status_code == 403
    assert repository.calls == []


def test_missing_composition_and_profile_are_404(api):
    client, repository = api
    repository.data = None
    assert client.get(URL).json() == {"detail": "Composition not found"}
    repository.failure = ProfileNotFound()
    response = client.get(URL)
    assert response.status_code == 404 and response.json() == {"detail": "User profile not found"}


def test_validation_errors_are_422_and_do_not_reach_the_database(api):
    client, repository = api
    assert client.get("/api/v1/compositions/bad%00id/recommendations").status_code == 422
    assert repository.calls == []


@pytest.mark.parametrize("failure,status,detail", [
    (DatabaseUnavailable(), 503, "Catalog database unavailable"),
    (DatabaseQueryError(), 500, "Internal server error"),
    (RuntimeError("SELECT secret FROM x postgres://u:p@host"), 500, "Internal server error"),
])
def test_database_failures_use_the_existing_error_contract(api, failure, status, detail):
    client, repository = api
    repository.failure = failure
    response = client.get(URL)
    assert response.status_code == status and response.json() == {"detail": detail}
    assert "secret" not in response.text and "postgres" not in response.text


def test_response_validation_failure_is_a_safe_500(api):
    client, repository = api
    repository.data = default_data(candidates=[{**candidate("p1", vector(0.2)), "eraGroup": "not-an-era"}])
    response = client.get(URL)
    assert response.status_code == 500 and response.json() == {"detail": "Internal server error"}


# ---- scheduler state and indirect refresh ---------------------------------------------
@pytest.mark.parametrize("state,freshness,refresh", [
    (UserStateSnapshot(3, 3, None, False), "confirmed_current", False),
    (UserStateSnapshot(3, 2, None, True), "refreshing", False),
    (UserStateSnapshot(3, 2, 3, False), "refresh_failed", False),
    (None, "unknown", True),
    (UserStateSnapshot(2, 2, None, False), "unknown", True),
])
def test_freshness_and_refresh_with_an_active_scheduler(api, state, freshness, refresh):
    client, repository = api
    scheduler = FakeScheduler(state)
    install(scheduler)
    body = client.get(URL).json()
    assert body["embeddingFreshness"] == freshness and body["personalizationStatus"] == "personalized"
    assert scheduler.ensure_calls == ([(USER_A, 3)] if refresh else [])


def test_no_scheduler_means_unknown_and_no_refresh(api):
    client, _repository = api
    install(None)
    assert client.get(URL).json()["embeddingFreshness"] == "unknown"


def test_user_without_any_taste_input_never_schedules(api):
    client, repository = api
    repository.data = default_data(has_any_taste_input=False, era_has_taste_input=False,
                                   embedding_row_present=False, user_embedding=None)
    scheduler = FakeScheduler(None)
    install(scheduler)
    assert client.get(URL).json()["unavailableReason"] == "no_taste_input"
    assert scheduler.ensure_calls == []


def test_input_in_another_era_still_schedules_a_user_level_refresh(api):
    client, repository = api
    repository.data = default_data(era_has_taste_input=False, embedding_row_present=False, user_embedding=None)
    scheduler = FakeScheduler(None)
    install(scheduler)
    assert client.get(URL).json()["unavailableReason"] == "no_taste_input"
    assert scheduler.ensure_calls == [(USER_A, 3)]


def test_a_failing_refresh_request_does_not_fail_the_ranking_response(api):
    client, _repository = api
    scheduler = FakeScheduler(None)
    scheduler.ensure_failure = RuntimeError("boom")
    install(scheduler)
    response = client.get(URL)
    assert response.status_code == 200 and response.json()["personalizationStatus"] == "personalized"


def test_unreadable_scheduler_state_is_unknown_not_an_error(api):
    client, _repository = api
    scheduler = FakeScheduler(UserStateSnapshot(3, 3, None, False))
    scheduler.state_failure = RuntimeError("boom")
    install(scheduler)
    assert client.get(URL).json()["embeddingFreshness"] == "unknown"


def test_the_endpoint_returns_before_any_ai_work_and_uses_the_stored_embedding(api):
    client, _repository = api
    scheduler = FakeScheduler(None)
    install(scheduler)
    body = client.get(URL).json()
    assert body["personalizationStatus"] == "personalized" and scheduler.ensure_calls == [(USER_A, 3)]


# ---- STEP 4-A additions -----------------------------------------------------------------
def test_openapi_declares_exactly_one_get_with_the_documented_error_responses(api):
    client, _repository = api
    path = client.get("/openapi.json").json()["paths"]["/api/v1/compositions/{compositionID}/recommendations"]
    assert set(path) == {"get"}
    assert set(path["get"]["responses"]) == {"200", "401", "403", "404", "422", "500", "503"}
    assert [item["name"] for item in path["get"]["parameters"]] == ["compositionID"]   # no userID/sort/topK


def test_scheduler_failures_are_logged_without_sensitive_data(api, caplog):
    import logging
    client, _repository = api
    scheduler = FakeScheduler(None)
    scheduler.state_failure = RuntimeError("secret-detail postgres://u:p@h")
    install(scheduler)
    with caplog.at_level(logging.WARNING, logger="classicfy.embedding"):
        assert client.get(URL).status_code == 200
    assert "failed to read embedding scheduler state" in caplog.text and "RuntimeError" in caplog.text
    assert "secret-detail" not in caplog.text and "postgres://" not in caplog.text
    scheduler.state_failure, scheduler.ensure_failure = None, RuntimeError("secret-detail")
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="classicfy.embedding"):
        assert client.get(URL).status_code == 200
    assert "failed to schedule embedding refresh" in caplog.text and "secret-detail" not in caplog.text


@pytest.mark.parametrize("overrides,message", [
    (dict(user_embedding=json.dumps([0.0] * 64)), "invalid stored user embedding"),
    (dict(embedding_row_present=False, user_embedding=None, era_cold_start_completed=True),
     "cold start completed but no usable embedding row"),
    (dict(candidates=[candidate("p1", vector(0.2)), candidate("p2", None)]), "candidates without a usable embedding"),
])
def test_data_problems_are_logged_but_the_response_stays_200(api, caplog, overrides, message):
    import logging
    client, repository = api
    repository.data = default_data(**overrides)
    with caplog.at_level(logging.WARNING, logger="classicfy.recommendation"):
        assert client.get(URL).status_code == 200
    assert message in caplog.text and "0.0, 0.0" not in caplog.text


def test_ordinary_waiting_for_the_first_calculation_is_not_reported_as_a_data_problem(api, caplog):
    import logging
    client, repository = api
    repository.data = default_data(embedding_row_present=False, user_embedding=None)   # like exists, no row yet
    with caplog.at_level(logging.WARNING, logger="classicfy.recommendation"):
        assert client.get(URL).json()["unavailableReason"] == "not_computed"
    assert caplog.text == ""
