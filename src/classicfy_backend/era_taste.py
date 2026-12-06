"""Per-era user taste from the signs of the five performance features (eraKeyword).

Separate from the 64-dimensional recommendation embedding: it never changes that vector, the
AI request or ranking. It mirrors the embedding aggregation order (docs/ai-embedding-integration.md):

1. Performance: each named feature -> sign (-1, 0, +1).
2. Work: arithmetic mean of the liked performances' sign vectors (not re-signed).
3. Recency: works ordered by their latest like (newest first; ties by compositionID ascending),
   weight 0.95**r with r starting at 0, weighted mean = sum(w * v) / sum(w).
4. A/B mix: A/B only when no liked work, 0.3 * A/B + 0.7 * likes with exactly one liked work,
   likes only otherwise (two or more works, or no A/B). No L2 normalization.
5. Keywords: the shared rule of performance_features.performance_keywords on the aggregate.

All arithmetic is exact (fractions.Fraction): signs are integers and 0.95 = 19/20, so values that
cancel out are exactly 0 and never produce a keyword through rounding. No threshold is applied.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction

from classicfy_backend.eras import ERA_COLD_START_INDEX
from classicfy_backend.performance_features import FEATURE_COLUMNS, performance_keywords

FEATURE_NAMES: tuple[str, ...] = tuple(FEATURE_COLUMNS)  # tempo, dynamics, rubato, articulation, pedaling
KEYWORD_AXES: tuple[str, ...] = ("energy", "flexibility", "texture")  # eraKeyword inner order
RECENCY_DECAY = Fraction(19, 20)
AB_WEIGHT_ONE_WORK = Fraction(3, 10)
EMPTY_ERA: tuple[None, None, None] = (None, None, None)

SignVector = dict[str, Fraction]
EraKeywords = tuple[str | None, str | None, str | None]


class AbSelectionError(Exception):
    """abInitialEmbedding does not match exactly one approved option (data anomaly)."""


def sign(value: float) -> int:
    return 1 if value > 0 else -1 if value < 0 else 0


def sign_vector(features: Mapping[str, float]) -> SignVector:
    """Signs by feature *name*; a missing feature raises KeyError (never guessed)."""
    return {name: Fraction(sign(features[name])) for name in FEATURE_NAMES}


def _mean(vectors: Sequence[SignVector], weights: Sequence[Fraction] | None = None) -> SignVector:
    weights = weights if weights is not None else [Fraction(1)] * len(vectors)
    total = sum(weights, Fraction(0))
    return {name: sum((w * v[name] for w, v in zip(weights, vectors)), Fraction(0)) / total
            for name in FEATURE_NAMES}


@dataclass(frozen=True)
class LikedSign:
    performance_id: str
    composition_id: str
    created_at: datetime
    signs: SignVector


def like_aggregate(likes: Sequence[LikedSign]) -> tuple[SignVector, int] | None:
    """Recency-weighted mean of per-work means; returns (aggregate, work count)."""
    if not likes:
        return None
    works: dict[str, list[LikedSign]] = {}
    for like in likes:
        works.setdefault(like.composition_id, []).append(like)
    ordered = sorted(works.items(), key=lambda item: item[0])  # compositionID ascending ...
    ordered.sort(key=lambda item: max(like.created_at for like in item[1]), reverse=True)  # ... stable
    vectors = [_mean([like.signs for like in group]) for _, group in ordered]
    weights = [RECENCY_DECAY ** rank for rank in range(len(vectors))]
    return _mean(vectors, weights), len(vectors)


def era_aggregate(ab_signs: SignVector | None, likes: Sequence[LikedSign]) -> SignVector | None:
    """Final aggregate for one era, or None when the era has no input."""
    liked = like_aggregate(likes)
    if liked is None:
        return dict(ab_signs) if ab_signs is not None else None
    aggregate, work_count = liked
    if ab_signs is None or work_count >= 2:
        return aggregate
    return {name: AB_WEIGHT_ONE_WORK * ab_signs[name] + (1 - AB_WEIGHT_ONE_WORK) * aggregate[name]
            for name in FEATURE_NAMES}


def era_keywords(aggregate: SignVector | None) -> EraKeywords:
    if aggregate is None:
        return EMPTY_ERA
    keywords = performance_keywords(aggregate)
    return tuple(keywords[axis] for axis in KEYWORD_AXES)  # type: ignore[return-value]


def recover_ab_selection(ab_initial: Sequence[float], candidates: Mapping[str, Sequence[float]]) -> str:
    """The approved option whose performanceEmbedding equals abInitialEmbedding exactly.

    Cold Start copies the selected option's stored vector, so equality is exact. Exactly one
    match is required; zero or several matches raise AbSelectionError (no nearest-match guess).
    """
    target = [float(value) for value in ab_initial]
    matches = [performance_id for performance_id, vector in candidates.items()
               if [float(value) for value in vector] == target]
    if len(matches) != 1:
        raise AbSelectionError(f"{len(matches)} approved options match")
    return matches[0]


def era_keyword_array(per_era: Mapping[str, EraKeywords]) -> list[list[str | None]]:
    """eraKeyword value: eras in isEraColdStart order, axes energy/flexibility/texture."""
    return [list(per_era.get(era, EMPTY_ERA)) for era in ERA_COLD_START_INDEX]


def merge_era_keywords(current: object, updates: Mapping[str, EraKeywords]) -> list[list[str | None]]:
    """Apply per-era updates to a stored eraKeyword (NULL counts as all-null eras).

    Raises ValueError for a stored value that is not a 3 x 3 array of allowed keywords/NULL.
    """
    base = {era: EMPTY_ERA for era in ERA_COLD_START_INDEX}
    if current is not None:
        if not valid_era_keyword(current):
            raise ValueError("stored eraKeyword is malformed")
        base = {era: tuple(current[index]) for era, index in ERA_COLD_START_INDEX.items()}
    base.update(updates)
    return era_keyword_array(base)


_ALLOWED = (
    {"역동적인", "차분한", None},
    {"밀당하는", "정석적인", None},
    {"부드러운", "또렷한", None},
)


def valid_era_keyword(value: object) -> bool:
    return (isinstance(value, list) and len(value) == 3
            and all(isinstance(row, list) and len(row) == 3
                    and all((item is None or isinstance(item, str)) and item in allowed
                            for item, allowed in zip(row, _ALLOWED)) for row in value))


def snapshot_keywords(snapshot) -> dict[str, EraKeywords | None]:
    """eraKeyword updates for one Snapshot (schemas.ai.Snapshot), era by era.

    - era without any input (no A/B, no likes): EMPTY_ERA, i.e. cleared;
    - era whose input is incomplete (a liked performance without loaded features, or an A/B
      selection that cannot be recovered exactly): None, i.e. "do not touch the stored value";
    - otherwise the computed keywords.
    """
    updates: dict[str, EraKeywords | None] = {}
    for era in ERA_COLD_START_INDEX:
        if era not in snapshot.target_eras:
            updates[era] = EMPTY_ERA
            continue
        likes = [like for like in snapshot.likes if like.era_group == era]
        if any(like.features is None for like in likes):
            updates[era] = None
            continue
        ab_signs = None
        if era in snapshot.ab_profiles:
            selected = snapshot.ab_features.get(era)
            if selected is None:
                updates[era] = None
                continue
            ab_signs = sign_vector(selected)
        updates[era] = era_keywords(era_aggregate(ab_signs, [
            LikedSign(like.performance_id, like.composition_id, like.created_at, sign_vector(like.features))
            for like in likes]))
    return updates


def summarize(per_era: Iterable[EraKeywords]) -> int:
    """Number of non-null axes (used by the backfill report)."""
    return sum(item is not None for era in per_era for item in era)
