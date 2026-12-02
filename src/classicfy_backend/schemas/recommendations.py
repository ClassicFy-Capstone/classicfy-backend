"""Response contract of the personalized performance recommendation API.

Embeddings never appear here. The model re-checks its own invariants so that a bug in the
ranking code becomes a 500 instead of a silently inconsistent response.
"""

from typing import Literal

from pydantic import BaseModel, model_validator

from classicfy_backend.schemas.catalog import EraGroup, PerformanceSummary

PersonalizationStatus = Literal["personalized", "unavailable"]
UnavailableReason = Literal[
    "no_taste_input", "not_computed", "invalid_embedding", "era_unavailable", "no_rankable_candidates",
]
EmbeddingFreshness = Literal["confirmed_current", "refreshing", "refresh_failed", "unknown"]


class RecommendedPerformance(PerformanceSummary):
    rank: int | None
    similarityScore: float | None


class RecommendationResponse(BaseModel):
    compositionID: str
    eraGroup: EraGroup | None
    personalizationStatus: PersonalizationStatus
    unavailableReason: UnavailableReason | None
    embeddingFreshness: EmbeddingFreshness
    total: int
    rankedCount: int
    items: list[RecommendedPerformance]

    @model_validator(mode="after")
    def check_invariants(self) -> "RecommendationResponse":
        ranks = [item.rank for item in self.items]
        ranked = [rank for rank in ranks if rank is not None]
        if self.total != len(self.items) or self.rankedCount != len(ranked):
            raise ValueError("counts do not match items")
        if ranked != list(range(1, len(ranked) + 1)) or ranks[:len(ranked)] != ranked:
            raise ValueError("ranks must be 1..rankedCount, in order, before unranked items")
        if any((item.rank is None) != (item.similarityScore is None) for item in self.items):
            raise ValueError("rank and similarityScore must be set together")
        if (self.personalizationStatus == "personalized") != (self.unavailableReason is None):
            raise ValueError("unavailableReason must match personalizationStatus")
        if self.personalizationStatus == "personalized" and not ranked:
            raise ValueError("personalized response needs ranked items")
        if self.personalizationStatus == "unavailable" and ranked:
            raise ValueError("unavailable response must not rank items")
        return self
