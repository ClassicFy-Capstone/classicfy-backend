"""Public Cold Start API contracts. State decisions belong to the repository, not here."""

from typing import Annotated, Literal, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints, model_validator

from classicfy_backend.cold_start_questions import restore_candidate_ids
from classicfy_backend.eras import ERA_COLD_START_INDEX
from classicfy_backend.schemas.catalog import EraGroup


class ColdStartModel(BaseModel):
    # Unexpected keys (userID, embeddings, requestVersion, ...) must fail, not leak.
    model_config = ConfigDict(extra="forbid")


class ColdStartOption(ColdStartModel):
    label: Literal["A", "B"]
    performanceID: str


class ColdStartQuestion(ColdStartModel):
    compositionID: str
    options: Annotated[list[ColdStartOption], Field(min_length=2, max_length=2)]

    @model_validator(mode="after")
    def check_options(self) -> Self:
        if [option.label for option in self.options] != ["A", "B"]:
            raise ValueError("Options must be A then B")
        if self.options[0].performanceID == self.options[1].performanceID:
            raise ValueError("Options must be different performances")
        return self


class ColdStartEra(ColdStartModel):
    eraGroup: EraGroup
    isCompleted: bool
    canStart: bool
    # Only "a current embedding exists"; says nothing about the latest AI calculation.
    hasEmbedding: bool
    reason: Literal["already_completed", "personalization_exists"] | None
    question: ColdStartQuestion
    # The approved option (current, or a previous question's option for older records) whose
    # vector the stored abInitialEmbedding equals exactly; null when the era is not completed
    # or exactly one option cannot be identified.
    selectedPerformanceID: str | None

    @model_validator(mode="after")
    def check_selection(self) -> Self:
        if self.selectedPerformanceID is not None and (
                not self.isCompleted
                or self.selectedPerformanceID not in restore_candidate_ids(self.eraGroup)):
            raise ValueError("selectedPerformanceID must be an A/B option of a completed era")
        return self


class ColdStartStatusResponse(ColdStartModel):
    eras: list[ColdStartEra]

    @model_validator(mode="after")
    def check_eras(self) -> Self:
        if [era.eraGroup for era in self.eras] != list(ERA_COLD_START_INDEX):
            raise ValueError("Exactly the three eras are required, in isEraColdStart order")
        return self


def reject_blank_or_nul(value: str) -> str:
    # Checks only; the submitted ID is never trimmed or otherwise normalized.
    if not value.strip():
        raise ValueError("Performance ID must not be blank")
    if "\x00" in value:
        raise ValueError("Performance ID must not contain NUL characters")
    return value


class ColdStartSelectionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    performanceID: Annotated[
        str, StringConstraints(strict=True, min_length=1), AfterValidator(reject_blank_or_nul),
    ]


class ColdStartSelectionResponse(ColdStartModel):
    eraGroup: EraGroup
    isCompleted: Literal[True]
    changed: bool
