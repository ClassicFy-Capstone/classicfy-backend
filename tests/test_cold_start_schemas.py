"""Unit tests for the approved A/B questions and Cold Start API schemas (no DB, no HTTP)."""

import dataclasses

import pytest
from pydantic import ValidationError

from classicfy_backend.cold_start_questions import (
    COLD_START_QUESTIONS, PREVIOUS_QUESTIONS, is_approved_option, question_for, restore_candidate_ids,
)
from classicfy_backend.eras import ERA_COLD_START_INDEX
from classicfy_backend.schemas.cold_start import (
    ColdStartEra, ColdStartSelectionRequest, ColdStartSelectionResponse, ColdStartStatusResponse,
)

ERAS = ("baroque", "classical_transition", "romantic_impressionist")
EXPECTED = {
    "baroque": ("composition_555", "performance_2686", "performance_2689"),
    "classical_transition": ("composition_1190", "performance_6523", "performance_6539"),
    "romantic_impressionist": ("composition_274", "performance_1391", "performance_1392"),
}
PREVIOUS = {  # served before the current questions; restore-only
    "baroque": ("composition_397", "performance_2075", "performance_2077"),
    "classical_transition": ("composition_1155", "performance_5753", "performance_5755"),
    "romantic_impressionist": ("composition_76", "performance_206", "performance_220"),
}


def era_payload(era="baroque", **changes):
    composition, a, b = EXPECTED[era]
    payload = {
        "eraGroup": era, "isCompleted": False, "canStart": True, "hasEmbedding": False,
        "reason": None,
        "question": {"compositionID": composition, "options": [
            {"label": "A", "performanceID": a}, {"label": "B", "performanceID": b}]},
        "selectedPerformanceID": None,
    }
    payload.update(changes)
    return payload


def status_payload():
    return {"eras": [era_payload(era) for era in ERAS]}


# ---- approved questions -------------------------------------------------------------
def test_questions_are_exactly_the_approved_ids_in_era_order():
    assert tuple(COLD_START_QUESTIONS) == ERAS == tuple(ERA_COLD_START_INDEX)
    for era, (composition, a, b) in EXPECTED.items():
        question = question_for(era)
        assert (question.composition_id, question.option_a, question.option_b) == (composition, a, b)
        assert question.performance_ids == (a, b)


def test_every_era_has_two_distinct_performances_and_all_six_are_unique():
    everything = []
    for question in COLD_START_QUESTIONS.values():
        assert question.option_a != question.option_b
        everything.extend(question.performance_ids)
    assert len(everything) == len(set(everything)) == 6
    assert len({question.composition_id for question in COLD_START_QUESTIONS.values()}) == 3


@pytest.mark.parametrize("era", ERAS)
def test_approved_pair_is_accepted_for_its_own_era_only(era):
    for performance_id in EXPECTED[era][1:]:
        assert is_approved_option(era, performance_id) is True
        for other in ERAS:
            if other != era:
                assert is_approved_option(other, performance_id) is False


@pytest.mark.parametrize("value", [
    "performance_2685", "performance_2687", "performance_6540", "performance_1390",
    "performance_2075", "performance_2077",  # previous baroque options: restore-only
    "composition_555", "", " performance_2686", "performance_2686 ", "PERFORMANCE_2686",
    "performance_2686\x00", None, 2686, ["performance_2686"], b"performance_2686",
])
def test_non_approved_or_altered_ids_are_rejected(value):
    assert is_approved_option("baroque", value) is False


@pytest.mark.parametrize("era", ["", "Baroque", "romantic", None, 0])
def test_unknown_era_is_never_approved(era):
    assert is_approved_option(era, "performance_2686") is False


def test_questions_cannot_be_changed_accidentally():
    with pytest.raises(TypeError):
        COLD_START_QUESTIONS["baroque"] = question_for("classical_transition")
    with pytest.raises(dataclasses.FrozenInstanceError):
        question_for("baroque").option_a = "performance_1"
    assert question_for("baroque").option_a == "performance_2686"


def test_questions_hold_identifiers_only():
    for question in COLD_START_QUESTIONS.values():
        assert {field.name for field in dataclasses.fields(question)} == {"composition_id", "option_a", "option_b"}


# ---- previous questions (restore only) ----------------------------------------------
def test_previous_questions_are_the_formerly_served_ids_in_era_order():
    assert tuple(PREVIOUS_QUESTIONS) == ERAS
    for era, (composition, a, b) in PREVIOUS.items():
        assert [(q.composition_id, q.option_a, q.option_b) for q in PREVIOUS_QUESTIONS[era]] == [(composition, a, b)]


@pytest.mark.parametrize("era", ERAS)
def test_previous_options_are_never_accepted_for_a_new_submission(era):
    for performance_id in PREVIOUS[era][1:]:
        for any_era in ERAS:
            assert is_approved_option(any_era, performance_id) is False


@pytest.mark.parametrize("era", ERAS)
def test_restore_candidates_are_current_then_previous_without_duplicates(era):
    assert restore_candidate_ids(era) == EXPECTED[era][1:] + PREVIOUS[era][1:]
    everything = [pid for e in ERAS for pid in restore_candidate_ids(e)]
    assert len(everything) == len(set(everything)) == 12  # no ID shared across eras or sets


def test_restore_candidates_ignore_a_repeated_id(monkeypatch):
    from classicfy_backend import cold_start_questions as module
    repeated = module.ApprovedQuestion("composition_555", "performance_2686", "performance_2075")
    monkeypatch.setitem(module._PREVIOUS_QUESTIONS, "baroque", (repeated,))
    monkeypatch.setattr(module, "PREVIOUS_QUESTIONS", dict(module._PREVIOUS_QUESTIONS))
    assert module.restore_candidate_ids("baroque") == ("performance_2686", "performance_2689", "performance_2075")


@pytest.mark.parametrize("era", ERAS)
def test_completed_era_may_report_a_previous_option_of_its_own_era_only(era):
    completed = dict(isCompleted=True, canStart=False, hasEmbedding=True, reason="already_completed")
    for previous in PREVIOUS[era][1:]:
        assert ColdStartEra.model_validate(era_payload(era, **completed, selectedPerformanceID=previous))             .selectedPerformanceID == previous
        for other in ERAS:
            if other != era:
                with pytest.raises(ValidationError):
                    ColdStartEra.model_validate(era_payload(other, **completed, selectedPerformanceID=previous))
        with pytest.raises(ValidationError):  # still only for a completed era
            ColdStartEra.model_validate(era_payload(era, selectedPerformanceID=previous))


# ---- candidates against the import package (data/import) ----------------------------
def _import_rows(name):
    import csv
    from pathlib import Path
    path = Path(__file__).resolve().parents[1] / "data" / "import" / f"{name}.csv"
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return {row[next(iter(row))]: row for row in csv.DictReader(stream)}


def test_every_cold_start_candidate_is_a_served_performance_of_its_question():
    import json
    import math
    from classicfy_backend.performance_features import performance_keywords
    performances, features = _import_rows("performance"), _import_rows("performance_features")
    for era in ERAS:
        vectors = {}
        for question in (question_for(era), *PREVIOUS_QUESTIONS[era]):
            for performance_id in question.performance_ids:
                row = performances[performance_id]
                assert row["youtubeMatchStatus"] == "matched_auto" and row["youtubeVideoID"]
                assert (row["compositionID"], row["eraGroup"]) == (question.composition_id, era)
                assert 0 <= float(row["clipStartSeconds"]) < float(row["clipEndSeconds"]) <= float(row["fullDurationSeconds"])
                vector = json.loads(row["performanceEmbedding"])
                assert len(vector) == 64 and all(math.isfinite(v) for v in vector)
                assert abs(math.sqrt(sum(v * v for v in vector)) - 1) <= 0.001
                vectors[performance_id] = vector
        # exact-match recovery needs every candidate vector of the era to be distinct
        assert len({tuple(v) for v in vectors.values()}) == len(vectors) == len(restore_candidate_ids(era))
        for performance_id in question_for(era).performance_ids:  # current options: three keywords each
            values = {name: float(features[performance_id][name])
                      for name in ("tempo", "dynamics", "rubato", "articulation", "pedaling")}
            assert None not in performance_keywords(values).values()


# ---- request ------------------------------------------------------------------------
def test_valid_selection_request_keeps_the_id_exactly():
    assert ColdStartSelectionRequest.model_validate({"performanceID": "performance_2686"}).performanceID == "performance_2686"
    # The schema neither trims nor decides approval; the repository rejects this later.
    assert ColdStartSelectionRequest(performanceID=" performance_2686 ").performanceID == " performance_2686 "
    assert ColdStartSelectionRequest(performanceID="anything_else").performanceID == "anything_else"


@pytest.mark.parametrize("body", [
    {}, {"performanceID": None}, {"performanceID": ""}, {"performanceID": " "},
    {"performanceID": "\t\n"}, {"performanceID": "　"}, {"performanceID": 2686},
    {"performanceID": 2686.0}, {"performanceID": True}, {"performanceID": ["performance_2686"]},
    {"performanceID": {"id": "performance_2686"}}, {"performanceID": "performance_\x002686"},
    {"performanceID": "\x00"},
])
def test_invalid_performance_id_is_rejected(body):
    with pytest.raises(ValidationError):
        ColdStartSelectionRequest.model_validate(body)


@pytest.mark.parametrize("extra", [
    {"userID": "550e8400-e29b-41d4-a716-446655440000"}, {"embedding": [0.0] * 64},
    {"abInitialEmbedding": [0.0] * 64}, {"requestVersion": 1}, {"eraGroup": "baroque"},
    {"isCompleted": True}, {"selectedPerformanceID": "performance_2686"},
])
def test_extra_fields_are_rejected(extra):
    with pytest.raises(ValidationError):
        ColdStartSelectionRequest.model_validate({"performanceID": "performance_2686", **extra})


def test_request_requires_json_object_with_strict_string():
    with pytest.raises(ValidationError):
        ColdStartSelectionRequest.model_validate_json('{"performanceID": 5}')
    with pytest.raises(ValidationError):
        ColdStartSelectionRequest.model_validate_json('["performance_2686"]')
    with pytest.raises(ValidationError):
        ColdStartSelectionRequest.model_validate_json('{"performanceID": "a\\u0000b"}')


# ---- GET response -------------------------------------------------------------------
def test_status_response_has_the_exact_documented_shape():
    dumped = ColdStartStatusResponse.model_validate(status_payload()).model_dump()
    assert list(dumped) == ["eras"] and len(dumped["eras"]) == 3
    assert dumped == status_payload()
    for era in dumped["eras"]:
        assert set(era) == {"eraGroup", "isCompleted", "canStart", "hasEmbedding", "reason", "question",
                            "selectedPerformanceID"}
        assert set(era["question"]) == {"compositionID", "options"}
        assert [set(option) for option in era["question"]["options"]] == [{"label", "performanceID"}] * 2


@pytest.mark.parametrize("reason", [None, "already_completed", "personalization_exists"])
def test_reason_accepts_only_documented_values(reason):
    assert ColdStartEra.model_validate(era_payload(reason=reason)).reason == reason


@pytest.mark.parametrize("reason", ["", "completed", "ALREADY_COMPLETED", "blocked", 0, False, ["x"]])
def test_reason_rejects_other_values(reason):
    with pytest.raises(ValidationError):
        ColdStartEra.model_validate(era_payload(reason=reason))


@pytest.mark.parametrize("era", ["", "Baroque", "romantic", "classical", None, 0])
def test_era_group_rejects_unsupported_values(era):
    with pytest.raises(ValidationError):
        ColdStartEra.model_validate(era_payload(eraGroup=era))


@pytest.mark.parametrize("field", ["isCompleted", "canStart", "hasEmbedding", "reason", "question", "eraGroup",
                                   "selectedPerformanceID"])
def test_era_requires_every_field(field):
    payload = era_payload()
    del payload[field]
    with pytest.raises(ValidationError):
        ColdStartEra.model_validate(payload)


@pytest.mark.parametrize("field", ["isCompleted", "canStart", "hasEmbedding"])
def test_flags_must_be_booleans_and_not_null(field):
    for value in (None, "maybe", [1]):
        with pytest.raises(ValidationError):
            ColdStartEra.model_validate(era_payload(**{field: value}))


@pytest.mark.parametrize("extra", ["userID", "embedding", "abInitialEmbedding", "requestVersion", "eraKeyword"])
def test_status_response_rejects_internal_fields(extra):
    payload = status_payload()
    payload["eras"][0][extra] = "x"
    with pytest.raises(ValidationError):
        ColdStartStatusResponse.model_validate(payload)
    with pytest.raises(ValidationError):
        ColdStartStatusResponse.model_validate({**status_payload(), extra: "x"})


@pytest.mark.parametrize("mutate", [
    lambda eras: eras.pop(),
    lambda eras: eras.append(eras[0]),
    lambda eras: eras.reverse(),
    lambda eras: eras.__setitem__(1, eras[0]),
    lambda eras: eras.clear(),
])
def test_status_response_requires_exactly_the_three_eras_in_order(mutate):
    payload = status_payload()
    mutate(payload["eras"])
    with pytest.raises(ValidationError):
        ColdStartStatusResponse.model_validate(payload)


@pytest.mark.parametrize("options", [
    [], [{"label": "A", "performanceID": "p1"}],
    [{"label": "B", "performanceID": "p1"}, {"label": "A", "performanceID": "p2"}],
    [{"label": "A", "performanceID": "p1"}, {"label": "A", "performanceID": "p2"}],
    [{"label": "A", "performanceID": "p1"}, {"label": "B", "performanceID": "p1"}],
    [{"label": "A", "performanceID": "p1"}, {"label": "B", "performanceID": "p2"}, {"label": "C", "performanceID": "p3"}],
    [{"label": "A", "performanceID": "p1"}, {"label": "B"}],
])
def test_question_requires_two_distinct_options_labelled_a_then_b(options):
    payload = era_payload()
    payload["question"]["options"] = options
    with pytest.raises(ValidationError):
        ColdStartEra.model_validate(payload)


def test_constants_fit_the_response_schema():
    eras = []
    for era, question in COLD_START_QUESTIONS.items():
        eras.append({**era_payload(era), "question": {"compositionID": question.composition_id, "options": [
            {"label": "A", "performanceID": question.option_a},
            {"label": "B", "performanceID": question.option_b}]}})
    assert ColdStartStatusResponse.model_validate({"eras": eras}).model_dump() == status_payload()


@pytest.mark.parametrize("label", ["A", "B"])
def test_selected_performance_is_one_option_of_a_completed_era(label):
    _composition, a, b = EXPECTED["baroque"]
    completed = dict(isCompleted=True, canStart=False, hasEmbedding=True, reason="already_completed")
    selected = a if label == "A" else b
    era = ColdStartEra.model_validate(era_payload(**completed, selectedPerformanceID=selected))
    assert era.selectedPerformanceID == selected
    assert ColdStartEra.model_validate(era_payload(**completed)).selectedPerformanceID is None  # unknown


@pytest.mark.parametrize("changes", [
    dict(selectedPerformanceID="performance_2686"),                       # era not completed
    dict(isCompleted=True, canStart=False, hasEmbedding=True, reason="already_completed",
         selectedPerformanceID="performance_6523"),                       # another era's option
    dict(isCompleted=True, canStart=False, hasEmbedding=True, reason="already_completed",
         selectedPerformanceID=""),
])
def test_selected_performance_rejects_inconsistent_values(changes):
    with pytest.raises(ValidationError):
        ColdStartEra.model_validate(era_payload(**changes))


# ---- POST response ------------------------------------------------------------------
@pytest.mark.parametrize("changed", [True, False])
def test_selection_response_has_exactly_three_fields(changed):
    response = ColdStartSelectionResponse(eraGroup="baroque", isCompleted=True, changed=changed)
    assert response.model_dump() == {"eraGroup": "baroque", "isCompleted": True, "changed": changed}
    assert set(ColdStartSelectionResponse.model_fields) == {"eraGroup", "isCompleted", "changed"}


@pytest.mark.parametrize("extra", [
    "selectedPerformanceID", "requestVersion", "embedding", "abInitialEmbedding", "userID",
])
def test_selection_response_rejects_internal_fields(extra):
    with pytest.raises(ValidationError):
        ColdStartSelectionResponse.model_validate(
            {"eraGroup": "baroque", "isCompleted": True, "changed": True, extra: "x"})


@pytest.mark.parametrize("body", [
    {"eraGroup": "baroque", "isCompleted": False, "changed": True},
    {"eraGroup": "other", "isCompleted": True, "changed": True},
    {"eraGroup": "baroque", "isCompleted": True},
    {"eraGroup": "baroque", "changed": True},
    {"isCompleted": True, "changed": True},
    {"eraGroup": "baroque", "isCompleted": True, "changed": None},
])
def test_selection_response_rejects_invalid_values(body):
    with pytest.raises(ValidationError):
        ColdStartSelectionResponse.model_validate(body)
