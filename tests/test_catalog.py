from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from classicfy_backend.main import app
from classicfy_backend.routers.catalog import get_repository
from conftest import AUTH_HEADERS


COMPOSITIONS = [
    {"compositionID": "c1", "title": "Ballade No. 1", "composerID": "p1",
     "composerName": "Chopin", "eraGroup": "romantic_impressionist", "performanceCount": 2},
    {"compositionID": "c2", "title": "100% Moon_!", "composerID": "p1",
     "composerName": "Chopin", "eraGroup": "romantic_impressionist", "performanceCount": 0},
]
PERFORMANCE = {
    "performanceID": "r1", "sourcePerformanceID": "source1", "compositionID": "c1",
    "compositionTitle": "Ballade No. 1", "composerID": "p1", "composerName": "Chopin",
    "artistID": "a1", "artistName": "Ashkenazy", "eraGroup": "romantic_impressionist",
    "albumName": None, "youtubeVideoID": "video1", "clipStartSeconds": Decimal("35.2"),
    "clipEndSeconds": Decimal("65.8"), "fullDurationSeconds": 540.0,
    "relativeBinary": [-1, 1, 0, 1, -1],
    "relativeValue": [-3.2, 2.1, 0.0, 1.4, -0.05],
    "performanceEmbedding": "never expose",
    "features": {"tempo": 0.5, "dynamics": 0.25, "rubato": -0.1, "articulation": -0.2, "pedaling": 0.3},
    "keywords": {"energy": "역동적인", "flexibility": "정석적인", "texture": None},
}


class FakeRepository:
    def __init__(self):
        self.search_args = None

    def list_compositions(self, q, era_group, limit, offset):
        self.search_args = q, era_group, limit, offset
        items = [COMPOSITIONS[0]] if not q or q.lower() in "chopin ballade no. 1" else []
        if era_group and era_group != "romantic_impressionist":
            items = []
        return {"items": items[offset:offset + limit], "total": len(items),
                "limit": limit, "offset": offset}

    def get_composition(self, composition_id):
        return next((row for row in COMPOSITIONS if row["compositionID"] == composition_id), None)

    def list_performances(self, composition_id):
        if self.get_composition(composition_id) is None:
            return None
        items = [PERFORMANCE] if composition_id == "c1" else []
        return {"compositionID": composition_id, "items": items, "total": len(items)}

    def get_performance(self, performance_id):
        return PERFORMANCE if performance_id == "r1" else None


@pytest.fixture
def api(mock_auth):
    repository = FakeRepository()
    app.dependency_overrides[get_repository] = lambda: repository
    try:
        yield TestClient(app, headers=AUTH_HEADERS), repository
    finally:
        app.dependency_overrides.clear()


def test_search_contract(api):
    client, repository = api
    response = client.get("/api/v1/compositions", params={"q": "  CHOPIN  ", "limit": 1, "offset": 0})
    assert response.status_code == 200
    assert repository.search_args == ("CHOPIN", None, 1, 0)
    assert response.json()["items"][0]["composerName"] == "Chopin"
    assert client.get("/api/v1/compositions", params={"q": "ballade"}).json()["total"] == 1
    assert client.get("/api/v1/compositions", params={"q": "  "}).json()["total"] == 1
    assert client.get("/api/v1/compositions", params={"q": "missing"}).json()["items"] == []
    assert client.get("/api/v1/compositions", params={"q": "Chopin", "eraGroup": "baroque"}).json()["total"] == 0
    assert client.get("/api/v1/compositions", params={"q": "Chopin", "eraGroup": "romantic_impressionist"}).json()["total"] == 1
    assert client.get("/api/v1/compositions", params={"offset": 1}).json()["items"] == []


@pytest.mark.parametrize("params", [
    {"limit": 0}, {"limit": 101}, {"offset": -1}, {"eraGroup": "unknown"},
    {"q": "x" * 101},
])
def test_invalid_search_parameters(api, params):
    client, _ = api
    assert client.get("/api/v1/compositions", params=params).status_code == 422


def test_detail_and_empty_performances(api):
    client, _ = api
    assert client.get("/api/v1/compositions/c1").json()["performanceCount"] == 2
    assert client.get("/api/v1/compositions/c2").json()["performanceCount"] == 0
    assert client.get("/api/v1/compositions/missing").status_code == 404
    listed = client.get("/api/v1/compositions/c1/performances").json()
    assert listed["total"] == 1
    assert listed["items"][0]["clipStartSeconds"] == 35.2
    assert "sourcePerformanceID" not in listed["items"][0]
    assert client.get("/api/v1/compositions/c2/performances").json()["items"] == []
    assert client.get("/api/v1/compositions/missing/performances").status_code == 404


def test_performance_detail_serialization(api):
    client, _ = api
    response = client.get("/api/v1/performances/r1")
    assert response.status_code == 200
    result = response.json()
    assert result["composerName"] == "Chopin" and result["artistName"] == "Ashkenazy"
    assert result["albumName"] is None
    assert result["clipStartSeconds"] == 35.2
    assert isinstance(result["clipStartSeconds"], float)
    assert result["relativeBinary"] == [-1, 1, 0, 1, -1]
    assert result["relativeValue"] == [-3.2, 2.1, 0.0, 1.4, -0.05]
    assert result["features"] == PERFORMANCE["features"]
    assert result["keywords"] == PERFORMANCE["keywords"]
    assert "performanceEmbedding" not in result
    assert client.get("/api/v1/performances/missing").status_code == 404


def test_openapi_has_five_get_routes(api):
    client, _ = api
    schema = client.get("/openapi.json").json()
    paths = schema["paths"]
    # The recommendation route has its own contract tests (test_recommendation_api.py).
    catalog_and_health = {path: value for path, value in paths.items()
                          if not path.startswith("/api/v1/users/")
                          and path != "/api/v1/compositions/{compositionID}/recommendations"}
    assert len(catalog_and_health) == 5
    assert all("get" in value for value in catalog_and_health.values())
    search = paths["/api/v1/compositions"]["get"]
    parameters = {item["name"]: item["schema"] for item in search["parameters"]}
    assert parameters["q"]["anyOf"][0]["maxLength"] == 100
    assert parameters["limit"]["minimum"] == 1
    assert parameters["limit"]["maximum"] == 100
    assert parameters["offset"]["minimum"] == 0
    assert set(search["responses"]) == {"200", "401", "403", "422", "500", "503"}
    for path in (
        "/api/v1/compositions/{compositionID}",
        "/api/v1/compositions/{compositionID}/performances",
        "/api/v1/performances/{performanceID}",
    ):
        assert set(paths[path]["get"]["responses"]) == {"200", "401", "403", "404", "422", "500", "503"}
    assert schema["components"]["schemas"]["HealthResponse"]["properties"]["status"]["const"] == "ok"
