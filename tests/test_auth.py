import logging

import httpx
import pytest
from fastapi.testclient import TestClient

from classicfy_backend.auth import AUTH_TIMEOUT, create_auth_client
from classicfy_backend.main import app
from classicfy_backend.routers.catalog import get_repository
from conftest import AUTH_HEADERS, USER_A


@pytest.fixture
def client(mock_auth):
    class Catalog:
        def list_compositions(self, *_args):
            return {"items": [], "total": 0, "limit": 20, "offset": 0}

    app.dependency_overrides[get_repository] = Catalog
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


def test_valid_token_uses_auth_server(client, mock_auth):
    assert client.get("/api/v1/compositions", headers=AUTH_HEADERS).status_code == 200
    request, = mock_auth["requests"]
    assert str(request.url) == "https://auth.example.test/auth/v1/user"
    assert request.headers["apikey"] == "sb_publishable_test_only"
    assert request.headers["Authorization"] == AUTH_HEADERS["Authorization"]
    assert request.extensions["timeout"] == {"connect": 5.0, "read": 5.0, "write": 5.0, "pool": 5.0}
    assert AUTH_TIMEOUT.connect == 5


def test_production_auth_client_security_settings(mock_auth, monkeypatch):
    # Poison proxy configuration to ensure production explicitly opts out.
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example.test:9999")
    with create_auth_client() as auth_client:
        assert auth_client.follow_redirects is False
        assert auth_client.trust_env is False
        assert auth_client.timeout.as_dict() == {
            "connect": 5.0, "read": 5.0, "write": 5.0, "pool": 5.0,
        }
    assert not mock_auth["requests"]


def test_redirect_does_not_forward_authentication(client, mock_auth):
    mock_auth["handler"] = lambda _: httpx.Response(302, headers={
        "Location": "https://redirect-target.example.test/capture",
    })
    response = client.get("/api/v1/compositions", headers=AUTH_HEADERS)
    assert response.status_code == 503
    assert response.json() == {"detail": "Authentication service unavailable"}
    request, = mock_auth["requests"]
    assert request.url.host == "auth.example.test"
    assert request.headers["Authorization"] == AUTH_HEADERS["Authorization"]
    assert request.headers["apikey"] == "sb_publishable_test_only"


@pytest.mark.parametrize("header", [None, "Basic abc", "Bearer", "Bearer ", "Bearer a b", "Bearer  abc", "Bearer abc,def"])
def test_malformed_headers(client, mock_auth, header):
    response = client.get("/api/v1/compositions", headers={} if header is None else {"Authorization": header})
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert mock_auth["requests"] == []


def test_duplicate_authorization(client, mock_auth):
    response = client.get("/api/v1/compositions", headers=[("Authorization", "Bearer a"), ("Authorization", "Bearer b")])
    assert response.status_code == 401
    assert not mock_auth["requests"]


@pytest.mark.parametrize("token,code,status", [
    ("expired", "jwt_expired", 401), ("tampered", "bad_jwt", 403),
    ("other-project", "bad_jwt", 401), ("deleted-user", "user_not_found", 403),
])
@pytest.mark.parametrize("api_version", ["initial", "2024-01-01"])
def test_auth_server_token_rejections(client, mock_auth, token, code, status, api_version):
    body = {"code": status, "error_code": code} if api_version == "initial" else {"code": code}
    mock_auth["handler"] = lambda _: httpx.Response(status, json={**body, "msg": "private upstream error"})
    response = client.get("/api/v1/compositions", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert "private" not in response.text


def test_anonymous_user(client, mock_auth):
    mock_auth["handler"] = lambda _: httpx.Response(200, json={"id": str(USER_A), "is_anonymous": True})
    assert client.get("/api/v1/compositions", headers=AUTH_HEADERS).status_code == 403


@pytest.mark.parametrize("body", [
    {}, [], None, {"id": "bad", "is_anonymous": False},
    {"id": str(USER_A)}, {"id": str(USER_A), "is_anonymous": "false"},
    {"id": 1, "is_anonymous": False}, {"id": "00000000-0000-0000-0000-000000000000", "is_anonymous": False},
])
def test_untrusted_user_response(client, mock_auth, body):
    mock_auth["handler"] = lambda _: httpx.Response(200, json=body)
    assert client.get("/api/v1/compositions", headers=AUTH_HEADERS).status_code == 503


@pytest.mark.parametrize("status,body", [
    (500, {"msg": "secret upstream"}), (429, {}), (401, {"message": "Invalid API key"}),
    (401, {"code": ["bad_jwt"]}), (403, {"code": "unexpected"}), (302, {}),
])
def test_server_errors(client, mock_auth, status, body):
    mock_auth["handler"] = lambda _: httpx.Response(status, json=body)
    response = client.get("/api/v1/compositions", headers=AUTH_HEADERS)
    assert response.status_code == 503
    assert response.json() == {"detail": "Authentication service unavailable"}


@pytest.mark.parametrize("error", [httpx.ReadTimeout, httpx.ConnectError, httpx.RemoteProtocolError])
def test_network_errors_are_safe(client, mock_auth, caplog, error):
    caplog.set_level(logging.DEBUG)
    def fail(request):
        raise error("secret token and API key", request=request)
    mock_auth["handler"] = fail
    response = client.get("/api/v1/compositions", headers=AUTH_HEADERS)
    assert response.status_code == 503
    for secret in ("secret token", "test-user-a", "sb_publishable_test_only"):
        assert secret not in response.text + caplog.text


@pytest.mark.parametrize("variable,value", [
    ("CLASSICFY_SUPABASE_URL", None), ("CLASSICFY_SUPABASE_PUBLISHABLE_KEY", None),
    ("CLASSICFY_SUPABASE_URL", "http://auth.example.test"),
    ("CLASSICFY_SUPABASE_URL", "https://auth.example.test/path"),
    ("CLASSICFY_SUPABASE_URL", "https://user:pass@auth.example.test"),
    ("CLASSICFY_SUPABASE_URL", "https://[invalid"),
    ("CLASSICFY_SUPABASE_PUBLISHABLE_KEY", "bad\nkey"),
    ("CLASSICFY_SUPABASE_PUBLISHABLE_KEY", " "),
])
def test_bad_configuration(client, mock_auth, monkeypatch, variable, value):
    if value is None:
        monkeypatch.delenv(variable, raising=False)
    else:
        monkeypatch.setenv(variable, value)
    assert client.get("/api/v1/compositions", headers=AUTH_HEADERS).status_code == 503
    assert not mock_auth["requests"]


def test_non_json_response(client, mock_auth):
    mock_auth["handler"] = lambda _: httpx.Response(200, text="secret html")
    response = client.get("/api/v1/compositions", headers=AUTH_HEADERS)
    assert response.status_code == 503 and "secret" not in response.text


def test_auth_success_and_rejections_do_not_leak(client, mock_auth, caplog):
    caplog.set_level(logging.DEBUG)
    response = client.get("/api/v1/compositions", headers=AUTH_HEADERS)
    assert response.status_code == 200
    mock_auth["handler"] = lambda _: httpx.Response(403, json={
        "code": 403, "error_code": "bad_jwt", "msg": "private upstream body",
    })
    response = client.get("/api/v1/compositions", headers=AUTH_HEADERS)
    assert response.status_code == 401
    for secret in ("test-user-a", "sb_publishable_test_only", "private upstream body", "private@example.test"):
        assert secret not in response.text + caplog.text


def test_requests_do_not_share_auth_cookies(client, mock_auth):
    def respond(request):
        assert "cookie" not in request.headers
        return httpx.Response(200, json={"id": str(USER_A), "is_anonymous": False}, headers={"Set-Cookie": "session=private"})
    mock_auth["handler"] = respond
    assert client.get("/api/v1/compositions", headers=AUTH_HEADERS).status_code == 200
    assert client.get("/api/v1/compositions", headers={"Authorization": "Bearer test-user-b"}).status_code == 200
    assert [request.headers["Authorization"] for request in mock_auth["requests"]] == ["Bearer test-user-a", "Bearer test-user-b"]


@pytest.mark.parametrize("method,path", [
    ("GET", "/api/v1/compositions"), ("GET", "/api/v1/compositions/c1"),
    ("GET", "/api/v1/compositions/c1/performances"), ("GET", "/api/v1/performances/r1"),
    ("POST", "/api/v1/users/me/initialize"), ("GET", "/api/v1/users/me"),
    ("PATCH", "/api/v1/users/me"),
])
def test_all_service_routes_require_auth(client, method, path):
    response = client.request(method, path, json={"nickname": "Name"} if method == "PATCH" else None)
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"


def test_openapi_security(client):
    schema = client.get("/openapi.json").json()
    assert schema["components"]["securitySchemes"]["HTTPBearer"]["scheme"] == "bearer"
    for path, operations in schema["paths"].items():
        for operation in operations.values():
            if path == "/health":
                assert not operation.get("security")
            else:
                assert operation["security"] == [{"HTTPBearer": []}]


def test_health_without_auth_configuration(client, monkeypatch, mock_auth):
    for name in ("CLASSICFY_DATABASE_URL", "CLASSICFY_SUPABASE_URL", "CLASSICFY_SUPABASE_PUBLISHABLE_KEY"):
        monkeypatch.delenv(name, raising=False)
    assert client.get("/health").json() == {"status": "ok"}
    assert not mock_auth["requests"]
