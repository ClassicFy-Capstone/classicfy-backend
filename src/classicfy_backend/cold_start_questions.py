"""Approved A/B Cold Start questions: one fixed comparison per era.

Only identifiers live here. Titles, artists, videos and playback ranges stay in the
Catalog and are never copied. Submitted performances are checked against these pairs
(and against the database) by the Cold Start repository.
"""

from dataclasses import dataclass
from types import MappingProxyType
from typing import Mapping

from classicfy_backend.eras import ERA_COLD_START_INDEX
from classicfy_backend.schemas.catalog import EraGroup


@dataclass(frozen=True)
class ApprovedQuestion:
    composition_id: str
    option_a: str  # performanceID shown as option "A"
    option_b: str  # performanceID shown as option "B"

    @property
    def performance_ids(self) -> tuple[str, str]:
        return (self.option_a, self.option_b)


_QUESTIONS: dict[EraGroup, ApprovedQuestion] = {
    "baroque": ApprovedQuestion("composition_397", "performance_2075", "performance_2077"),
    "classical_transition": ApprovedQuestion("composition_1155", "performance_5753", "performance_5755"),
    "romantic_impressionist": ApprovedQuestion("composition_76", "performance_206", "performance_220"),
}

# Read-only view, in the same era order as isEraColdStart.
COLD_START_QUESTIONS: Mapping[EraGroup, ApprovedQuestion] = MappingProxyType({
    era: _QUESTIONS[era] for era in ERA_COLD_START_INDEX
})


def question_for(era: EraGroup) -> ApprovedQuestion:
    return COLD_START_QUESTIONS[era]


def is_approved_option(era: str, performance_id: object) -> bool:
    """True only for the exact A or B performance of this era's approved question.

    The ID is compared as submitted (no trimming or case folding); unknown eras,
    non-strings and other eras' performances are not approved.
    """
    question = COLD_START_QUESTIONS.get(era)  # type: ignore[arg-type]
    return (question is not None and isinstance(performance_id, str)
            and performance_id in question.performance_ids)
