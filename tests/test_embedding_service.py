"""AI client classification and service flow with a mocked AI transport and fake repository."""

import asyncio
import json

import httpx
import pytest

from ai_helpers import like, snapshot, valid_response, wait_idle
from classicfy_backend.config import Settings
from classicfy_backend.db import DatabaseQueryError, DatabaseUnavailable
from classicfy_backend.repositories.embeddings import SaveOutcome, SnapshotDataError
from classicfy_backend.repositories.likes import ProfileNotFound
from classicfy_backend.services.ai_client import (
    AIClient, PermanentEmbeddingError, TransientEmbeddingError, build_http_client,
)
from classicfy_backend.services.embedding_scheduler import EmbeddingScheduler
from classicfy_backend.services.embedding_service import EmbeddingService, build_scheduler
from conftest import USER_A


def make_client(handler):
    http = httpx.AsyncClient(base_url="http://ai.test", transport=httpx.MockTransport(handler))
    return AIClient(http), http


def call(handler, payload=None):
    async def main():
        client, http = make_client(handler)
        try:
            return await client.calculate(payload or {"a": 1})
        finally:
            await http.aclose()
    return asyncio.run(main())


def test_client_posts_json_to_the_contract_endpoint():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"ok": True})
    assert call(handler, {"requestVersion": 3}) == {"ok": True}
    request = seen[0]
    assert request.method == "POST" and request.url.path == "/user-embeddings/calculate"
    assert request.headers["content-type"] == "application/json"
    assert json.loads(request.content) == {"requestVersion": 3}
    assert "authorization" not in request.headers


@pytest.mark.parametrize("failure", [
    httpx.ConnectError("boom"), httpx.ConnectTimeout("t"), httpx.ReadTimeout("t"),
    httpx.RemoteProtocolError("p"),
])
def test_network_failures_are_transient(failure):
    def handler(_request):
        raise failure
    with pytest.raises(TransientEmbeddingError):
        call(handler)


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_overload_and_server_errors_are_transient(status):
    with pytest.raises(TransientEmbeddingError):
        call(lambda _r: httpx.Response(status, text="secret body"))


@pytest.mark.parametrize("status", [400, 401, 404, 422, 302])
def test_client_errors_are_permanent_and_do_not_leak_bodies(status):
    with pytest.raises(PermanentEmbeddingError) as raised:
        call(lambda _r: httpx.Response(status, text="secret body"))
    assert "secret" not in str(raised.value)


def test_non_json_success_is_permanent():
    with pytest.raises(PermanentEmbeddingError):
        call(lambda _r: httpx.Response(200, text="<html>"))


def test_http_client_uses_configured_timeouts_and_base_url():
    http = build_http_client(Settings(ai_server_url="http://ai.test", ai_connect_timeout_seconds=1.5,
                                      ai_read_timeout_seconds=7))
    assert http.timeout.connect == 1.5 and http.timeout.read == 7
    assert str(http.base_url).startswith("http://ai.test")
    asyncio.run(http.aclose())


def test_build_scheduler_is_disabled_without_ai_url():
    assert build_scheduler(Settings(ai_server_url=None)) is None
    assert build_scheduler(Settings(ai_server_url="  ")) is None
    assert build_scheduler(Settings(ai_server_url="http://ai.test")) is not None


class FakeRepository:
    def __init__(self, snapshots):
        self.snapshots = list(snapshots)
        self.loads = 0
        self.saved = []
        self.load_error = None
        self.save_error = None
        self.save_outcome = None

    def load_snapshot(self, user_id):
        self.loads += 1
        if self.load_error:
            raise self.load_error
        return self.snapshots[min(self.loads, len(self.snapshots)) - 1]

    def save_results(self, snap, results, era_keywords=None):
        self.era_keywords = era_keywords
        if self.save_error:
            raise self.save_error
        outcome = self.save_outcome or SaveOutcome(True, snap.version)
        if outcome.stored:
            self.saved.append((snap.version, [r.era_group for r in results]))
        return outcome


def process(repository, handler):
    async def main():
        client, http = make_client(handler)
        try:
            return await EmbeddingService(repository, client).process(USER_A)
        finally:
            await http.aclose()
    return asyncio.run(main())


SNAP = snapshot(ab=("baroque",), likes=[like("p1", "c1", "romantic_impressionist")])


def ok_handler(snap=SNAP):
    return lambda _r: httpx.Response(200, json=valid_response(snap))


def test_successful_pass_validates_then_saves_every_era():
    repository = FakeRepository([SNAP])
    outcome = process(repository, ok_handler())
    assert (outcome.status, outcome.version) == ("stored", 11)
    assert repository.saved == [(11, ["baroque", "romantic_impressionist"])]


def test_empty_snapshot_skips_the_ai_call():
    calls = []
    repository = FakeRepository([snapshot(version=4)])
    outcome = process(repository, lambda r: calls.append(r) or httpx.Response(500))
    assert (outcome.status, outcome.version) == ("empty", 4) and calls == [] and repository.saved == []


def test_stale_save_is_reported_not_stored():
    repository = FakeRepository([SNAP])
    repository.save_outcome = SaveOutcome(False, 12)
    outcome = process(repository, ok_handler())
    assert (outcome.status, outcome.version) == ("stale", 12) and repository.saved == []


def test_invalid_ai_response_is_permanent_and_never_saved():
    repository = FakeRepository([SNAP])
    bad = valid_response(SNAP, requestVersion=999)
    with pytest.raises(PermanentEmbeddingError):
        process(repository, lambda _r: httpx.Response(200, json=bad))
    assert repository.saved == []


def test_ai_422_is_permanent_and_ai_500_is_transient_through_the_service():
    repository = FakeRepository([SNAP])
    with pytest.raises(PermanentEmbeddingError):
        process(repository, lambda _r: httpx.Response(422))
    with pytest.raises(TransientEmbeddingError):
        process(repository, lambda _r: httpx.Response(500))
    assert repository.saved == []


@pytest.mark.parametrize("error,expected", [
    (DatabaseUnavailable(), TransientEmbeddingError),
    (DatabaseQueryError(), TransientEmbeddingError),
    (SnapshotDataError(), PermanentEmbeddingError),
])
def test_snapshot_errors_are_classified_and_skip_the_ai_call(error, expected):
    calls = []
    repository = FakeRepository([SNAP])
    repository.load_error = error
    with pytest.raises(expected):
        process(repository, lambda r: calls.append(r) or httpx.Response(200))
    assert calls == []


def test_save_errors_are_transient_and_missing_profile_is_gone():
    repository = FakeRepository([SNAP])
    repository.save_error = DatabaseUnavailable()
    with pytest.raises(TransientEmbeddingError):
        process(repository, ok_handler())
    repository.save_error = ProfileNotFound()
    assert process(repository, ok_handler()).status == "gone"
    repository.load_error = ProfileNotFound()
    assert process(repository, ok_handler()).status == "gone"


def test_invalid_stored_vector_is_never_sent_to_ai():
    bad = like("p1", "c1", "baroque")
    object.__setattr__(bad, "embedding", [2.0] * 64)
    calls = []
    with pytest.raises(PermanentEmbeddingError):
        process(FakeRepository([snapshot(likes=[bad])]), lambda r: calls.append(r) or httpx.Response(200))
    assert calls == []


def test_retry_reads_a_fresh_snapshot_and_sends_the_newer_version():
    first, second = snapshot(likes=[like("p1", "c1", "baroque")], version=1), \
        snapshot(likes=[like("p1", "c1", "baroque"), like("p2", "c2", "baroque", 1)], version=2)
    repository = FakeRepository([first, second])
    sent = []

    def handler(request):
        body = json.loads(request.content)
        sent.append(body["requestVersion"])
        if len(sent) == 1:
            raise httpx.ConnectError("down")
        return httpx.Response(200, json=valid_response(second))

    async def main():
        client, http = make_client(handler)
        scheduler = EmbeddingScheduler(
            Settings(ai_debounce_seconds=0.01, ai_retry_delays_seconds=(0.0,), ai_max_retries=2),
            EmbeddingService(repository, client), http)
        await scheduler.start()
        scheduler.notify(USER_A, 1)
        await wait_idle(scheduler)
        await scheduler.stop()
        return scheduler, http
    scheduler, http = asyncio.run(main())
    diagnostics = (sent, repository.loads, repository.saved, scheduler.states)
    assert sent == [1, 2] and repository.loads == 2 and repository.saved == [(2, ["baroque"])], diagnostics
    assert scheduler.status(USER_A).done_version == 2
    assert http.is_closed  # HTTP client released on scheduler shutdown


def test_exhausted_retries_leave_storage_untouched():
    repository = FakeRepository([SNAP])
    calls = []

    def handler(_request):
        calls.append(1)
        return httpx.Response(500)

    async def main():
        client, http = make_client(handler)
        scheduler = EmbeddingScheduler(
            Settings(ai_debounce_seconds=0.01, ai_retry_delays_seconds=(0.0, 0.0), ai_max_retries=2),
            EmbeddingService(repository, client), http)
        await scheduler.start()
        scheduler.notify(USER_A, 11)
        await wait_idle(scheduler)
        await scheduler.stop()
        return scheduler
    scheduler = asyncio.run(main())
    assert len(calls) == 3 and repository.saved == [] and scheduler.status(USER_A).failed_version == 11, scheduler.states
