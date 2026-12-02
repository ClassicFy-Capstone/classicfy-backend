"""Unit tests for the approved A/B questions and Cold Start API schemas (no DB, no HTTP)."""

import dataclasses

import pytest
from pydantic import ValidationError

from classicfy_backend.cold_start_questions import (
    COLD_START_QUESTIONS, is_approved_option, question_for,
)
from classicfy_backend.eras import ERA_COLD_START_INDEX
from classicfy_backend.schemas.cold_start import (
    ColdStartEra, ColdStartSelectionRequest, ColdStartSelectionResponse, ColdStartStatusResponse,
)

ERAS = ("baroque", "classical_transition", "romantic_impressionist")
EXPECTED = {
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
    "performance_2074", "performance_2076", "performance_5756", "performance_204",
    "composition_397", "", " performance_2075", "performance_2075 ", "PERFORMANCE_2075",
    "performance_2075\x00", None, 2075, ["performance_2075"], b"performance_2075",
])
def test_non_approved_or_altered_ids_are_rejected(value):
    assert is_approved_option("baroque", value) is False


@pytest.mark.parametrize("era", ["", "Baroque", "romantic", None, 0])
def test_unknown_era_is_never_approved(era):
    assert is_approved_option(era, "performance_2075") is False


def test_questions_cannot_be_changed_accidentally():
    with pytest.raises(TypeError):
        COLD_START_QUESTIONS["baroque"] = question_for("classical_transition")
    with pytest.raises(dataclasses.FrozenInstanceError):
        question_for("baroque").option_a = "performance_1"
    assert question_for("baroque").option_a == "performance_2075"


def test_questions_hold_identifiers_only():
    for question in COLD_START_QUESTIONS.values():
        assert {field.name for field in dataclasses.fields(question)} == {"composition_id", "option_a", "option_b"}


# ---- request ------------------------------------------------------------------------
def test_valid_selection_request_keeps_the_id_exactly():
    assert ColdStartSelectionRequest.model_validate({"performanceID": "performance_2075"}).performanceID == "performance_2075"
    # The schema neither trims nor decides approval; the repository rejects this later.
    assert ColdStartSelectionRequest(performanceID=" performance_2075 ").performanceID == " performance_2075 "
    assert ColdStartSelectionRequest(performanceID="anything_else").performanceID == "anything_else"


@pytest.mark.parametrize("body", [
    {}, {"performanceID": None}, {"performanceID": ""}, {"performanceID": " "},
    {"performanceID": "\t\n"}, {"performanceID": "　"}, {"performanceID": 2075},
    {"performanceID": 2075.0}, {"performanceID": True}, {"performanceID": ["performance_2075"]},
    {"performanceID": {"id": "performance_2075"}}, {"performanceID": "performance_\x002075"},
    {"performanceID": "\x00"},
])
def test_invalid_performance_id_is_rejected(body):
    with pytest.raises(ValidationError):
        ColdStartSelectionRequest.model_validate(body)


@pytest.mark.parametrize("extra", [
    {"userID": "550e8400-e29b-41d4-a716-446655440000"}, {"embedding": [0.0] * 64},
    {"abInitialEmbedding": [0.0] * 64}, {"requestVersion": 1}, {"eraGroup": "baroque"},
    {"isCompleted": True}, {"selectedPerformanceID": "performance_2075"},
])
def test_extra_fields_are_rejected(extra):
    with pytest.raises(ValidationError):
        ColdStartSelectionRequest.model_validate({"performanceID": "performance_2075", **extra})


def test_request_requires_json_object_with_strict_string():
    with pytest.raises(ValidationError):
        ColdStartSelectionRequest.model_validate_json('{"performanceID": 5}')
    with pytest.raises(ValidationError):
        ColdStartSelectionRequest.model_validate_json('["performance_2075"]')
    with pytest.raises(ValidationError):
        ColdStartSelectionRequest.model_validate_json('{"performanceID": "a\\u0000b"}')


# ---- GET response -------------------------------------------------------------------
def test_status_response_has_the_exact_documented_shape():
    dumped = ColdStartStatusResponse.model_validate(status_payload()).model_dump()
    assert list(dumped) == ["eras"] and len(dumped["eras"]) == 3
    assert dumped == status_payload()
    for era in dumped["eras"]:
        assert set(era) == {"eraGroup", "isCompleted", "canStart", "hasEmbedding", "reason", "question"}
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


@pytest.mark.parametrize("field", ["isCompleted", "canStart", "hasEmbedding", "reason", "question", "eraGroup"])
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


@pytest.mark.parametrize("extra", ["userID", "embedding", "abInitialEmbedding", "requestVersion", "selectedPerformanceID"])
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
