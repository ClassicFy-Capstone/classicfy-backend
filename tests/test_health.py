from fastapi.testclient import TestClient

from classicfy_backend.main import app
from conftest import AUTH_HEADERS


def test_health_without_database(monkeypatch):
    monkeypatch.delenv("CLASSICFY_DATABASE_URL", raising=False)
    response = TestClient(app).get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_missing_database_configuration(monkeypatch, mock_auth):
    monkeypatch.delenv("CLASSICFY_DATABASE_URL", raising=False)
    response = TestClient(app, headers=AUTH_HEADERS).get("/api/v1/compositions")
    assert response.status_code == 503
    assert response.json() == {"detail": "Catalog database unavailable"}


def test_connection_failure_is_safe(monkeypatch, caplog, mock_auth):
    monkeypatch.setenv("CLASSICFY_DATABASE_URL", "postgresql://secret:password@127.0.0.1:1/none")
    response = TestClient(app, headers=AUTH_HEADERS).get("/api/v1/compositions")
    assert response.status_code == 503
    assert "secret" not in response.text + caplog.text
    assert "password" not in response.text + caplog.text


def test_malformed_database_configuration(monkeypatch, mock_auth):
    monkeypatch.setenv("CLASSICFY_DATABASE_URL", "not a PostgreSQL connection string")
    response = TestClient(app, headers=AUTH_HEADERS).get("/api/v1/compositions")
    assert response.status_code == 503
    assert response.json() == {"detail": "Catalog database unavailable"}


def test_unexpected_error_is_safe(monkeypatch, caplog, mock_auth):
    from classicfy_backend.routers.catalog import get_repository

    class BrokenRepository:
        def list_compositions(self, *_args):
            raise RuntimeError("secret SQL details")

    app.dependency_overrides[get_repository] = lambda: BrokenRepository()
    try:
        response = TestClient(app, headers=AUTH_HEADERS, raise_server_exceptions=False).get("/api/v1/compositions")
        assert response.status_code == 500
        assert response.json() == {"detail": "Internal server error"}
        assert "secret" not in response.text + caplog.text
    finally:
        app.dependency_overrides.clear()
