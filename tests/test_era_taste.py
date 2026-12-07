"""eraKeyword aggregation (pure): signs, per-work mean, recency, A/B mix, keywords, A/B recovery."""

import asyncio
from datetime import datetime, timedelta, timezone
from fractions import Fraction

import httpx
import pytest

from ai_helpers import like as ai_like, snapshot as ai_snapshot, unit, valid_response
from classicfy_backend.era_taste import (
    AbSelectionError, EMPTY_ERA, LikedSign, era_aggregate, era_keyword_array, era_keywords,
    like_aggregate, merge_era_keywords, recover_ab_selection, sign_vector, snapshot_keywords,
)
from classicfy_backend.schemas.ai import LikeInput, build_request
from classicfy_backend.services import embedding_service
from classicfy_backend.services.ai_client import AIClient
from classicfy_backend.services.embedding_service import EmbeddingService
from conftest import USER_A
from test_embedding_service import FakeRepository

T0 = datetime(2026, 12, 1, tzinfo=timezone.utc)


def f(tempo=0.0, dynamics=0.0, rubato=0.0, articulation=0.0, pedaling=0.0):
    return dict(tempo=tempo, dynamics=dynamics, rubato=rubato, articulation=articulation, pedaling=pedaling)


def liked(pid, work, minutes, **features):
    return LikedSign(pid, work, T0 + timedelta(minutes=minutes), sign_vector(f(**features)))


def test_sign_vector_is_by_name_and_keeps_zero():
    assert sign_vector({"pedaling": -0.2, "tempo": 0.7, "rubato": 0.0, "dynamics": -1.0,
                        "articulation": 1e-9}) == {
        "tempo": 1, "dynamics": -1, "rubato": 0, "articulation": 1, "pedaling": -1}
    with pytest.raises(KeyError):
        sign_vector({"tempo": 0.1})


def test_same_work_likes_are_averaged_first_and_not_resigned():
    likes = [liked("p1", "c1", 0, tempo=0.9, rubato=0.5), liked("p2", "c1", 1, tempo=0.1, rubato=-0.5),
             liked("p3", "c1", 2, tempo=-0.4, rubato=-0.1)]
    aggregate, works = like_aggregate(likes)
    assert works == 1
    assert aggregate["tempo"] == Fraction(1, 3) and aggregate["rubato"] == Fraction(-1, 3)


def test_works_are_recency_weighted_newest_first():
    # c_old has an older like only; c_new's latest like is newest -> weight 1, c_old weight 0.95.
    likes = [liked("p1", "c_old", 0, tempo=-0.5), liked("p2", "c_new", 1, tempo=-0.5),
             liked("p3", "c_new", 5, tempo=0.5)]
    aggregate, works = like_aggregate(likes)
    # c_new mean 0, c_old -1 -> (1*0 + 0.95*-1) / 1.95
    assert works == 2 and aggregate["tempo"] == Fraction(-19, 39)
    newest_positive = [liked("p1", "c1", 0, tempo=-0.5), liked("p2", "c2", 1, tempo=0.5)]
    assert like_aggregate(newest_positive)[0]["tempo"] == Fraction(1, 39)  # (1 - 0.95) / 1.95


def test_equal_latest_times_break_ties_by_composition_id_string():
    likes = [liked("p1", "composition_9", 0, tempo=-0.5), liked("p2", "composition_10", 0, tempo=0.5)]
    # "composition_10" < "composition_9" as strings -> rank 0 (weight 1).
    assert like_aggregate(likes)[0]["tempo"] == Fraction(1, 39)


@pytest.mark.parametrize("ab,likes,expected", [
    (sign_vector(f(tempo=-1)), [], Fraction(-1)),                                      # A/B only: 1
    (sign_vector(f(tempo=-1)), [liked("p", "c1", 0, tempo=1)], Fraction(2, 5)),        # 0.3*-1 + 0.7*1
    (sign_vector(f(tempo=-1)), [liked("p", "c1", 0, tempo=1), liked("q", "c2", 1, tempo=1)], Fraction(1)),  # 0
    (None, [liked("p", "c1", 0, tempo=1)], Fraction(1)),                               # no A/B
    (None, [], None),                                                                  # no input
])
def test_ab_weight_policy(ab, likes, expected):
    aggregate = era_aggregate(ab, likes)
    assert (None if aggregate is None else aggregate["tempo"]) == expected


def test_cancelled_values_are_exactly_zero_and_give_no_keyword():
    # 0.3 * (+1) + 0.7 * (2 - 5) / 7 = 0 exactly; computed in exact rationals, not floats.
    likes = [liked(f"p{i}", "c1", i, rubato=0.5 if i < 2 else -0.5) for i in range(7)]
    aggregate = era_aggregate(sign_vector(f(rubato=0.9)), likes)
    assert aggregate["rubato"] == 0
    assert era_keywords(aggregate)[1] is None
    assert all(isinstance(value, Fraction) for value in aggregate.values())


def test_small_but_real_aggregates_still_produce_keywords():
    # 20 works, only the oldest has a positive rubato: a tiny positive mean, no threshold.
    likes = [liked(f"p{i}", f"c{i:02d}", -i, rubato=0.5 if i == 19 else 0.0) for i in range(20)]
    aggregate = era_aggregate(None, likes)
    assert 0 < aggregate["rubato"] < Fraction(1, 20)
    assert era_keywords(aggregate) == (None, "밀당하는", None)


@pytest.mark.parametrize("features,expected", [
    (f(0.2, 0.3, 0.1, -0.2, -0.1), ("역동적인", "밀당하는", "또렷한")),
    (f(-0.2, -0.3, -0.1, 0.2, 0.1), ("차분한", "정석적인", "부드러운")),
    (f(0.2, -0.3, 0.0, 0.2, -0.1), (None, None, None)),
])
def test_keywords_reuse_the_shared_rule(features, expected):
    assert era_keywords(sign_vector(features)) == expected
    assert era_keywords(None) == EMPTY_ERA


def features_like(pid, work, era, minutes, features):
    return LikeInput(pid, work, era, unit(0), T0 + timedelta(minutes=minutes), features)


def test_snapshot_keywords_are_independent_per_era():
    snap = ai_snapshot(ab=("baroque",), likes=[
        features_like("r1", "c1", "romantic_impressionist", 0, f(0.1, 0.1, 0.1, 0.1, 0.1)),
        features_like("r2", "c2", "romantic_impressionist", 1, f(0.1, 0.1, -0.1, -0.1, -0.1)),
    ])
    snap = type(snap)(snap.user_id, snap.version, snap.ab_profiles, snap.likes,
                      ab_features={"baroque": f(-0.5, -0.5, -0.5, -0.5, -0.5)})
    updates = snapshot_keywords(snap)
    assert updates == {
        "baroque": ("차분한", "정석적인", "또렷한"),
        "classical_transition": EMPTY_ERA,  # no input: cleared
        # r2 is newest (weight 1): rubato/articulation/pedaling (1*-1 + 0.95*1)/1.95 < 0
        "romantic_impressionist": ("역동적인", "정석적인", "또렷한"),
    }
    assert era_keyword_array(updates) == [["차분한", "정석적인", "또렷한"], [None, None, None],
                                          ["역동적인", "정석적인", "또렷한"]]


def test_unavailable_inputs_leave_the_era_untouched():
    snap = ai_snapshot(ab=("baroque",), likes=[
        features_like("r1", "c1", "romantic_impressionist", 0, None),  # features not loaded
        features_like("k1", "k", "classical_transition", 0, f(0.1, 0.1, 0.1, 0.1, 0.1))])
    snap = type(snap)(snap.user_id, snap.version, snap.ab_profiles, snap.likes,
                      ab_features={"baroque": None})  # A/B option not recoverable
    assert snapshot_keywords(snap) == {"baroque": None, "romantic_impressionist": None,
                                       "classical_transition": ("역동적인", "밀당하는", "부드러운")}


def test_ai_request_is_unchanged_by_feature_inputs():
    plain = ai_snapshot(ab=("baroque",), likes=[ai_like("r1", "c1", "baroque")])
    rich = type(plain)(plain.user_id, plain.version, plain.ab_profiles,
                       [LikeInput(*[getattr(plain.likes[0], n) for n in
                                    ("performance_id", "composition_id", "era_group", "embedding", "created_at")],
                                  f(0.1, 0.1, 0.1, 0.1, 0.1))],
                       ab_features={"baroque": f(0.2, 0.2, 0.2, 0.2, 0.2)})
    assert build_request(rich) == build_request(plain)


def test_ab_selection_requires_exactly_one_exact_match():
    a, b = unit(1), unit(2)
    assert recover_ab_selection(list(a), {"pa": a, "pb": b}) == "pa"
    assert recover_ab_selection(list(b), {"pa": a, "pb": b}) == "pb"
    with pytest.raises(AbSelectionError):
        recover_ab_selection(unit(3), {"pa": a, "pb": b})            # no match
    with pytest.raises(AbSelectionError):
        recover_ab_selection(a, {"pa": a, "pb": list(a)})            # both match
    nearly = list(a)
    nearly[2] = 1e-7
    with pytest.raises(AbSelectionError):
        recover_ab_selection(nearly, {"pa": a, "pb": b})             # no approximate matching


def test_merge_keeps_unchanged_eras_and_rejects_malformed_values():
    stored = [["차분한", None, None], ["역동적인", "밀당하는", None], [None, None, "또렷한"]]
    assert merge_era_keywords(stored, {"classical_transition": EMPTY_ERA}) == [
        ["차분한", None, None], [None, None, None], [None, None, "또렷한"]]
    assert merge_era_keywords(None, {"baroque": ("차분한", None, None)})[1:] == [[None] * 3, [None] * 3]
    for bad in ([["차분한"]], [["밀당하는", None, None]] * 3, "x", [[None] * 3] * 2):
        with pytest.raises(ValueError):
            merge_era_keywords(bad, {})


def test_service_passes_keywords_and_never_lets_them_block_the_embedding_save(monkeypatch):
    snap = ai_snapshot(likes=[features_like("r1", "c1", "baroque", 0, f(0.1, 0.1, 0.1, 0.1, 0.1))])

    def run(repository):
        async def main():
            http = httpx.AsyncClient(base_url="http://ai.test", transport=httpx.MockTransport(
                lambda _r: httpx.Response(200, json=valid_response(snap))))
            try:
                return await EmbeddingService(repository, AIClient(http)).process(USER_A)
            finally:
                await http.aclose()
        return asyncio.run(main())

    repository = FakeRepository([snap])
    assert run(repository).status == "stored"
    assert repository.era_keywords["baroque"] == ("역동적인", "밀당하는", "부드러운")

    def broken(_snapshot):
        raise RuntimeError("bad keyword input")
    monkeypatch.setattr(embedding_service, "snapshot_keywords", broken)
    repository = FakeRepository([snap])
    assert run(repository).status == "stored" and repository.saved  # embeddings still saved
    assert repository.era_keywords is None                         # keywords untouched
