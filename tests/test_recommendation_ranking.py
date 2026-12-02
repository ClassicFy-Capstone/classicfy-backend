"""Pure ranking, vector validation, status and freshness logic (no DB, HTTP or scheduler)."""

import json
import math
import random

import pytest

from ai_helpers import unit
from classicfy_backend.repositories.recommendations import RecommendationData
from classicfy_backend.services.embedding_scheduler import UserStateSnapshot
from classicfy_backend.services.ranking import (
    build_recommendation, cosine_similarity, decide_freshness, rank_candidates, usable_vector,
)

ERA = "baroque"


def normalized(values):
    norm = math.sqrt(sum(value * value for value in values))
    return [value / norm for value in values]


def pair(cosine):
    """Unit vector whose true cosine with unit(0) is `cosine`."""
    vector = [0.0] * 64
    vector[0], vector[1] = cosine, math.sqrt(1 - cosine * cosine)
    return vector


def reference_cosine(left, right):
    """Independent plain-Python reference (no fsum, no clamping)."""
    return sum(a * b for a, b in zip(left, right)) / (
        math.sqrt(sum(a * a for a in left)) * math.sqrt(sum(b * b for b in right)))


def row(performance_id, vector, era=ERA, name="Artist"):
    return {"performanceID": performance_id, "artistID": "a1", "artistName": name, "albumName": None,
            "eraGroup": era, "youtubeVideoID": None, "clipStartSeconds": None, "clipEndSeconds": None,
            "fullDurationSeconds": None,
            "embedding": None if vector is None else json.dumps(vector)}


def ranking(user, candidates):
    return [(item["performanceID"], rank) for item, rank, _score in rank_candidates(user, candidates, ERA)]


# ---- cosine --------------------------------------------------------------------------
def test_identical_orthogonal_and_opposite_vectors():
    assert cosine_similarity(unit(3), unit(3)) == 1.0
    assert cosine_similarity(unit(3), unit(4)) == 0.0
    assert cosine_similarity(unit(3), [-value for value in unit(3)]) == -1.0


def test_general_vectors_match_independent_reference():
    rng = random.Random(20261202)
    for _ in range(200):
        left = normalized([rng.uniform(-1, 1) for _ in range(64)])
        right = normalized([rng.uniform(-1, 1) for _ in range(64)])
        assert cosine_similarity(left, right) == pytest.approx(reference_cosine(left, right), abs=1e-12)


def test_real_norms_are_used_not_a_bare_dot_product():
    # |norm - 1| = 0.0005 is inside the contract; a dot-only score would be 1.0005.
    scaled = [1.0005 if index == 0 else 0.0 for index in range(64)]
    assert usable_vector(scaled) is not None
    assert cosine_similarity(unit(0), scaled) == pytest.approx(1.0, abs=1e-15)
    assert cosine_similarity(scaled, scaled) == pytest.approx(1.0, abs=1e-15)


def test_similarity_never_leaves_the_mathematical_range():
    rng = random.Random(7)
    for _ in range(500):
        vector = normalized([rng.uniform(-1, 1) for _ in range(64)])
        assert -1.0 <= cosine_similarity(vector, vector) <= 1.0


# ---- vector validation ----------------------------------------------------------------
@pytest.mark.parametrize("value", [
    None, [], [0.0] * 64, unit(0)[:63], unit(0) + [0.0],
    [float("nan")] + [0.0] * 63, [float("inf")] + [0.0] * 63,
    [1.01] + [0.0] * 63, [0.99] + [0.0] * 63,
    ["1"] + [0.0] * 63, [True] + [0.0] * 63, [None] + [0.0] * 63,
    "not json", "[1, 2", "{}", 5,
])
def test_invalid_vectors_are_not_usable(value):
    assert usable_vector(value) is None


def test_text_and_list_forms_are_accepted_at_the_tolerance_edge():
    assert usable_vector(json.dumps(unit(5))) == unit(5)
    assert usable_vector([1.0009] + [0.0] * 63) is not None
    assert usable_vector([1.0011] + [0.0] * 63) is None


# ---- ordering -------------------------------------------------------------------------
def test_descending_similarity_with_consecutive_ranks():
    candidates = [row("p1", pair(0.1)), row("p2", pair(0.9)), row("p3", pair(0.5)), row("p4", pair(-0.3))]
    assert ranking(unit(0), candidates) == [("p2", 1), ("p3", 2), ("p1", 3), ("p4", 4)]


def test_equal_scores_use_performance_id_ascending_in_any_input_order():
    same = pair(0.6)
    candidates = [row("composition_9", same), row("composition_10", same), row("composition_1", same)]
    expected = [("composition_1", 1), ("composition_10", 2), ("composition_9", 3)]
    for order in ([0, 1, 2], [2, 1, 0], [1, 2, 0]):
        assert ranking(unit(0), [candidates[index] for index in order]) == expected


def test_rank_follows_exact_values_not_the_rounded_score():
    low, high = pair(0.5), pair(0.5 + 1e-9)
    ordered = rank_candidates(unit(0), [row("a", low), row("b", high)], ERA)
    assert [item["performanceID"] for item, _r, _s in ordered] == ["b", "a"]
    assert round(ordered[0][2], 6) == round(ordered[1][2], 6)  # equal after rounding, ranks still differ


@pytest.mark.parametrize("count", [0, 1, 2, 3, 4, 7])
def test_any_candidate_count(count):
    candidates = [row(f"p{index}", pair(0.9 - 0.1 * index)) for index in range(count)]
    result = rank_candidates(unit(0), candidates, ERA)
    assert [rank for _r, rank, _s in result] == list(range(1, count + 1))
    assert [item["performanceID"] for item, _r, _s in result] == [f"p{index}" for index in range(count)]


def test_unrankable_candidates_follow_ranked_ones_in_catalog_order():
    candidates = [
        row("n1", None), row("r1", pair(0.2)), row("bad", [0.0] * 64), row("r2", pair(0.8)),
        row("era", pair(0.99), era="classical_transition"), row("short", [1.0]),
    ]
    result = rank_candidates(unit(0), candidates, ERA)
    assert [(item["performanceID"], rank) for item, rank, _s in result] == [
        ("r2", 1), ("r1", 2), ("n1", None), ("bad", None), ("era", None), ("short", None)]
    assert all((rank is None) == (score is None) for _i, rank, score in result)


def test_all_candidates_unrankable():
    result = rank_candidates(unit(0), [row("a", None), row("b", [0.0] * 64)], ERA)
    assert [(item["performanceID"], rank, score) for item, rank, score in result] == [
        ("a", None, None), ("b", None, None)]


def test_duplicate_performance_ids_are_never_ranked_twice():
    result = rank_candidates(unit(0), [row("p", pair(0.5)), row("p", pair(0.9))], ERA)
    assert [(item["performanceID"], rank) for item, rank, _s in result] == [("p", 1)]


# ---- status ---------------------------------------------------------------------------
def data(**overrides):
    values = dict(composition_era=ERA, request_version=5, has_any_taste_input=True, era_has_taste_input=True,
                  embedding_row_present=True, user_embedding=json.dumps(unit(0)),
                  candidates=[row("p1", pair(0.5)), row("p2", pair(0.9))])
    values.update(overrides)
    return RecommendationData(**values)


def build(state=None, active=False, **overrides):
    return build_recommendation("c1", data(**overrides), state, active)


def reason_of(outcome):
    return outcome.response.personalizationStatus, outcome.response.unavailableReason


def test_personalized_ranking_and_rounding_in_the_response():
    outcome = build()
    response = outcome.response
    assert reason_of(outcome) == ("personalized", None)
    assert [(item.performanceID, item.rank) for item in response.items] == [("p2", 1), ("p1", 2)]
    assert response.items[0].similarityScore == round(0.9, 6) and response.items[1].similarityScore == 0.5
    assert (response.total, response.rankedCount) == (2, 2)


def test_negative_zero_is_not_serialized():
    outcome = build(candidates=[row("p1", unit(1))])
    assert str(outcome.response.items[0].similarityScore) == "0.0"


@pytest.mark.parametrize("overrides,expected", [
    (dict(composition_era=None), "era_unavailable"),
    (dict(era_has_taste_input=False, embedding_row_present=False, user_embedding=None), "no_taste_input"),
    (dict(era_has_taste_input=False), "no_taste_input"),  # leftover embedding row is ignored
    (dict(embedding_row_present=False, user_embedding=None), "not_computed"),
    (dict(embedding_row_present=True, user_embedding=None), "not_computed"),
    (dict(user_embedding=json.dumps([0.0] * 64)), "invalid_embedding"),
    (dict(user_embedding=json.dumps(unit(0)[:10])), "invalid_embedding"),
    (dict(user_embedding="garbage"), "invalid_embedding"),
    (dict(candidates=[row("p1", None), row("p2", [0.0] * 64)]), "no_rankable_candidates"),
    (dict(candidates=[]), "no_rankable_candidates"),
])
def test_unavailable_reasons_keep_the_full_candidate_list_without_ranks(overrides, expected):
    outcome = build(**overrides)
    response = outcome.response
    assert reason_of(outcome) == ("unavailable", expected)
    assert response.rankedCount == 0 and response.total == len(overrides.get("candidates", data().candidates))
    assert all(item.rank is None and item.similarityScore is None for item in response.items)


def test_unavailable_candidates_keep_catalog_order():
    candidates = [row("z", pair(0.1)), row("a", pair(0.9))]
    outcome = build(user_embedding=None, candidates=candidates)
    assert [item.performanceID for item in outcome.response.items] == ["z", "a"]


# ---- freshness ------------------------------------------------------------------------
def state(latest=-1, done=-1, failed=None, running=False):
    return UserStateSnapshot(latest_version=latest, done_version=done, failed_version=failed, running=running)


@pytest.mark.parametrize("snapshot,expected", [
    (None, "unknown"),
    (state(), "unknown"),
    (state(latest=5, done=5), "confirmed_current"),
    (state(latest=5, done=4, running=True), "refreshing"),
    (state(latest=6, done=4, running=True), "refreshing"),
    (state(latest=5, done=4, running=False), "unknown"),          # nothing running, nothing known
    (state(latest=4, done=4, running=True), "unknown"),           # running for an OLDER version only
    (state(latest=5, done=4, failed=5), "refresh_failed"),
    (state(latest=5, done=4, failed=5, running=True), "refresh_failed"),  # failure wins consistently
    (state(latest=5, done=2, failed=3), "unknown"),               # past failure is not the current one
    (state(latest=5, done=2, failed=3, running=True), "refreshing"),
    (state(latest=4, done=4), "unknown"),                         # done is older than the DB version
    (state(latest=6, done=6), "unknown"),                         # never claims for a different version
])
def test_freshness_matrix(snapshot, expected):
    assert decide_freshness(snapshot, 5) == expected


def test_inactive_scheduler_never_confirms_and_never_asks_for_refresh():
    outcome = build(state=state(latest=5, done=5), active=False)
    assert outcome.response.embeddingFreshness == "unknown" and outcome.refresh_wanted is False


@pytest.mark.parametrize("overrides", [
    dict(composition_era=None), dict(era_has_taste_input=False),
    dict(user_embedding=None), dict(user_embedding="garbage"),
])
def test_confirmed_current_is_withheld_without_a_usable_embedding(overrides):
    outcome = build(state=state(latest=5, done=5), active=True, **overrides)
    assert outcome.response.embeddingFreshness == "unknown"


def test_confirmed_current_is_kept_for_a_usable_embedding_even_without_rankable_candidates():
    outcome = build(state=state(latest=5, done=5), active=True, candidates=[row("p", None)])
    assert reason_of(outcome) == ("unavailable", "no_rankable_candidates")
    assert outcome.response.embeddingFreshness == "confirmed_current"


@pytest.mark.parametrize("snapshot,taste,expected", [
    (None, True, True),                                  # restart: nothing known
    (state(latest=4, done=4), True, True),               # DB moved past what this process computed
    (state(latest=5, done=5), True, False),              # confirmed: no duplicate work
    (state(latest=5, done=4, running=True), True, False),
    (state(latest=5, done=4, failed=5), True, False),    # same failed version is not forced
    (None, False, False),                                # no current taste input anywhere
])
def test_refresh_is_requested_only_when_needed(snapshot, taste, expected):
    outcome = build(state=snapshot, active=True, has_any_taste_input=taste)
    assert outcome.refresh_wanted is expected


def test_refresh_can_be_requested_for_input_in_another_era():
    outcome = build(state=None, active=True, era_has_taste_input=False, has_any_taste_input=True,
                    user_embedding=None, embedding_row_present=False)
    assert reason_of(outcome) == ("unavailable", "no_taste_input") and outcome.refresh_wanted is True
