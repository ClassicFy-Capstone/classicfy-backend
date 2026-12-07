from pathlib import Path
from uuid import UUID

import httpx
import pytest

MIGRATIONS = Path(__file__).resolve().parents[1] / "supabase" / "migrations"


def later_migrations() -> list[str]:
    """SQL of every migration after the initial schema, in file order (SQL fixtures only)."""
    return [path.read_text() for path in sorted(MIGRATIONS.glob("*.sql"))
            if path.name != "20261126000000_initial_schema.sql"]


USER_A = UUID("550e8400-e29b-41d4-a716-446655440000")
USER_B = UUID("550e8400-e29b-41d4-a716-446655440001")
AUTH_HEADERS = {"Authorization": "Bearer test-user-a"}


@pytest.fixture
def mock_auth(monkeypatch):
    """Simulate Auth server decisions; this does NOT verify JWT cryptography."""
    monkeypatch.setenv("CLASSICFY_SUPABASE_URL", "https://auth.example.test")
    monkeypatch.setenv("CLASSICFY_SUPABASE_PUBLISHABLE_KEY", "sb_publishable_test_only")
    state = {"requests": [], "handler": None}

    def handle(request):
        state["requests"].append(request)
        if state["handler"]:
            return state["handler"](request)
        token = request.headers["Authorization"]
        user_id = USER_B if token == "Bearer test-user-b" else USER_A
        return httpx.Response(200, json={
            "id": str(user_id), "is_anonymous": False, "email": "private@example.test",
            "user_metadata": {"private": "never expose"},
        })

    # Keep the production client factory, timeout, redirect and proxy settings.
    # Only replace outbound transport I/O; TestClient uses its own ASGI transport.
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda _transport, request: handle(request))
    return state
