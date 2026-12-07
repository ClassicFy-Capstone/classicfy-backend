"""Keyword rule, API field helper and offline loader validation (no database)."""

import csv
import importlib.util
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from classicfy_backend.performance_features import (
    FEATURE_COLUMNS, features_and_keywords, performance_keywords, with_features,
)
from classicfy_backend.schemas.catalog import PerformanceFeatures, PerformanceKeywords

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("feature_loader", ROOT / "scripts/load/performance_features.py")
loader = sys.modules.setdefault("feature_loader", importlib.util.module_from_spec(spec))
if not hasattr(loader, "validate"):
    spec.loader.exec_module(loader)


def features(tempo=0.1, dynamics=0.1, rubato=0.1, articulation=0.1, pedaling=0.1):
    return dict(tempo=tempo, dynamics=dynamics, rubato=rubato, articulation=articulation, pedaling=pedaling)


@pytest.mark.parametrize("values,expected", [
    (features(), {"energy": "역동적인", "flexibility": "밀당하는", "texture": "부드러운"}),
    (features(-0.1, -0.2, -0.3, -0.4, -0.5), {"energy": "차분한", "flexibility": "정석적인", "texture": "또렷한"}),
    (features(tempo=0.1, dynamics=-0.1, articulation=-0.1, pedaling=0.1),
     {"energy": None, "flexibility": "밀당하는", "texture": None}),
    # An exact 0 never picks a side (not stored in the final data, still defined).
    (features(tempo=0.0, rubato=0.0, pedaling=0.0), {"energy": None, "flexibility": None, "texture": None}),
    (features(tempo=-1.0, dynamics=-1.0, rubato=1.0), {"energy": "차분한", "flexibility": "밀당하는", "texture": "부드러운"}),
])
def test_keyword_rule(values, expected):
    assert performance_keywords(values) == expected
    PerformanceKeywords(**expected)  # every produced value is an allowed API value


def test_api_fields_map_columns_by_name_and_null_until_loaded():
    row = {"performanceID": "p", **{column: None for column in FEATURE_COLUMNS.values()}}
    assert features_and_keywords(row) == {"features": None, "keywords": None}
    assert features_and_keywords({"performanceID": "p"}) == {"features": None, "keywords": None}
    row.update({"featureTempo": 0.5, "featureDynamics": 0.25, "featureRubato": -0.1,
                "featureArticulation": -0.2, "featurePedaling": -0.3})
    result = with_features(row)
    assert result == {"performanceID": "p",
                      "features": {"tempo": 0.5, "dynamics": 0.25, "rubato": -0.1,
                                   "articulation": -0.2, "pedaling": -0.3},
                      "keywords": {"energy": "역동적인", "flexibility": "정석적인", "texture": "또렷한"}}
    row["featurePedaling"] = None  # never a partial vector
    assert features_and_keywords(row) == {"features": None, "keywords": None}


@pytest.mark.parametrize("bad", [1.0001, -1.5, float("nan"), float("inf")])
def test_feature_schema_rejects_out_of_range(bad):
    with pytest.raises(ValidationError):
        PerformanceFeatures(**features(rubato=bad))
    with pytest.raises(ValidationError):
        PerformanceKeywords(energy="빠른", flexibility=None, texture=None)


HEADER = ["performanceID", "compositionID", "eraGroup", "tempo", "rubato", "dynamics",
          "articulation", "pedaling", "energyKeyword", "flexibilityKeyword", "textureKeyword", "extra"]


def write_sources(tmp_path, rows, catalog_rows=None):
    features_path, catalog_path = tmp_path / "features.csv", tmp_path / "performance.csv"
    with features_path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(HEADER)
        writer.writerows(rows)
    with catalog_path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["performanceID", "compositionID", "eraGroup"])
        writer.writerows(catalog_rows if catalog_rows is not None else [row[:3] for row in rows])
    return features_path, catalog_path


def good_row(n):
    # CSV order is tempo, rubato, dynamics, ...; the loader must map by name.
    return [f"performance_{n}", "composition_1", "baroque", "0.5", "-0.25", "0.75", "-0.1", "-0.2",
            "역동적인", "정석적인", "또렷한", "x"]


@pytest.fixture
def two_rows(monkeypatch):
    monkeypatch.setattr(loader, "EXPECTED_ROWS", 2)
    return [good_row(1), good_row(2)]


def test_loader_validates_and_maps_by_column_name(tmp_path, two_rows):
    result = loader.validate(*write_sources(tmp_path, two_rows))
    assert result.values["performance_1"] == {"tempo": 0.5, "dynamics": 0.75, "rubato": -0.25,
                                              "articulation": -0.1, "pedaling": -0.2}
    assert result.keyword_counts["energy"] == {"역동적인": 2}


@pytest.mark.parametrize("change,message", [
    (lambda rows: rows[1].__setitem__(0, "performance_1"), "duplicate"),
    (lambda rows: rows[1].__setitem__(3, "1.5"), "[-1, 1]"),
    (lambda rows: rows[1].__setitem__(3, "nan"), "[-1, 1]"),
    (lambda rows: rows[1].__setitem__(5, ""), "not a number"),
    (lambda rows: rows[1].__setitem__(8, "차분한"), "energyKeyword"),
    (lambda rows: rows[1].__setitem__(10, ""), "textureKeyword"),
    (lambda rows: rows[1].__setitem__(2, "modern"), "eraGroup"),
    (lambda rows: rows.pop(), "expected 2 rows"),
])
def test_loader_rejects_bad_feature_rows(tmp_path, two_rows, change, message):
    change(two_rows)
    with pytest.raises(loader.ValidationError, match=message.replace("[", r"\[").replace("]", r"\]")):
        loader.validate(*write_sources(tmp_path, two_rows))


@pytest.mark.parametrize("catalog_rows,message", [
    ([["performance_1", "composition_1", "baroque"], ["performance_3", "composition_1", "baroque"]], "ID set"),
    ([["performance_1", "composition_1", "baroque"], ["performance_2", "composition_9", "baroque"]], "compositionID"),
    ([["performance_1", "composition_1", "baroque"], ["performance_2", "composition_1", "classical_transition"]], "eraGroup"),
])
def test_loader_rejects_catalog_mismatch(tmp_path, two_rows, catalog_rows, message):
    with pytest.raises(loader.ValidationError, match=message):
        loader.validate(*write_sources(tmp_path, two_rows, catalog_rows))
