#!/usr/bin/env python3
"""Validate the final per-performance feature CSV offline, or load it in one transaction.

Default: offline dry-run (no DB). --check-target: read-only target summary. --apply: write.
Only the five feature columns of existing performance rows are written; relativeValue,
relativeBinary, performanceEmbedding and every other column and table stay unchanged.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import os
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
from classicfy_backend.performance_features import (  # noqa: E402  (shared keyword rule)
    FEATURE_COLUMNS, performance_keywords,
)

DEFAULT_FEATURES = ROOT / "data" / "import" / "performance_features.csv"
DEFAULT_CATALOG = ROOT / "data" / "import" / "performance.csv"
EXPECTED_ROWS = 5082
REQUIRED_HEADERS = ("performanceID", "compositionID", "eraGroup", *FEATURE_COLUMNS,
                    "energyKeyword", "flexibilityKeyword", "textureKeyword")
KEYWORD_COLUMNS = {"energy": "energyKeyword", "flexibility": "flexibilityKeyword",
                   "texture": "textureKeyword"}
ERAS = {"baroque", "classical_transition", "romantic_impressionist"}
# Everything that must survive the load byte for byte (checked before and after the UPDATE).
PRESERVED_DIGEST = '''SELECT count(*), md5(string_agg(concat_ws('|', "performanceID",
        "relativeValue"::text, "relativeBinary"::text, "performanceEmbedding"::text,
        "compositionID", "eraGroup"), E'\\n' ORDER BY "performanceID"))
    FROM public.performance'''


class ValidationError(Exception):
    pass


@dataclass
class Features:
    values: dict[str, dict[str, float]]   # performanceID -> feature name -> value
    identity: dict[str, tuple[str, str]]  # performanceID -> (compositionID, eraGroup)
    sha256: str
    keyword_counts: dict[str, dict[str, int]]

    def summary(self) -> dict:
        return {"source_rows": len(self.values), "sha256": self.sha256,
                "keyword_counts": self.keyword_counts}


def fail(message: str) -> None:
    raise ValidationError(message)


def read_rows(path: Path) -> tuple[list[dict[str, str]], list[str], str]:
    content = path.read_bytes()
    with io.StringIO(content.decode("utf-8-sig"), newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        headers = list(reader.fieldnames or ())
        rows = list(reader)
    if any(None in row or any(value is None for value in row.values()) for row in rows):
        fail(f"{path.name}: malformed CSV row")
    return rows, headers, hashlib.sha256(content).hexdigest()


def feature_value(text: str, label: str) -> float:
    try:
        value = float(text)
    except ValueError:
        fail(f"{label}: not a number")
    if not math.isfinite(value) or not -1.0 <= value <= 1.0:
        fail(f"{label}: must be a finite number in [-1, 1]")
    return value


def validate(features_path: Path, catalog_path: Path) -> Features:
    rows, headers, checksum = read_rows(features_path)
    missing = [name for name in REQUIRED_HEADERS if name not in headers]
    if missing:
        fail(f"{features_path.name}: missing columns {missing}")
    if len(rows) != EXPECTED_ROWS:
        fail(f"{features_path.name}: expected {EXPECTED_ROWS} rows, found {len(rows)}")
    values, identity = {}, {}
    counts = {axis: {} for axis in KEYWORD_COLUMNS}
    for row in rows:
        performance_id = row["performanceID"]
        if not performance_id or performance_id in values:
            fail(f"{features_path.name}: blank or duplicate performanceID")
        if row["eraGroup"] not in ERAS or not row["compositionID"]:
            fail(f"{performance_id}: invalid compositionID or eraGroup")
        # By column name only; the CSV order is not the relativeValue order.
        parsed = {name: feature_value(row[name], f"{performance_id}.{name}") for name in FEATURE_COLUMNS}
        computed = performance_keywords(parsed)
        for axis, column in KEYWORD_COLUMNS.items():
            given = row[column] or None
            if given != computed[axis]:
                fail(f"{performance_id}: {column} differs from the sign rule")
            key = given or "null"
            counts[axis][key] = counts[axis].get(key, 0) + 1
        values[performance_id] = parsed
        identity[performance_id] = (row["compositionID"], row["eraGroup"])

    catalog_rows, _headers, _sha = read_rows(catalog_path)
    catalog = {row["performanceID"]: (row["compositionID"], row["eraGroup"]) for row in catalog_rows}
    if len(catalog) != len(catalog_rows):
        fail(f"{catalog_path.name}: duplicate performanceID")
    if catalog.keys() != values.keys():
        fail("performanceID set differs from the approved catalog CSV")
    if any(catalog[key] != identity[key] for key in values):
        fail("compositionID or eraGroup differs from the approved catalog CSV")
    return Features(values, identity, checksum, counts)


def connect():
    database_url = os.environ.get("CLASSICFY_DATABASE_URL")
    if not database_url:
        raise ValidationError("CLASSICFY_DATABASE_URL is required for database modes")
    try:
        import psycopg
    except ImportError as exc:
        raise ValidationError("install scripts/load/requirements.txt first") from exc
    return psycopg, psycopg.connect(database_url, connect_timeout=10)


def require_columns(connection) -> None:
    present = {row[0] for row in connection.execute(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = 'performance'").fetchall()}
    if not set(FEATURE_COLUMNS.values()) <= present:
        raise ValidationError("feature columns are missing; apply the performance_features migration first")


def loaded_count_sql() -> str:
    return ("SELECT count(*) FILTER (WHERE " +
            " AND ".join(f'"{column}" IS NOT NULL' for column in FEATURE_COLUMNS.values()) +
            "), count(*) FROM public.performance")


def check_target() -> dict:
    psycopg, connection = connect()
    try:
        with connection, connection.transaction():
            connection.execute("SET TRANSACTION READ ONLY")
            connection.execute("SET LOCAL row_security = off")
            database, role = connection.execute("SELECT current_database(), current_user").fetchone()
            require_columns(connection)
            loaded, total = connection.execute(loaded_count_sql()).fetchone()
            return {"host": connection.info.host, "port": connection.info.port,
                    "database": database, "role": role,
                    "performance_rows": total, "rows_with_features": loaded}
    except psycopg.Error as exc:
        raise ValidationError(f"target inspection failed (SQLSTATE {exc.sqlstate or 'unknown'})") from None


def apply(features: Features) -> dict:
    """All-or-nothing: any mismatch raises inside the transaction, which rolls back."""
    psycopg, connection = connect()
    columns = list(FEATURE_COLUMNS.values())
    try:
        with connection, connection.transaction():
            connection.execute("SET LOCAL row_security = off")
            connection.execute("SELECT pg_advisory_xact_lock(hashtext('classicfy_performance_features_v1'))")
            # Blocks concurrent catalog writes (readers continue) until COMMIT.
            connection.execute("LOCK TABLE public.performance IN SHARE ROW EXCLUSIVE MODE")
            require_columns(connection)
            target = connection.execute(
                'SELECT "performanceID", "compositionID", "eraGroup", ' +
                ", ".join(f'"{column}"' for column in columns) + " FROM public.performance").fetchall()
            for row in target:
                performance_id = row[0]
                if performance_id not in features.values:
                    raise ValidationError(f"{performance_id}: DB performance is not in the feature CSV")
                if (row[1], row[2]) != features.identity[performance_id]:
                    raise ValidationError(f"{performance_id}: DB compositionID or eraGroup differs")
                stored = row[3:]
                expected = [features.values[performance_id][name] for name in FEATURE_COLUMNS]
                if all(value is not None for value in stored) and list(stored) != expected:
                    # Never silently replace a different dataset.
                    raise ValidationError(f"{performance_id}: already holds different feature values")
            before = connection.execute(PRESERVED_DIGEST).fetchone()
            ids = [row[0] for row in target]
            with connection.cursor() as cursor:
                cursor.executemany(
                    "UPDATE public.performance SET " +
                    ", ".join(f'"{column}" = %s' for column in columns) +
                    ' WHERE "performanceID" = %s',
                    [(*(features.values[i][name] for name in FEATURE_COLUMNS), i) for i in ids])
            loaded, total = connection.execute(loaded_count_sql()).fetchone()
            if loaded != total or total != len(ids):
                raise ValidationError(f"expected {len(ids)} loaded rows, found {loaded} of {total}")
            for row in connection.execute(
                    'SELECT "performanceID", ' + ", ".join(f'"{column}"' for column in columns) +
                    " FROM public.performance").fetchall():
                if list(row[1:]) != [features.values[row[0]][name] for name in FEATURE_COLUMNS]:
                    raise ValidationError(f"{row[0]}: stored values differ from the CSV")
            if connection.execute(PRESERVED_DIGEST).fetchone() != before:
                raise ValidationError("existing performance data changed; rolled back")
            return {"updated_rows": len(ids), "csv_rows_not_in_db": len(features.values) - len(ids)}
    except psycopg.Error as exc:
        raise ValidationError(
            f"database error; transaction rolled back (SQLSTATE {exc.sqlstate or 'unknown'})") from None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--features", type=Path, default=DEFAULT_FEATURES,
                        help="final feature CSV (g_features_clip_relative.csv)")
    parser.add_argument("--catalog", type=Path, default=DEFAULT_CATALOG,
                        help="approved performance.csv used for the ID, work and era check")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="write the five feature columns")
    mode.add_argument("--check-target", action="store_true", help="read-only target summary")
    args = parser.parse_args()
    try:
        features = validate(args.features, args.catalog)
        result = {"mode": "dry-run", **features.summary()}
        if args.check_target:
            result = {"mode": "check-target", "target": check_target(), **features.summary()}
        elif args.apply:
            result = {"mode": "applied", **apply(features), **features.summary()}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (OSError, UnicodeError, csv.Error, ValidationError) as exc:
        print(f"performance feature import stopped: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
