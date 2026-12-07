"""Pure ranking and status logic for the recommendation API (no DB, HTTP or scheduler access).

Cosine similarity uses the real norms of both vectors; vectors are validated (64 finite
numbers, non-zero, |L2 norm - 1| <= 0.001) but never normalized or repaired. A candidate or
user vector that fails validation is reported, never silently corrected.
"""

import math
from dataclasses import dataclass
from typing import Any, Sequence

from classicfy_backend.performance_features import features_and_keywords
from classicfy_backend.repositories.embeddings import SnapshotDataError, parse_vector
from classicfy_backend.repositories.recommendations import RecommendationData
from classicfy_backend.schemas.recommendations import RecommendationResponse
from classicfy_backend.services.embedding_scheduler import UserStateSnapshot

SIMILARITY_DIGITS = 6
PERFORMANCE_FIELDS = (
    "performanceID", "artistID", "artistName", "albumName", "eraGroup", "youtubeVideoID",
    "clipStartSeconds", "clipEndSeconds", "fullDurationSeconds",
)


def usable_vector(value: Any) -> list[float] | None:
    """Validated vector, or None for NULL / malformed / zero / wrong-dimension / unnormalized input."""
    if value is None:
        return None
    try:
        return parse_vector(value)
    except SnapshotDataError:
        return None


def cosine_similarity(left: Sequence[float], right: Sequence[float]) -> float:
    """dot / (|left| * |right|) with exact summation; the actual norms are used."""
    dot = math.fsum(a * b for a, b in zip(left, right))
    norms = math.sqrt(math.fsum(a * a for a in left)) * math.sqrt(math.fsum(b * b for b in right))
    similarity = dot / norms
    # Mathematically |cos| <= 1; only floating-point rounding can exceed it, by ~1e-16.
    return max(-1.0, min(1.0, similarity))


def rank_candidates(
    user_vector: Sequence[float], candidates: Sequence[dict], composition_era: str,
) -> list[tuple[dict, int | None, float | None]]:
    """Order candidates: ranked first (similarity desc, performanceID asc), then unrankable ones.

    Unrankable = NULL / invalid vector or a performance whose era differs from the work's.
    They keep their incoming (catalog) order. Ranks are computed on the exact float values.
    """
    scored: list[tuple[float, dict]] = []
    unranked: list[dict] = []
    seen: set[str] = set()
    for row in candidates:
        if row["performanceID"] in seen:
            continue
        seen.add(row["performanceID"])
        vector = usable_vector(row.get("embedding")) if row.get("eraGroup") == composition_era else None
        if vector is None:
            unranked.append(row)
        else:
            scored.append((cosine_similarity(user_vector, vector), row))
    scored.sort(key=lambda pair: (-pair[0], pair[1]["performanceID"]))
    ordered: list[tuple[dict, int | None, float | None]] = [
        (row, position, score) for position, (score, row) in enumerate(scored, start=1)
    ]
    ordered.extend((row, None, None) for row in unranked)
    return ordered


def decide_freshness(state: UserStateSnapshot | None, request_version: int) -> str:
    """Freshness of the stored embeddings relative to the DB requestVersion read in the same request.

    `state` must have been read BEFORE the DB snapshot: a version can only be reported
    computed if it was already stored when the snapshot was taken, so racing completions can
    only make the answer more conservative, never wrongly "confirmed".
    """
    if state is None:
        return "unknown"
    if state.done_version == request_version:
        return "confirmed_current"
    if state.failed_version is not None and state.failed_version >= request_version:
        return "refresh_failed"
    if state.running and state.latest_version >= request_version:
        return "refreshing"
    return "unknown"


@dataclass(frozen=True)
class RecommendationOutcome:
    response: RecommendationResponse
    refresh_wanted: bool  # caller may ask the scheduler to refresh (after the DB transaction ended)


def build_recommendation(
    composition_id: str, data: RecommendationData, state: UserStateSnapshot | None, scheduler_active: bool,
) -> RecommendationOutcome:
    freshness = decide_freshness(state, data.request_version) if scheduler_active else "unknown"
    refresh_wanted = scheduler_active and freshness == "unknown" and data.has_any_taste_input

    reason: str | None = None
    user_vector: list[float] | None = None
    if data.composition_era is None:
        reason = "era_unavailable"
    elif not data.era_has_taste_input:
        reason = "no_taste_input"  # leftover embedding rows without current input are ignored
    elif data.user_embedding is None:
        reason = "not_computed"
    else:
        user_vector = usable_vector(data.user_embedding)
        if user_vector is None:
            reason = "invalid_embedding"

    ordered: list[tuple[dict, int | None, float | None]]
    if user_vector is not None:
        ordered = rank_candidates(user_vector, data.candidates, data.composition_era)
        if not any(rank is not None for _row, rank, _score in ordered):
            reason = "no_rankable_candidates"
    else:
        ordered = [(row, None, None) for row in data.candidates]
    if reason is not None:
        ordered = [(row, None, None) for row, _rank, _score in ordered]

    # Never claim freshness for an embedding that does not exist or was not usable.
    if freshness == "confirmed_current" and reason in ("no_taste_input", "era_unavailable",
                                                       "not_computed", "invalid_embedding"):
        freshness = "unknown"

    items = []
    for row, rank, score in ordered:
        item = {field: row[field] for field in PERFORMANCE_FIELDS}
        item.update(features_and_keywords(row))  # display data only; never used for ranking
        item["rank"] = rank
        # "+ 0.0" turns -0.0 into 0.0 after rounding.
        item["similarityScore"] = None if score is None else round(score, SIMILARITY_DIGITS) + 0.0
        items.append(item)
    ranked = sum(1 for item in items if item["rank"] is not None)
    response = RecommendationResponse.model_validate({
        "compositionID": composition_id, "eraGroup": data.composition_era,
        "personalizationStatus": "unavailable" if reason else "personalized",
        "unavailableReason": reason, "embeddingFreshness": freshness,
        "total": len(items), "rankedCount": ranked, "items": items,
    })
    return RecommendationOutcome(response, refresh_wanted)
