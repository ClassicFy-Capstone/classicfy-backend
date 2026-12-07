"""Cold Start HTTP contract and scheduler trigger rules (fake repository, mocked Auth, no DB)."""

import logging

import pytest
from fastapi.testclient import TestClient

from classicfy_backend import main
from classicfy_backend.db import DatabaseQueryError, DatabaseUnavailable
from classicfy_backend.main import app
from classicfy_backend.repositories.cold_start import (
    ColdStartResult, PerformanceNotApproved, PersonalizationExists,
)
from classicfy_backend.repositories.likes import ProfileNotFound
from classicfy_backend.routers.cold_start import get_repository
from classicfy_backend.schemas.cold_start import ColdStartSelectionResponse, ColdStartStatusResponse
from conftest import AUTH_HEADERS, USER_A, USER_B
from test_cold_start_schemas import status_payload
from test_embedding_trigger import SpyScheduler

BASE = "/api/v1/users/me/cold-start"
POST = BASE + "/baroque/selection"
BODY = {"performanceID": "performance_2686"}
USER_B_HEADERS = {"Authorization": "Bearer test-user-b"}


class FakeColdStart:
    """Mimics the repository contract: a version exists only for a committed first completion."""

    def __init__(self):
        self.calls = []
        self.failure = None
        self.completes = True      # first completion (True) or already-completed resubmission (False)
        self.version = 0
        self.committed = []        # versions that were committed before the call returned

    def get_status(self, user_id):
        self.calls.append(("status", user_id))
        if self.failure:
            raise self.failure
        return ColdStartStatusResponse.model_validate(status_payload())

    def submit_selection(self, user_id, era, performance_id):
        self.calls.append(("submit", user_id, era, performance_id))
        if self.failure:
            raise self.failure
        response = ColdStartSelectionResponse(eraGroup=era, isCompleted=True, changed=self.completes)
        if not self.completes:
            return ColdStartResult(response, None)
        self.version += 1
        self.committed.append(self.version)
        return ColdStartResult(response, self.version)


class CommitCheckingScheduler(SpyScheduler):
    def __init__(self, repository):
        super().__init__()
        self.repository = repository

    def notify(self, user_id, version):
        assert version in self.repository.committed  # never before the repository returned
        super().notify(user_id, version)


@pytest.fixture
def api(mock_auth, monkeypatch):
    repository = FakeColdStart()
    spy = CommitCheckingScheduler(repository)
    monkeypatch.setattr(main, "build_scheduler", lambda _settings: spy)
    app.dependency_overrides[get_repository] = lambda: repository
    try:
        with TestClient(app, headers=AUTH_HEADERS) as client:
            yield client, spy, repository
    finally:
        app.dependency_overrides.pop(get_repository, None)


# ---- GET ----------------------------------------------------------------------------
def test_get_returns_the_three_eras_for_the_authenticated_user_only(api):
    client, spy, repository = api
    response = client.get(BASE)
    assert response.status_code == 200
    assert response.json() == status_payload()
    assert [era["eraGroup"] for era in response.json()["eras"]] == [
        "baroque", "classical_transition", "romantic_impressionist"]
    assert client.get(BASE, headers=USER_B_HEADERS).status_code == 200
    # A userID in the query string is ignored; identity comes from the token only.
    client.get(BASE + f"?userID={USER_B}")
    assert repository.calls == [("status", USER_A), ("status", USER_B), ("status", USER_A)]
    assert spy.events == []


@pytest.mark.parametrize("failure, status, detail", [
    (ProfileNotFound(), 404, "User profile not found"),
    (DatabaseQueryError(), 500, "Internal server error"),
    (DatabaseUnavailable(), 503, "Catalog database unavailable"),
])
def test_get_error_mapping(api, failure, status, detail):
    client, spy, repository = api
    repository.failure = failure
    response = client.get(BASE)
    assert (response.status_code, response.json()) == (status, {"detail": detail})
    assert spy.events == []


# ---- POST ---------------------------------------------------------------------------
def test_first_completion_is_201_with_exactly_the_public_fields_and_notifies_once(api):
    client, spy, repository = api
    response = client.post(POST, json=BODY)
    assert response.status_code == 201
    assert response.json() == {"eraGroup": "baroque", "isCompleted": True, "changed": True}
    assert repository.calls == [("submit", USER_A, "baroque", "performance_2686")]
    assert spy.events == [(USER_A, 1)]


@pytest.mark.parametrize("performance_id", ["performance_2686", "performance_2689"])
def test_resubmission_is_200_without_change_and_never_notifies(api, performance_id):
    client, spy, repository = api
    repository.completes = False
    response = client.post(POST, json={"performanceID": performance_id})
    assert response.status_code == 200
    assert response.json() == {"eraGroup": "baroque", "isCompleted": True, "changed": False}
    assert spy.events == []


def test_each_real_completion_notifies_with_its_own_committed_version(api):
    client, spy, _ = api
    assert client.post(BASE + "/baroque/selection", json=BODY).status_code == 201
    assert client.post(BASE + "/classical_transition/selection", json={"performanceID": "performance_6523"},
                       headers=USER_B_HEADERS).status_code == 201
    assert spy.events == [(USER_A, 1), (USER_B, 2)]


@pytest.mark.parametrize("path", [
    BASE + "/Baroque/selection", BASE + "/romantic/selection", BASE + "/unknown/selection",
    BASE + "/%20/selection",
])
def test_invalid_era_is_422_before_any_repository_call(api, path):
    client, spy, repository = api
    assert client.post(path, json=BODY).status_code == 422
    assert repository.calls == [] and spy.events == []


@pytest.mark.parametrize("body", [
    None, {}, [], "performance_2686", {"performanceID": None}, {"performanceID": ""},
    {"performanceID": "   "}, {"performanceID": 2686}, {"performanceID": ["performance_2686"]},
    {"performanceID": "performance_\u0000"}, {"performanceID": "performance_2686", "userID": str(USER_B)},
    {"performanceID": "performance_2686", "embedding": [0.0] * 64},
    {"performanceID": "performance_2686", "requestVersion": 5},
])
def test_invalid_request_body_is_422_without_echoing_input(api, body):
    client, spy, repository = api
    response = client.post(POST, json=body)
    assert response.status_code == 422
    assert repository.calls == [] and spy.events == []
    for error in response.json()["detail"]:
        assert set(error) == {"type", "loc", "msg"}
    assert "performance_2686" not in response.text and str(USER_B) not in response.text


def test_malformed_json_is_422(api):
    client, spy, repository = api
    response = client.post(POST, content=b"{not json", headers={"Content-Type": "application/json"})
    assert response.status_code == 422 and repository.calls == [] and spy.events == []


def test_unapproved_performance_is_422_in_the_standard_shape_without_echo(api):
    client, spy, repository = api
    repository.failure = PerformanceNotApproved()
    response = client.post(POST, json={"performanceID": "performance_2075"})  # previous option
    assert response.status_code == 422
    assert response.json() == {"detail": [{
        "type": "value_error", "loc": ["body", "performanceID"],
        "msg": "Performance is not an approved option for this era"}]}
    assert "performance_2075" not in response.text and spy.events == []


def test_personalization_exists_is_409_with_the_exact_contract(api):
    client, spy, repository = api
    repository.failure = PersonalizationExists()
    response = client.post(POST, json=BODY)
    assert response.status_code == 409
    assert response.json() == {"detail": "personalization exists"}
    assert spy.events == []


@pytest.mark.parametrize("failure, status, detail", [
    (ProfileNotFound(), 404, "User profile not found"),
    (DatabaseQueryError("postgresql://user:secret@host/db failed"), 500, "Internal server error"),
    (DatabaseUnavailable("postgresql://user:secret@host/db"), 503, "Catalog database unavailable"),
])
def test_post_error_mapping_does_not_leak_internals_and_never_notifies(api, failure, status, detail):
    client, spy, repository = api
    repository.failure = failure
    response = client.post(POST, json=BODY)
    assert (response.status_code, response.json()) == (status, {"detail": detail})
    assert "secret" not in response.text and spy.events == []


@pytest.mark.parametrize("method, path", [("GET", BASE), ("POST", POST)])
@pytest.mark.parametrize("headers", [{"Authorization": ""}, {"Authorization": "Basic abc"}])
def test_missing_or_malformed_credentials_are_401_and_touch_nothing(api, method, path, headers):
    client, spy, repository = api
    response = client.request(method, path, headers=headers, json=BODY if method == "POST" else None)
    assert response.status_code == 401
    assert repository.calls == [] and spy.events == []


@pytest.mark.parametrize("method, path", [("GET", BASE), ("POST", POST)])
def test_rejected_token_and_anonymous_user_follow_the_existing_policy(api, mock_auth, method, path):
    import httpx
    client, spy, repository = api
    body = BODY if method == "POST" else None
    mock_auth["handler"] = lambda _request: httpx.Response(401, json={"error_code": "bad_jwt"})
    assert client.request(method, path, json=body).status_code == 401
    mock_auth["handler"] = lambda _request: httpx.Response(200, json={
        "id": str(USER_A), "is_anonymous": True})
    assert client.request(method, path, json=body).status_code == 403
    assert repository.calls == [] and spy.events == []


# ---- scheduler trigger edge cases ---------------------------------------------------
def test_scheduling_failure_does_not_change_the_committed_response(api, caplog):
    client, spy, repository = api
    spy.error = RuntimeError("scheduler broken")
    with caplog.at_level(logging.WARNING, logger="classicfy.embedding"):
        response = client.post(POST, json=BODY)
    assert response.status_code == 201
    assert response.json() == {"eraGroup": "baroque", "isCompleted": True, "changed": True}
    assert repository.committed == [1]
    assert any("failed to schedule embedding calculation" in record.message for record in caplog.records)
    assert "scheduler broken" not in caplog.text


def test_without_a_configured_scheduler_completion_is_still_201(mock_auth, monkeypatch):
    monkeypatch.delenv("CLASSICFY_AI_SERVER_URL", raising=False)
    repository = FakeColdStart()
    app.dependency_overrides[get_repository] = lambda: repository
    try:
        with TestClient(app, headers=AUTH_HEADERS) as client:
            assert app.state.embedding_scheduler is None
            response = client.post(POST, json=BODY)
            assert response.status_code == 201 and response.json()["changed"] is True
    finally:
        app.dependency_overrides.pop(get_repository, None)


# ---- OpenAPI ------------------------------------------------------------------------
def test_openapi_declares_both_endpoints_and_every_documented_status(api):
    client, _spy, _repo = api
    paths = client.get("/openapi.json").json()["paths"]
    get = paths[BASE]["get"]
    assert set(get["responses"]) >= {"200", "401", "403", "404", "500", "503"}
    assert get["responses"]["200"]["content"]["application/json"]["schema"]["$ref"].endswith("/ColdStartStatusResponse")
    post = paths[BASE + "/{eraGroup}/selection"]["post"]
    assert set(post["responses"]) >= {"200", "201", "401", "403", "404", "409", "422", "500", "503"}
    for status in ("200", "201"):
        assert post["responses"][status]["content"]["application/json"]["schema"]["$ref"].endswith(
            "/ColdStartSelectionResponse")
    assert post["responses"]["409"]["content"]["application/json"]["schema"]["$ref"].endswith("/ErrorResponse")
    era = next(parameter for parameter in post["parameters"] if parameter["name"] == "eraGroup")
    assert era["schema"]["enum"] == ["baroque", "classical_transition", "romantic_impressionist"]
    request_schema = post["requestBody"]["content"]["application/json"]["schema"]["$ref"].split("/")[-1]
    components = client.get("/openapi.json").json()["components"]["schemas"]
    assert set(components[request_schema]["properties"]) == {"performanceID"}
    assert components[request_schema]["additionalProperties"] is False
    assert set(components["ColdStartSelectionResponse"]["properties"]) == {"eraGroup", "isCompleted", "changed"}
