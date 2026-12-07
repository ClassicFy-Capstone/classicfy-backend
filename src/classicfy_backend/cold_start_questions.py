"""Approved A/B Cold Start questions: one fixed comparison per era.

Only identifiers live here. Titles, artists, videos and playback ranges stay in the
Catalog and are never copied. Submitted performances are checked against the current
pairs (and against the database) by the Cold Start repository.

Two separate sets:
- COLD_START_QUESTIONS: the current questions. Only these are shown and accepted on submit.
- PREVIOUS_QUESTIONS: questions that were live before and may be stored as a user's
  abInitialEmbedding. Used only to recover an existing selection (restore_candidate_ids),
  never to accept a new submission. Add a pair here only if it was ever served in production.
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
    "baroque": ApprovedQuestion("composition_555", "performance_2686", "performance_2689"),
    "classical_transition": ApprovedQuestion("composition_1190", "performance_6523", "performance_6539"),
    "romantic_impressionist": ApprovedQuestion("composition_274", "performance_1391", "performance_1392"),
}

# Served in production until the current questions replaced them; existing A/B records
# (abInitialEmbedding) may hold these vectors. Restore-only, never accepted on submit.
_PREVIOUS_QUESTIONS: dict[EraGroup, tuple[ApprovedQuestion, ...]] = {
    "baroque": (ApprovedQuestion("composition_397", "performance_2075", "performance_2077"),),
    "classical_transition": (ApprovedQuestion("composition_1155", "performance_5753", "performance_5755"),),
    "romantic_impressionist": (ApprovedQuestion("composition_76", "performance_206", "performance_220"),),
}

# Read-only view, in the same era order as isEraColdStart.
COLD_START_QUESTIONS: Mapping[EraGroup, ApprovedQuestion] = MappingProxyType({
    era: _QUESTIONS[era] for era in ERA_COLD_START_INDEX
})
PREVIOUS_QUESTIONS: Mapping[EraGroup, tuple[ApprovedQuestion, ...]] = MappingProxyType({
    era: _PREVIOUS_QUESTIONS[era] for era in ERA_COLD_START_INDEX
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


def restore_candidate_ids(era: EraGroup) -> tuple[str, ...]:
    """performanceIDs an existing A/B record of this era may match: current options first,
    then previous ones, each ID once. Recovery still requires exactly one exact match."""
    ids = list(question_for(era).performance_ids)
    for question in PREVIOUS_QUESTIONS[era]:
        ids.extend(question.performance_ids)
    return tuple(dict.fromkeys(ids))
