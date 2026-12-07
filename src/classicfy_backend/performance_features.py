"""Per-performance style features and the keywords derived from their signs.

The five features come from the final relative dataset (`g_features_clip_relative.csv`, see
docs/performance-features.md): finite numbers in [-1, 1], one DB column each, always mapped by
name. Keywords are never stored; every API and the loader compute them here.
"""

from collections.abc import Mapping
from typing import Any

# Feature name -> performance column. Names, not positions: the CSV order (tempo, rubato,
# dynamics, ...) differs from the relativeValue array order (tempo, dynamics, rubato, ...).
FEATURE_COLUMNS: dict[str, str] = {
    "tempo": "featureTempo",
    "dynamics": "featureDynamics",
    "rubato": "featureRubato",
    "articulation": "featureArticulation",
    "pedaling": "featurePedaling",
}
FEATURE_SELECT = ", ".join(f'p."{column}"' for column in FEATURE_COLUMNS.values())

ENERGY_HIGH, ENERGY_LOW = "역동적인", "차분한"
FLEXIBILITY_HIGH, FLEXIBILITY_LOW = "밀당하는", "정석적인"
TEXTURE_SMOOTH, TEXTURE_CLEAR = "부드러운", "또렷한"


def _pair(first: float, second: float, both_positive: str, both_negative: str) -> str | None:
    if first > 0 and second > 0:
        return both_positive
    if first < 0 and second < 0:
        return both_negative
    return None


def performance_keywords(features: Mapping[str, float]) -> dict[str, str | None]:
    """Keywords of one performance; an axis without a clear sign is None (never the opposite)."""
    rubato = features["rubato"]
    return {
        "energy": _pair(features["tempo"], features["dynamics"], ENERGY_HIGH, ENERGY_LOW),
        "flexibility": FLEXIBILITY_HIGH if rubato > 0 else FLEXIBILITY_LOW if rubato < 0 else None,
        "texture": _pair(features["articulation"], features["pedaling"], TEXTURE_SMOOTH, TEXTURE_CLEAR),
    }


def features_and_keywords(row: Mapping[str, Any]) -> dict[str, dict | None]:
    """API fields for a DB row that selected FEATURE_SELECT.

    Both are None until the features are loaded (the five columns are NULL together); a row
    without the columns is treated the same way.
    """
    values = {name: row.get(column) for name, column in FEATURE_COLUMNS.items()}
    if any(value is None for value in values.values()):
        return {"features": None, "keywords": None}
    features = {name: float(value) for name, value in values.items()}
    return {"features": features, "keywords": performance_keywords(features)}


def with_features(row: Mapping[str, Any]) -> dict[str, Any]:
    """Copy of [row] with the raw feature columns replaced by `features` and `keywords`."""
    result = {key: value for key, value in row.items() if key not in FEATURE_COLUMNS.values()}
    result.update(features_and_keywords(row))
    return result
