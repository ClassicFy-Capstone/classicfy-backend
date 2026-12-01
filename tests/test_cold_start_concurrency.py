"""Concurrent HTTP requests through the real Router, Repository, scheduler and isolated database.

The AI is a MockTransport. Success conditions never fix the order of requests or the number
of AI calls (debounce and timing decide it); they check committed state, versions, notifies and
the final AI snapshot. Repository-level races are covered in test_cold_start_sql.py.
"""

import psycopg
import pytest
from psycopg.rows import dict_row

from ai_helpers import unit
from conftest import USER_A, USER_B
from test_cold_start_integration import LIKES, BASE, held_debounce, select, settled, system  # noqa: F401
from test_cold_start_sql import (  # noqa: F401  (fixtures and helpers)
    ERAS, PERFORMANCE_VECTORS, cold_sql, option_id, profile_row, run_all, stored_rows,
)
from test_embedding_sql import wait_for
from test_users_sql import profile_database  # noqa: F401


def spy_notifies(scheduler, monkeypatch):
    """Record every real notify (the scheduler itself still runs)."""
    calls, original = [], scheduler.notify

    def notify(user_id, version):
        calls.append((user_id, version))
        original(user_id, version)
    monkeypatch.setattr(scheduler, "notify", notify)
    return calls


def finished(scheduler, user, final_version):
    state = scheduler.status(user)
    return state is not None and state.task is None and state.done_version == final_version


def likes_of(url, user=USER_A):
    with psycopg.connect(url, row_factory=dict_row) as connection:
        return [row["performanceID"] for row in connection.execute(
            'SELECT "performanceID" FROM public.user_like WHERE "userID" = %s ORDER BY 1', (user,)).fetchall()]


def test_same_era_http_submissions_complete_once_and_the_first_vector_stays(system, monkeypatch):
    client, url, ai, _repository, scheduler = system
    notifies = spy_notifies(scheduler, monkeypatch)
    start = profile_row(url)["requestVersion"]
    labels = ["A", "B", "A", "B", "B", "A", "A", "B"]
    # The scheduler's quiet period is held open while the committed state is read, so no AI
    # result can replace the provisional current embedding before it is checked.
    with held_debounce(scheduler, monkeypatch) as gate:
        results = run_all([lambda label=label: (label, select(client, performance_id=option_id("baroque", label)))
                           for label in labels])
        assert all(isinstance(result, tuple) for result in results), results
        created = [label for label, response in results if response.status_code == 201]
        repeated = [response for _label, response in results if response.status_code == 200]
        assert len(created) == 1 and len(repeated) == len(labels) - 1
        assert all(response.json() == {"eraGroup": "baroque", "isCompleted": True, "changed": False}
                   for response in repeated)
        winner = PERFORMANCE_VECTORS[option_id("baroque", created[0])]

        rows = stored_rows(url)
        assert list(rows) == ["baroque"]
        assert rows["baroque"]["ab"] == rows["baroque"]["embedding"] == winner
        assert profile_row(url)["isEraColdStart"] == [1, 0, 0]
        assert profile_row(url)["requestVersion"] == start + 1
        assert notifies == [(USER_A, start + 1)]
        assert likes_of(url) == []
        assert wait_for(lambda: getattr(scheduler.status(USER_A), "latest_version", None) == start + 1)
        assert ai.requests == []
        gate.set()

    assert wait_for(lambda: finished(scheduler, USER_A, start + 1))
    assert wait_for(lambda: stored_rows(url)["baroque"]["embedding"] == unit(30))
    assert stored_rows(url)["baroque"]["ab"] == winner  # the AI result never replaces the initial vector
    assert ai.requests and all(request["requestVersion"] == start + 1 for request in ai.requests)
    assert all(request["abProfiles"] == [{"eraGroup": "baroque", "embedding": winner}] and request["likes"] == []
               for request in ai.requests)
    assert profile_row(url)["requestVersion"] == start + 1


@pytest.mark.parametrize("eras", [("baroque", "romantic_impressionist"), ERAS])
def test_different_era_http_submissions_all_complete_and_the_final_snapshot_has_them_all(system, monkeypatch, eras):
    client, url, ai, repository, scheduler = system
    repository.submit_selection(USER_B, "classical_transition", option_id("classical_transition", "B"))
    with psycopg.connect(url) as connection:
        connection.execute('UPDATE public.user_profile SET "eraKeyword" = %s WHERE "userID" = %s',
                           ([["k"], [None]], USER_A))
    other_before = (profile_row(url, USER_B), stored_rows(url, USER_B))
    keyword_before = profile_row(url)["eraKeyword"]
    notifies = spy_notifies(scheduler, monkeypatch)
    start = profile_row(url)["requestVersion"]
    chosen = {era: option_id(era, "A" if index % 2 == 0 else "B") for index, era in enumerate(eras)}

    responses = run_all([lambda era=era: select(client, era, chosen[era]) for era in eras])
    assert all(response.status_code == 201 and response.json()["changed"] is True for response in responses), responses
    final = start + len(eras)
    profile = profile_row(url)
    assert profile["isEraColdStart"] == [1 if era in eras else 0 for era in ERAS]
    assert profile["requestVersion"] == final and profile["eraKeyword"] == keyword_before
    assert sorted(version for _user, version in notifies) == list(range(start + 1, final + 1))
    assert {user for user, _version in notifies} == {USER_A}
    rows = stored_rows(url)
    assert set(rows) == set(eras)
    assert all(rows[era]["ab"] == PERFORMANCE_VECTORS[chosen[era]] for era in eras)
    assert likes_of(url) == []

    assert wait_for(lambda: finished(scheduler, USER_A, final))
    rows = stored_rows(url)
    assert all(rows[era]["embedding"] == unit(30) and rows[era]["ab"] == PERFORMANCE_VECTORS[chosen[era]]
               for era in eras)
    last = ai.requests[-1]  # the newest snapshot carries every completed era's fixed initial vector
    assert last["requestVersion"] == final
    assert {item["eraGroup"]: item["embedding"] for item in last["abProfiles"]} == {
        era: PERFORMANCE_VECTORS[chosen[era]] for era in eras}
    for request in ai.requests:  # no request ever carried a wrong or invented initial vector
        assert {item["eraGroup"]: item["embedding"] for item in request["abProfiles"]}.items() <= {
            era: PERFORMANCE_VECTORS[chosen[era]] for era in eras}.items()
        assert request["requestVersion"] <= final and request["likes"] == []
    assert profile_row(url)["requestVersion"] == final  # saving results never moves the version
    assert (profile_row(url, USER_B), stored_rows(url, USER_B)) == other_before
    assert all(request["userID"] == str(USER_A) for request in ai.requests)


@pytest.mark.parametrize("attempt", range(3))
def test_cold_start_and_like_race_leaves_a_state_that_matches_what_was_committed(system, monkeypatch, attempt):
    client, url, ai, _repository, scheduler = system
    notifies = spy_notifies(scheduler, monkeypatch)
    start = profile_row(url)["requestVersion"]
    vector = PERFORMANCE_VECTORS[option_id("baroque", "A")]

    cold, like = run_all([
        lambda: select(client, performance_id=option_id("baroque", "A")),
        lambda: client.put(f"{LIKES}/other-0-1"),
    ])
    assert like.status_code == 201 and like.json()["changed"] is True
    assert cold.status_code in (201, 409)
    assert likes_of(url) == ["other-0-1"]

    if cold.status_code == 201:
        # Completed first: the like is an ordinary like of a completed era.
        final = start + 2
        assert sorted(version for _user, version in notifies) == [start + 1, start + 2]
        assert profile_row(url)["isEraColdStart"] == [1, 0, 0]
        assert stored_rows(url)["baroque"]["ab"] == vector
        assert wait_for(lambda: finished(scheduler, USER_A, final))
        last = ai.requests[-1]
        assert last["requestVersion"] == final
        assert last["abProfiles"] == [{"eraGroup": "baroque", "embedding": vector}]
        assert [item["performanceID"] for item in last["likes"]] == ["other-0-1"]
        assert wait_for(lambda: stored_rows(url)["baroque"]["embedding"] == unit(31))
        assert stored_rows(url)["baroque"]["ab"] == vector
    else:
        # The like committed first: the rejected request changed nothing and notified nothing.
        final = start + 1
        assert cold.json() == {"detail": "personalization exists"}
        assert notifies == [(USER_A, final)]
        assert profile_row(url)["isEraColdStart"] == [0, 0, 0]
        assert wait_for(lambda: finished(scheduler, USER_A, final))
        assert all(request["abProfiles"] == [] for request in ai.requests)
        assert wait_for(lambda: stored_rows(url).get("baroque", {}).get("embedding") == unit(31))
        assert stored_rows(url)["baroque"]["ab"] is None
    assert profile_row(url)["requestVersion"] == final
    assert all(request["requestVersion"] <= final for request in ai.requests)
