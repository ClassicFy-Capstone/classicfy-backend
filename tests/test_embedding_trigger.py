"""Router -> scheduler trigger rules (after commit, real changes only)."""

from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from classicfy_backend import main
from classicfy_backend.main import app
from classicfy_backend.repositories.likes import PerformanceNotFound
from classicfy_backend.routers.likes import get_repository
from classicfy_backend.schemas.likes import LikeListResponse, LikeMutationResponse
from conftest import AUTH_HEADERS, USER_A

BASE = "/api/v1/users/me/likes"
NOW = datetime(2026, 11, 30, 3, tzinfo=timezone.utc)


class SpyScheduler:
    def __init__(self):
        self.events = []
        self.started = self.stopped = False
        self.error = None

    async def start(self):
        self.started = True

    async def stop(self):
        self.stopped = True

    def notify(self, user_id, version):
        if self.error:
            raise self.error
        self.events.append((user_id, version))


class VersionedLikes:
    """Fake repository mimicking the real contract: version only for committed changes."""

    def __init__(self):
        self.rows = set()
        self.version = 0
        self.failure = None

    def put(self, user_id, performance_id):
        if self.failure:
            raise self.failure
        changed = performance_id not in self.rows
        result = LikeMutationResponse(performanceID=performance_id, isLiked=True, changed=changed, createdAt=NOW)
        if changed:
            self.rows.add(performance_id)
            self.version += 1
            result._request_version = self.version
        return result

    def delete(self, user_id, performance_id):
        if self.failure:
            raise self.failure
        changed = performance_id in self.rows
        result = LikeMutationResponse(performanceID=performance_id, isLiked=False, changed=changed, createdAt=None)
        if changed:
            self.rows.discard(performance_id)
            self.version += 1
            result._request_version = self.version
        return result

    def list(self, user_id):
        return LikeListResponse(items=[], total=0)


@pytest.fixture
def trigger(mock_auth, monkeypatch):
    spy, repository = SpyScheduler(), VersionedLikes()
    monkeypatch.setattr(main, "build_scheduler", lambda _settings: spy)
    app.dependency_overrides[get_repository] = lambda: repository
    try:
        with TestClient(app, headers=AUTH_HEADERS) as client:
            assert spy.started and app.state.embedding_scheduler is spy
            yield client, spy, repository
    finally:
        app.dependency_overrides.pop(get_repository, None)
    assert spy.stopped and app.state.embedding_scheduler is None


def test_real_put_and_delete_notify_once_each_with_committed_version(trigger):
    client, spy, _ = trigger
    assert client.put(BASE + "/r1").status_code == 201
    assert client.delete(BASE + "/r1").status_code == 200
    assert spy.events == [(USER_A, 1), (USER_A, 2)]


def test_duplicate_put_delete_get_and_failures_never_notify(trigger):
    client, spy, repository = trigger
    client.put(BASE + "/r1")
    spy.events.clear()
    assert client.put(BASE + "/r1").status_code == 200       # duplicate PUT
    assert client.delete(BASE + "/r2").json()["changed"] is False  # DELETE of a missing like
    assert client.get(BASE).status_code == 200
    repository.failure = PerformanceNotFound()
    assert client.put(BASE + "/missing").status_code == 404
    assert client.delete(BASE + "/missing").status_code == 404
    assert spy.events == []


def test_unauthenticated_request_never_notifies(trigger):
    client, spy, _ = trigger
    assert client.put(BASE + "/r1", headers={"Authorization": ""}).status_code == 401
    assert spy.events == []


def test_scheduling_failure_does_not_change_the_committed_response(trigger):
    client, spy, repository = trigger
    spy.error = RuntimeError("scheduler broken")
    response = client.put(BASE + "/r1")
    assert response.status_code == 201
    assert response.json() == {"performanceID": "r1", "isLiked": True, "changed": True,
                               "createdAt": "2026-11-30T03:00:00Z"}
    assert "r1" in repository.rows


def test_public_response_never_exposes_the_internal_version(trigger):
    client, _spy, _ = trigger
    body = client.put(BASE + "/r1").json()
    assert set(body) == {"performanceID", "isLiked", "changed", "createdAt"}


def test_app_without_ai_server_has_no_scheduler_and_likes_still_work(mock_auth, monkeypatch):
    monkeypatch.delenv("CLASSICFY_AI_SERVER_URL", raising=False)
    repository = VersionedLikes()
    app.dependency_overrides[get_repository] = lambda: repository
    try:
        with TestClient(app, headers=AUTH_HEADERS) as client:
            assert app.state.embedding_scheduler is None
            assert client.put(BASE + "/r1").status_code == 201
    finally:
        app.dependency_overrides.pop(get_repository, None)


def test_lifespan_builds_the_scheduler_and_shutdown_stops_it_and_closes_http(mock_auth, monkeypatch):
    import httpx
    from classicfy_backend.config import Settings
    from classicfy_backend.services.embedding_service import build_scheduler
    created = []

    def build(_settings):
        scheduler = build_scheduler(Settings(ai_server_url="http://ai.test", ai_debounce_seconds=60),
                                    transport=httpx.MockTransport(lambda _r: httpx.Response(500)))
        created.append(scheduler)
        return scheduler
    monkeypatch.setattr(main, "build_scheduler", build)
    repository = VersionedLikes()
    app.dependency_overrides[get_repository] = lambda: repository
    try:
        with TestClient(app, headers=AUTH_HEADERS) as client:
            scheduler = created[0]
            assert scheduler.loop is not None and not scheduler.closing
            assert client.put(BASE + "/r1").status_code == 201
            deadline = __import__("time").monotonic() + 5
            while scheduler.status(USER_A) is None and __import__("time").monotonic() < deadline:
                __import__("time").sleep(0.01)
            assert scheduler.status(USER_A).task is not None   # pending long debounce
        assert scheduler.closing and scheduler.http.is_closed
        assert scheduler.status(USER_A).task is None and app.state.embedding_scheduler is None
    finally:
        app.dependency_overrides.pop(get_repository, None)
