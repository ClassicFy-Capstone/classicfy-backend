import copy

import pytest
from fastapi.testclient import TestClient

from classicfy_backend.main import app
from classicfy_backend.routers.users import get_repository
from conftest import AUTH_HEADERS, USER_A, USER_B


class Profiles:
    def __init__(self):
        self.rows = {}

    def initialize(self, user_id):
        return self.rows.setdefault(user_id, {
            "userID": user_id, "nickname": None, "isEraColdStart": [0, 0, 0],
            "eraKeyword": None, "requestVersion": 0,
        })

    def get(self, user_id):
        return self.rows.get(user_id)

    def update_nickname(self, user_id, nickname):
        row = self.get(user_id)
        if row:
            row["nickname"] = nickname
        return row


@pytest.fixture
def profiles(mock_auth):
    repository = Profiles()
    app.dependency_overrides[get_repository] = lambda: repository
    try:
        yield TestClient(app, headers=AUTH_HEADERS), repository
    finally:
        app.dependency_overrides.clear()


def test_profile_lifecycle(profiles):
    client, repository = profiles
    assert client.get("/api/v1/users/me").status_code == 404
    assert client.patch("/api/v1/users/me", json={"nickname": "Name"}).status_code == 404
    assert repository.rows == {}
    response = client.post("/api/v1/users/me/initialize")
    expected = {"userID": str(USER_A), "nickname": None, "isEraColdStart": [0, 0, 0], "eraKeyword": None}
    assert response.status_code == 200 and response.json() == expected
    assert client.get("/api/v1/users/me").json() == expected
    row = repository.rows[USER_A]
    row.update(nickname="Existing", isEraColdStart=[1, 0, 1], eraKeyword=[["a"], ["b"], ["c"]], requestVersion=42)
    original = copy.deepcopy(row)
    assert client.post("/api/v1/users/me/initialize").json()["nickname"] == "Existing"
    assert row == original


@pytest.mark.parametrize("nickname,expected", [
    (" Classic Lover ", "Classic Lover"), ("  클래식 애호가 \t", "클래식 애호가"),
    ("a" * 30, "a" * 30), ("🎹", "🎹"), ("\u2003가\u2003", "가"),
])
def test_nickname_update(profiles, nickname, expected):
    client, repository = profiles
    client.post("/api/v1/users/me/initialize")
    repository.rows[USER_A]["requestVersion"] = 7
    response = client.patch("/api/v1/users/me", json={"nickname": nickname})
    assert response.status_code == 200
    assert response.json()["nickname"] == expected
    assert set(response.json()) == {"userID", "nickname", "isEraColdStart", "eraKeyword"}
    assert repository.rows[USER_A]["requestVersion"] == 7


@pytest.mark.parametrize("body", [
    {}, {"nickname": None}, {"nickname": ""}, {"nickname": " \t\n"},
    {"nickname": "a" * 31}, {"nickname": 123}, {"nickname": ["name"]},
    {"nickname": "A\x00B"},
] + [{"nickname": "Name", field: "sensitive-value"} for field in (
    "userID", "isEraColdStart", "eraKeyword", "requestVersion", "embedding", "abInitialEmbedding", "accessToken",
)])
def test_invalid_profile_updates(profiles, body):
    client, repository = profiles
    client.post("/api/v1/users/me/initialize")
    before = copy.deepcopy(repository.rows)
    response = client.patch("/api/v1/users/me", json=body)
    assert response.status_code == 422
    assert repository.rows == before
    assert "sensitive-value" not in response.text


def test_cannot_select_another_user(profiles):
    client, repository = profiles
    client.post("/api/v1/users/me/initialize")
    b_headers = {"Authorization": "Bearer test-user-b"}
    b = client.post("/api/v1/users/me/initialize", headers=b_headers)
    assert b.json()["userID"] == str(USER_B)
    before_b = copy.deepcopy(repository.rows[USER_B])
    assert client.patch("/api/v1/users/me", json={"nickname": "A", "userID": str(USER_B)}).status_code == 422
    assert client.patch("/api/v1/users/me", json={"nickname": "A"}, params={"userID": str(USER_B)}).json()["userID"] == str(USER_A)
    assert client.get("/api/v1/users/me", params={"userID": str(USER_B)}).json()["userID"] == str(USER_A)
    assert client.post("/api/v1/users/me/initialize", json={"userID": str(USER_B)}).json()["userID"] == str(USER_A)
    assert client.get(f"/api/v1/users/{USER_B}").status_code == 404
    assert repository.rows[USER_B] == before_b
