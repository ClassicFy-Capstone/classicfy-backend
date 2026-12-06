"""Strict request/response contract for the AI user-embedding API.

Pydantic's lenient coercion (numeric strings, booleans as numbers) is deliberately
avoided: every number is checked by hand so malformed AI data is rejected, not repaired.
"""

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Mapping, Sequence
from uuid import UUID

from classicfy_backend.eras import ERA_COLD_START_INDEX

EMBEDDING_DIMENSION = 64
NORM_TOLERANCE = 0.001
AB_WEIGHT_TOLERANCE = 1e-6


class ContractError(ValueError):
    """Input or AI output violates the API contract. Messages never include values."""


def is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def validate_embedding(value: Any) -> list[float]:
    if not isinstance(value, (list, tuple)) or len(value) != EMBEDDING_DIMENSION:
        raise ContractError("embedding must contain exactly 64 values")
    numbers: list[float] = []
    for item in value:
        if not is_number(item) or not math.isfinite(item):
            raise ContractError("embedding values must be finite numbers")
        numbers.append(float(item))
    norm = math.sqrt(math.fsum(item * item for item in numbers))
    if norm == 0.0 or abs(norm - 1.0) > NORM_TOLERANCE:
        raise ContractError("embedding must be L2-normalized")
    return numbers


def validate_era(value: Any) -> str:
    if not isinstance(value, str) or value not in ERA_COLD_START_INDEX:
        raise ContractError("unsupported eraGroup")
    return value


def validate_count(value: Any) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ContractError("count must be a non-negative integer")
    return value


@dataclass(frozen=True)
class LikeInput:
    performance_id: str
    composition_id: str
    era_group: str
    embedding: list[float]
    created_at: datetime
    # Named style features of the performance (eraKeyword only; never sent to the AI server).
    # None while the features are not loaded.
    features: Mapping[str, float] | None = None


@dataclass(frozen=True)
class Snapshot:
    """One consistent view of a user's taste input at one requestVersion."""

    user_id: UUID
    version: int
    ab_profiles: Mapping[str, list[float]]  # era -> fixed abInitialEmbedding
    likes: Sequence[LikeInput]
    # era -> features of the A/B option recovered from abInitialEmbedding, or None when it
    # cannot be recovered exactly (eraKeyword only; never sent to the AI server).
    ab_features: Mapping[str, Mapping[str, float] | None] = field(default_factory=dict)

    @property
    def target_eras(self) -> frozenset[str]:
        return frozenset(self.ab_profiles) | {like.era_group for like in self.likes}

    @property
    def is_empty(self) -> bool:
        return not self.target_eras


@dataclass(frozen=True)
class EraResult:
    era_group: str
    embedding: list[float]
    like_count: int
    work_count: int
    ab_weight: float


def build_request(snapshot: Snapshot) -> dict[str, Any]:
    """Validate the snapshot and build the JSON body (numbers only, no PII)."""
    seen_performances: set[str] = set()
    likes = []
    for like in sorted(snapshot.likes, key=lambda item: (item.created_at, item.performance_id)):
        if like.performance_id in seen_performances:
            raise ContractError("duplicate performanceID")
        seen_performances.add(like.performance_id)
        if like.created_at.tzinfo is None or like.created_at.utcoffset() is None:
            raise ContractError("createdAt must include a time zone")
        likes.append({
            "performanceID": like.performance_id,
            "compositionID": like.composition_id,
            "eraGroup": validate_era(like.era_group),
            "performanceEmbedding": validate_embedding(like.embedding),
            "createdAt": like.created_at.isoformat(),
        })
    ab_profiles = [
        {"eraGroup": validate_era(era), "embedding": validate_embedding(embedding)}
        for era, embedding in sorted(snapshot.ab_profiles.items(), key=lambda item: ERA_COLD_START_INDEX[item[0]])
    ]
    return {
        "userID": str(snapshot.user_id),
        "requestVersion": snapshot.version,
        "abProfiles": ab_profiles,
        "likes": likes,
    }


def expected_stats(snapshot: Snapshot) -> dict[str, tuple[int, int, float]]:
    """era -> (likeCount, workCount, abWeight) implied by the request snapshot."""
    stats = {}
    for era in snapshot.target_eras:
        in_era = [like for like in snapshot.likes if like.era_group == era]
        works = len({like.composition_id for like in in_era})
        if era not in snapshot.ab_profiles:
            weight = 0.0
        else:
            weight = 1.0 if works == 0 else 0.3 if works == 1 else 0.0
        stats[era] = (len(in_era), works, weight)
    return stats


def parse_computed_at(value: Any) -> datetime:
    if not isinstance(value, str):
        raise ContractError("computedAt must be a string")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise ContractError("computedAt must be ISO-8601") from None
    if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
        raise ContractError("computedAt must be UTC")
    return parsed


def validate_response(snapshot: Snapshot, body: Any) -> list[EraResult]:
    """Check an AI response against the exact snapshot that was sent."""
    if not isinstance(body, dict):
        raise ContractError("response must be an object")
    try:
        response_user = UUID(body["userID"]) if isinstance(body.get("userID"), str) else None
    except ValueError:
        response_user = None
    if response_user != snapshot.user_id:
        raise ContractError("userID mismatch")
    version = body.get("requestVersion")
    if not isinstance(version, int) or isinstance(version, bool) or version != snapshot.version:
        raise ContractError("requestVersion mismatch")
    parse_computed_at(body.get("computedAt"))
    items = body.get("eraEmbeddings")
    if not isinstance(items, list):
        raise ContractError("eraEmbeddings must be a list")

    expected = expected_stats(snapshot)
    results: dict[str, EraResult] = {}
    for item in items:
        if not isinstance(item, dict):
            raise ContractError("era entry must be an object")
        era = validate_era(item.get("eraGroup"))
        if era in results:
            raise ContractError("duplicate eraGroup")
        if era not in expected:
            raise ContractError("unrequested eraGroup")
        weight = item.get("abWeight")
        if not is_number(weight) or not math.isfinite(weight):
            raise ContractError("abWeight must be a finite number")
        result = EraResult(
            era_group=era,
            embedding=validate_embedding(item.get("embedding")),
            like_count=validate_count(item.get("likeCount")),
            work_count=validate_count(item.get("workCount")),
            ab_weight=float(weight),
        )
        like_count, work_count, ab_weight = expected[era]
        if (result.like_count != like_count or result.work_count != work_count
                or not math.isclose(result.ab_weight, ab_weight, abs_tol=AB_WEIGHT_TOLERANCE)):
            raise ContractError("era metadata does not match the request snapshot")
        results[era] = result
    if set(results) != set(expected):
        raise ContractError("missing eraGroup")
    return sorted(results.values(), key=lambda result: ERA_COLD_START_INDEX[result.era_group])
