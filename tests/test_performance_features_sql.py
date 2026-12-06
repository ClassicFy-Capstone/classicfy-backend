"""Feature migration, all-or-nothing loader and API fields on an isolated PostgreSQL database.

Reuses the catalog SQL fixture (catalog tables from the initial migration plus every later
migration, six seeded performances). Skipped unless CLASSICFY_TEST_DATABASE_URL is set.
"""

import os

import psycopg
import pytest

from test_catalog_sql import sql_client  # noqa: F401  (fixture)
from test_performance_features import HEADER, loader, write_sources

DB_IDS = {"r0": "c1", "r1": "c1", "r2": "c1", "r3": "c2", "r4": "c3", "r5": "c5"}
ERA = {"c1": "romantic_impressionist", "c2": "romantic_impressionist", "c3": "baroque",
       "c5": "romantic_impressionist"}
# Step 3 of docs/performance-features.md, run only after a complete load.
NOT_NULL_SQL = 'ALTER TABLE public.performance ' + ", ".join(
    f'ALTER COLUMN "{column}" SET NOT NULL' for column in loader.FEATURE_COLUMNS.values())


def csv_row(performance_id, composition_id, era, tempo, rubato, dynamics, articulation, pedaling):
    values = dict(tempo=tempo, rubato=rubato, dynamics=dynamics, articulation=articulation, pedaling=pedaling)
    keywords = loader.performance_keywords(values)
    return [performance_id, composition_id, era, *(repr(v) for v in (tempo, rubato, dynamics, articulation, pedaling)),
            keywords["energy"] or "", keywords["flexibility"] or "", keywords["texture"] or "", ""]


def source_rows():
    rows = [csv_row(pid, cid, ERA[cid], 0.1 * (i + 1), -0.123456, 0.05 * (i + 1), -0.5, -0.25 + i * 0.1)
            for i, (pid, cid) in enumerate(sorted(DB_IDS.items()))]
    # In the source data but not in the DB (like the 962 non-matched performances).
    rows.append(csv_row("r9", "c9", "baroque", -1.0, 1.0, -0.999999, 0.5, 0.5))
    return rows


@pytest.fixture
def feature_db(sql_client, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setattr(loader, "EXPECTED_ROWS", 7)
    url = os.environ["CLASSICFY_TEST_DATABASE_URL"]
    return sql_client, url, tmp_path


def preserved(url):
    with psycopg.connect(url) as connection:
        return connection.execute(loader.PRESERVED_DIGEST).fetchone()


def loaded(url):
    with psycopg.connect(url) as connection:
        return connection.execute(loader.loaded_count_sql()).fetchone()


def test_apis_keep_working_before_load(feature_db):
    client, url, _ = feature_db
    assert loaded(url) == (0, 6)
    listing = client.get("/api/v1/compositions/c1/performances")
    assert listing.status_code == 200
    assert all(item["features"] is None and item["keywords"] is None for item in listing.json()["items"])
    detail = client.get("/api/v1/performances/r1").json()
    assert detail["features"] is None and detail["keywords"] is None
    assert detail["relativeValue"] == [-3.2, 2.1, 0.0, 1.4, -0.05]
    with psycopg.connect(url) as connection:  # NOT NULL must wait for a complete load
        with pytest.raises(psycopg.errors.NotNullViolation):
            connection.execute(NOT_NULL_SQL)


@pytest.mark.parametrize("assignment", [
    '"featureTempo" = 0.5',                                        # partial vector
    '"featureTempo" = 1.5, "featureDynamics" = 0, "featureRubato" = 0, '
    '"featureArticulation" = 0, "featurePedaling" = 0',             # out of range
    '"featureTempo" = \'NaN\', "featureDynamics" = 0, "featureRubato" = 0, '
    '"featureArticulation" = 0, "featurePedaling" = 0',             # not finite
])
def test_constraints_reject_partial_or_invalid_values(feature_db, assignment):
    _client, url, _ = feature_db
    with psycopg.connect(url) as connection:
        with pytest.raises(psycopg.errors.CheckViolation):
            connection.execute(f'UPDATE public.performance SET {assignment} WHERE "performanceID" = \'r1\'')


def test_apply_loads_every_row_and_apis_return_features(feature_db):
    client, url, tmp_path = feature_db
    before = preserved(url)
    features = loader.validate(*write_sources(tmp_path, source_rows()))
    assert loader.apply(features) == {"updated_rows": 6, "csv_rows_not_in_db": 1}
    assert loaded(url) == (6, 6)
    assert preserved(url) == before  # relative arrays, embeddings, IDs unchanged
    with psycopg.connect(url) as connection:
        stored = connection.execute('SELECT "featureRubato", "featureTempo" FROM public.performance '
                                    'WHERE "performanceID" = \'r1\'').fetchone()
    assert stored == (-0.123456, features.values["r1"]["tempo"])

    detail = client.get("/api/v1/performances/r1").json()
    assert detail["features"] == features.values["r1"]
    assert detail["keywords"] == loader.performance_keywords(features.values["r1"])
    assert detail["relativeBinary"] == [-1, 1, 0, 1, -1]
    items = client.get("/api/v1/compositions/c1/performances").json()["items"]
    assert [item["performanceID"] for item in items] == ["r0", "r1", "r2"]  # artist, ID order unchanged
    for item in items:
        assert item["features"] == features.values[item["performanceID"]]
        assert item["keywords"] == loader.performance_keywords(item["features"])
    # A repeated load of the same file changes nothing and still succeeds.
    assert loader.apply(features)["updated_rows"] == 6
    assert preserved(url) == before
    with psycopg.connect(url) as connection:
        connection.execute(NOT_NULL_SQL)  # step 3 succeeds once everything is loaded


@pytest.mark.parametrize("break_source,message", [
    (lambda rows: rows.__setitem__(0, csv_row("r0", "c2", "romantic_impressionist", 0.1, 0.1, 0.1, 0.1, 0.1)),
     "compositionID or eraGroup differs"),
    (lambda rows: rows.__setitem__(5, csv_row("r8", "c5", "romantic_impressionist", 0.1, 0.1, 0.1, 0.1, 0.1)),
     "not in the feature CSV"),
])
def test_apply_mismatch_writes_nothing(feature_db, break_source, message):
    _client, url, tmp_path = feature_db
    rows = source_rows()
    break_source(rows)
    features = loader.validate(*write_sources(tmp_path, rows))
    before = preserved(url)
    with pytest.raises(loader.ValidationError, match=message):
        loader.apply(features)
    assert loaded(url) == (0, 6)
    assert preserved(url) == before


def test_apply_never_replaces_a_different_dataset(feature_db):
    _client, url, tmp_path = feature_db
    loader.apply(loader.validate(*write_sources(tmp_path, source_rows())))
    with psycopg.connect(url) as connection:
        first = connection.execute('SELECT * FROM public.performance ORDER BY "performanceID"').fetchall()
    changed = source_rows()
    changed[2] = csv_row("r2", "c1", ERA["c1"], -0.9, 0.9, -0.9, 0.9, 0.9)
    with pytest.raises(loader.ValidationError, match="already holds different feature values"):
        loader.apply(loader.validate(*write_sources(tmp_path, changed)))
    with psycopg.connect(url) as connection:
        assert connection.execute('SELECT * FROM public.performance ORDER BY "performanceID"').fetchall() == first


def test_header_constant_matches_final_csv_order():
    # The real CSV puts rubato before dynamics; the fixtures use the same order on purpose.
    assert HEADER[3:8] == ["tempo", "rubato", "dynamics", "articulation", "pedaling"]
