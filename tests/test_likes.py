"""HTTP contracts with real mocked Auth transport; SQL is tested separately."""

from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from classicfy_backend.db import DatabaseQueryError, DatabaseUnavailable
from classicfy_backend.eras import ERA_COLD_START_INDEX
from classicfy_backend.main import app
from classicfy_backend.repositories.likes import PerformanceNotFound, ProfileNotFound, validated_era
from classicfy_backend.routers.likes import get_repository
from classicfy_backend.schemas.likes import LikedPerformance, LikeListResponse, LikeMutationResponse
from conftest import AUTH_HEADERS, USER_A, USER_B

BASE = "/api/v1/users/me/likes"
ENDPOINTS = [("PUT", BASE + "/r1"), ("DELETE", BASE + "/r1"), ("GET", BASE)]
NOW = datetime(2026, 11, 30, 3, tzinfo=timezone.utc)


def metadata(performance_id, created_at):
    return dict(performanceID=performance_id, compositionID="c1", compositionTitle=None,
                composerID="co1", composerName=None, artistID="a1", artistName=None,
                eraGroup="baroque", createdAt=created_at, features=None, keywords=None)


class Likes:
    def __init__(self):
        self.rows = {}
        self.calls = []
        self.failure = None

    def check(self, user_id, performance_id=None):
        self.calls.append((user_id, performance_id))
        if self.failure:
            raise self.failure
        if performance_id is not None and performance_id not in ("r1", "r2"):
            raise PerformanceNotFound

    def put(self, user_id, performance_id):
        self.check(user_id, performance_id)
        key = (user_id, performance_id)
        changed = key not in self.rows
        if changed:
            self.rows[key] = NOW + timedelta(seconds=len(self.calls))
        return LikeMutationResponse(performanceID=performance_id, isLiked=True,
                                    changed=changed, createdAt=self.rows[key])

    def delete(self, user_id, performance_id):
        self.check(user_id, performance_id)
        deleted = self.rows.pop((user_id, performance_id), None)
        return LikeMutationResponse(performanceID=performance_id, isLiked=False,
                                    changed=deleted is not None, createdAt=None)

    def list(self, user_id):
        self.check(user_id)
        rows = [metadata(pid, timestamp) for (uid, pid), timestamp in self.rows.items() if uid == user_id]
        return LikeListResponse(items=rows, total=len(rows))


@pytest.fixture
def likes(mock_auth):
    repository = Likes()
    app.dependency_overrides[get_repository] = lambda: repository
    try:
        with TestClient(app, headers=AUTH_HEADERS) as client:
            yield client, repository
    finally:
        app.dependency_overrides.pop(get_repository, None)


def test_http_lifecycle_and_exact_response_contract(likes):
    client, _repository = likes
    assert client.get(BASE).json() == {"items": [], "total": 0}
    first = client.put(BASE + "/r1")
    assert first.status_code == 201
    assert first.json() == {"performanceID": "r1", "isLiked": True, "changed": True,
                            "createdAt": "2026-11-30T03:00:02Z"}
    again = client.put(BASE + "/r1")
    assert again.status_code == 200
    assert again.json() == {**first.json(), "changed": False}
    listing = client.get(BASE)
    assert listing.status_code == 200
    assert listing.json() == {"items": [{**metadata("r1", first.json()["createdAt"])}], "total": 1}
    for changed in (True, False):
        response = client.delete(BASE + "/r1")
        assert response.status_code == 200
        assert response.json() == {"performanceID": "r1", "isLiked": False,
                                    "changed": changed, "createdAt": None}
    readded = client.put(BASE + "/r1")
    assert readded.status_code == 201
    assert readded.json()["createdAt"] > first.json()["createdAt"]
    assert client.put(BASE + "/r2").status_code == 201
    assert client.get(BASE).json()["total"] == 2


@pytest.mark.parametrize("method,path", ENDPOINTS)
@pytest.mark.parametrize("header", [None, "Basic invalid", "Bearer rejected"])
def test_authentication_required(likes, mock_auth, method, path, header):
    _client, repository = likes
    mock_auth["handler"] = lambda _: httpx.Response(401, json={"error_code": "bad_jwt"})
    with TestClient(app) as client:
        response = client.request(method, path, headers={"Authorization": header} if header else {})
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert repository.calls == []


@pytest.mark.parametrize("method,path", ENDPOINTS)
@pytest.mark.parametrize("failure,status", [("anonymous", 403), ("outage", 503)])
def test_anonymous_and_auth_outage(likes, mock_auth, method, path, failure, status):
    client, repository = likes
    mock_auth["handler"] = lambda _: (
        httpx.Response(200, json={"id": str(USER_A), "is_anonymous": True}) if failure == "anonymous"
        else httpx.Response(503, text="private upstream error"))
    response = client.request(method, path)
    assert response.status_code == status
    assert "private" not in response.text
    assert repository.calls == []


@pytest.mark.parametrize("method,path", ENDPOINTS)
@pytest.mark.parametrize("failure,status,detail", [
    (ProfileNotFound(), 404, "User profile not found"),
    (DatabaseUnavailable("private database detail"), 503, "Catalog database unavailable"),
    (DatabaseQueryError("private query detail"), 500, "Internal server error"),
    (RuntimeError("private internal detail"), 500, "Internal server error"),
])
def test_safe_errors(likes, method, path, failure, status, detail, caplog):
    client, repository = likes
    repository.failure = failure
    response = client.request(method, path)
    assert response.status_code == status
    assert response.json() == {"detail": detail}
    assert "private" not in response.text + caplog.text


@pytest.mark.parametrize("method", ["PUT", "DELETE"])
def test_missing_performance_and_nul(likes, method):
    client, repository = likes
    response = client.request(method, BASE + "/missing")
    assert response.status_code == 404
    assert response.json() == {"detail": "Performance not found"}
    before = list(repository.calls)
    response = client.request(method, BASE + "/r%001")
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["path", "performanceID"]
    assert repository.calls == before
    # An empty segment does not invoke the mutation endpoint.
    assert client.request(method, BASE + "/", follow_redirects=True).status_code == 405
    assert repository.calls == before


def test_untrusted_inputs_never_select_user_or_metadata(likes):
    client, repository = likes
    untrusted = dict(userID=str(USER_B), requestVersion=999, createdAt="1900-01-01T00:00:00Z",
                     eraGroup="romantic_impressionist", isEraColdStart=[1, 1, 1], performanceEmbedding=[99])
    first = client.put(BASE + "/r1", json=untrusted, params={"userID": str(USER_B), "requestVersion": 999})
    assert first.status_code == 201 and first.json()["createdAt"].startswith("2026-")
    b_headers = {"Authorization": "Bearer test-user-b"}
    assert client.get(BASE, headers=b_headers).json() == {"items": [], "total": 0}
    response = client.request("GET", BASE, json=untrusted, params={"userID": str(USER_B)})
    assert response.json()["total"] == 1
    assert client.request("DELETE", BASE + "/r1", json=untrusted, params={"userID": str(USER_B)}).json()["changed"]
    assert repository.calls == [(USER_A, "r1"), (USER_B, None), (USER_A, None), (USER_A, "r1")]
    assert repository.rows == {}


def test_openapi_response_models_and_no_request_body(likes):
    client, _ = likes
    paths = client.get("/openapi.json").json()["paths"]
    for method, path in ENDPOINTS:
        operation = paths[path.replace("r1", "{performanceID}")][method.lower()]
        assert operation["security"] == [{"HTTPBearer": []}]
        assert "requestBody" not in operation
        assert all(parameter["in"] == "path" for parameter in operation.get("parameters", []))
        for status in (["200", "201"] if method == "PUT" else ["200"]):
            schema = operation["responses"][status]["content"]["application/json"]["schema"]
            assert schema["$ref"].endswith("LikeListResponse" if method == "GET" else "LikeMutationResponse")


@pytest.mark.parametrize("is_liked,timestamp", [(True, None), (False, NOW), (True, NOW.replace(tzinfo=None))])
def test_invalid_mutation_timestamp(is_liked, timestamp):
    with pytest.raises(ValidationError):
        LikeMutationResponse(performanceID="r1", isLiked=is_liked, changed=True, createdAt=timestamp)


def test_schema_utc_and_list_invariants():
    offset = NOW.astimezone(timezone(timedelta(hours=9)))
    item = LikedPerformance(**metadata("r1", offset))
    assert item.model_dump(mode="json")["createdAt"] == "2026-11-30T03:00:00Z"
    for total in (-1, 0, 2):
        with pytest.raises(ValidationError):
            LikeListResponse(items=[item], total=total)
    for timestamp in (None, NOW.replace(tzinfo=None)):
        with pytest.raises(ValidationError):
            LikedPerformance(**metadata("r1", timestamp))


def test_shared_era_indices_match_documented_order():
    assert dict(ERA_COLD_START_INDEX) == {"baroque": 0, "classical_transition": 1, "romantic_impressionist": 2}


@pytest.mark.parametrize("performance_era,composition_era", [
    (None, None), ("unknown", "unknown"), ("baroque", "romantic_impressionist"), ("baroque", None),
])
def test_era_integrity_errors(performance_era, composition_era):
    with pytest.raises(DatabaseQueryError):
        validated_era(performance_era, composition_era)
