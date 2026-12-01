"""Pure AI request/response contract checks."""

import copy
import json
import math
from datetime import datetime

import pytest

from ai_helpers import like, snapshot, unit, valid_response
from classicfy_backend.schemas.ai import (
    ContractError, build_request, validate_embedding, validate_response,
)


def test_request_shape_has_only_contract_fields_and_numeric_vectors():
    snap = snapshot(ab=("baroque",), likes=[like("p1", "c1", "romantic_impressionist", 3)])
    body = build_request(snap)
    assert set(body) == {"userID", "requestVersion", "abProfiles", "likes"}
    assert body["userID"] == str(snap.user_id) and body["requestVersion"] == 11
    assert body["abProfiles"] == [{"eraGroup": "baroque", "embedding": unit(0)}]
    entry = body["likes"][0]
    assert set(entry) == {"performanceID", "compositionID", "eraGroup", "performanceEmbedding", "createdAt"}
    assert entry["createdAt"] == "2026-11-26T12:00:00+09:00"
    assert datetime.fromisoformat(entry["createdAt"]).utcoffset() is not None
    assert all(type(value) is float for value in entry["performanceEmbedding"])
    json.dumps(body, allow_nan=False)  # fully serializable, no NaN


def test_all_performances_of_one_composition_are_sent_and_empty_ab_is_allowed():
    snap = snapshot(likes=[like("p1", "c1", "baroque"), like("p2", "c1", "baroque", 1)])
    body = build_request(snap)
    assert sorted(item["performanceID"] for item in body["likes"]) == ["p1", "p2"]
    assert body["abProfiles"] == []


def test_request_rejects_duplicates_naive_time_and_bad_vectors():
    with pytest.raises(ContractError):
        build_request(snapshot(likes=[like("p1", "c1", "baroque"), like("p1", "c1", "baroque")]))
    with pytest.raises(ContractError):
        build_request(snapshot(likes=[like("p1", "c1", "baroque", created=datetime(2026, 1, 1))]))
    bad = like("p1", "c1", "baroque")
    object.__setattr__(bad, "embedding", [1.0] * 64)
    with pytest.raises(ContractError):
        build_request(snapshot(likes=[bad]))


@pytest.mark.parametrize("value", [
    None, "x", [], [1.0] * 63, [1.0] * 65, [0.0] * 64, [1.01] + [0.0] * 63, [0.99] + [0.0] * 63,
    [True] + [0.0] * 63, ["1"] + [0.0] * 63, [None] + [0.0] * 63,
    [math.nan] + [0.0] * 63, [math.inf] + [0.0] * 63, [-math.inf] + [0.0] * 63,
    {"a": 1},
])
def test_embedding_rejected(value):
    with pytest.raises(ContractError):
        validate_embedding(value)


def test_embedding_accepts_ints_and_norm_within_tolerance():
    assert validate_embedding([1] + [0] * 63)[0] == 1.0
    validate_embedding([1.0009] + [0.0] * 63)
    validate_embedding([0.9991] + [0.0] * 63)


SNAP = snapshot(ab=("baroque",), likes=[like("p1", "c1", "romantic_impressionist"),
                                         like("p2", "c1", "romantic_impressionist", 1)])


def test_valid_response_is_accepted_in_any_order():
    body = valid_response(SNAP)
    assert [item.era_group for item in validate_response(SNAP, body)] == ["baroque", "romantic_impressionist"]
    body["eraEmbeddings"].reverse()
    results = validate_response(SNAP, body)
    assert [item.era_group for item in results] == ["baroque", "romantic_impressionist"]
    romantic = results[1]
    assert (romantic.like_count, romantic.work_count, romantic.ab_weight) == (2, 1, 0.0)


@pytest.mark.parametrize("mutate", [
    lambda b: b.update(userID="not-a-uuid"),
    lambda b: b.update(userID="550e8400-e29b-41d4-a716-446655440001"),
    lambda b: b.update(userID=None),
    lambda b: b.update(requestVersion=12),
    lambda b: b.update(requestVersion="11"),
    lambda b: b.update(requestVersion=11.0),
    lambda b: b.update(requestVersion=None),
    lambda b: b.pop("requestVersion"),
    lambda b: b.update(computedAt="2026-12-01T01:00:00"),
    lambda b: b.update(computedAt="2026-12-01T10:00:00+09:00"),
    lambda b: b.update(computedAt="yesterday"),
    lambda b: b.update(computedAt=20261201),
    lambda b: b.pop("computedAt"),
    lambda b: b.update(eraEmbeddings="none"),
    lambda b: b["eraEmbeddings"].pop(),  # missing era
    lambda b: b["eraEmbeddings"].append(copy.deepcopy(b["eraEmbeddings"][0])),  # duplicate
    lambda b: b["eraEmbeddings"].append({**b["eraEmbeddings"][0], "eraGroup": "classical_transition"}),
    lambda b: b["eraEmbeddings"].append({**b["eraEmbeddings"][0], "eraGroup": "jazz"}),
    lambda b: b["eraEmbeddings"][0].update(embedding=[1.0] * 64),
    lambda b: b["eraEmbeddings"][0].update(embedding=unit()[:63]),
    lambda b: b["eraEmbeddings"][0].update(embedding=[True] + [0.0] * 63),
    lambda b: b["eraEmbeddings"][0].update(embedding=["1"] + [0.0] * 63),
    lambda b: b["eraEmbeddings"][0].update(embedding=None),
    lambda b: b["eraEmbeddings"][0].update(embedding=[math.nan] + [0.0] * 63),
    lambda b: b["eraEmbeddings"][0].update(embedding=[0.0] * 64),
    lambda b: b["eraEmbeddings"][0].update(likeCount=5),
    lambda b: b["eraEmbeddings"][0].update(workCount=True),
    lambda b: b["eraEmbeddings"][1].update(workCount=2),
    lambda b: b["eraEmbeddings"][0].update(abWeight=0.3),
    lambda b: b["eraEmbeddings"][0].update(abWeight="1.0"),
    lambda b: b["eraEmbeddings"][0].update(abWeight=True),
    lambda b: b["eraEmbeddings"][0].update(abWeight=math.nan),
    lambda b: b["eraEmbeddings"][1].update(abWeight=0.3),
    lambda b: b["eraEmbeddings"][0].pop("abWeight"),
])
def test_invalid_responses_rejected(mutate):
    body = valid_response(SNAP)
    mutate(body)
    with pytest.raises(ContractError):
        validate_response(SNAP, body)


def test_boolean_version_is_not_accepted_as_integer():
    snap = snapshot(ab=("baroque",), version=1)
    with pytest.raises(ContractError):
        validate_response(snap, valid_response(snap, requestVersion=True))


def test_non_object_response_rejected():
    for body in (None, [], "x"):
        with pytest.raises(ContractError):
            validate_response(SNAP, body)


@pytest.mark.parametrize("ab,likes,expected", [
    (("baroque",), [], {"baroque": (0, 0, 1.0)}),
    (("baroque",), [("p1", "c1")], {"baroque": (1, 1, 0.3)}),
    (("baroque",), [("p1", "c1"), ("p2", "c1")], {"baroque": (2, 1, 0.3)}),  # same work, two performances
    (("baroque",), [("p1", "c1"), ("p2", "c2")], {"baroque": (2, 2, 0.0)}),
    ((), [("p1", "c1")], {"baroque": (1, 1, 0.0)}),  # A/B incomplete: like-only era
    ((), [("p1", "c1"), ("p2", "c2"), ("p3", "c3")], {"baroque": (3, 3, 0.0)}),
])
def test_ab_weight_rules(ab, likes, expected):
    snap = snapshot(ab=ab, likes=[like(pid, comp, "baroque", index) for index, (pid, comp) in enumerate(likes)])
    results = validate_response(snap, valid_response(snap))
    assert {r.era_group: (r.like_count, r.work_count, r.ab_weight) for r in results} == expected


def test_target_eras_are_union_of_ab_and_likes_and_empty_has_no_target():
    snap = snapshot(ab=("baroque",), likes=[like("p1", "c1", "classical_transition")])
    assert snap.target_eras == {"baroque", "classical_transition"}
    assert snapshot().is_empty
    results = validate_response(snap, valid_response(snap))
    assert {r.era_group for r in results} == {"baroque", "classical_transition"}
