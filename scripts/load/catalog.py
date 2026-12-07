#!/usr/bin/env python3
"""Validate the AI catalog offline, or load it once in a single transaction."""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import os
import re
import struct
import sys
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DATA_DIR = ROOT / "data" / "import"
ERAS = {"baroque", "classical_transition", "romantic_impressionist"}
EXPECTED_COUNTS = {"composer": 16, "artist": 49, "composition": 479, "performance": 5082}
EXPECTED_STATUSES = {
    "matched_auto": 4120,
    "review_required": 443,
    "video_unavailable": 465,
    "failed": 54,
}
# Must stay in sync with cold_start_questions.py: the current A/B options and the previous
# ones (kept so existing A/B records can still be recovered). All must be loaded.
COLD_START_IDS = {
    # current questions
    "performance_2686",
    "performance_2689",
    "performance_6523",
    "performance_6539",
    "performance_1391",
    "performance_1392",
    # previous questions (restore only)
    "performance_2075",
    "performance_2077",
    "performance_5753",
    "performance_5755",
    "performance_206",
    "performance_220",
}
HEADERS = {
    "composer": ("composerID", "name"),
    "artist": ("artistID", "name"),
    "composition": ("compositionID", "title", "eraGroup", "composerID", "groupID"),
    "performance": (
        "performanceID", "sourcePerformanceID", "clipStartSeconds",
        "clipEndSeconds", "fullDurationSeconds", "performanceEmbedding",
        "compositionID", "artistID", "eraGroup", "trackTitle",
        "sourceClipStartSeconds", "sourceClipEndSeconds",
        "sourceTrackDurationSeconds", "youtubeVideoID", "youtubeURL",
        "youtubeStartURL", "youtubeEmbedURL", "youtubeMatchStatus",
        "youtubeHumanVerified", "youtubeReviewReasons", "albumName",
        "relativeValue", "relativeBinary",
    ),
}
DB_COLUMNS = {
    "composer": ("composerID", "name"),
    "artist": ("artistID", "name"),
    "composition": ("compositionID", "title", "eraGroup", "composerID"),
    "performance": (
        "performanceID", "sourcePerformanceID", "clipStartSeconds",
        "clipEndSeconds", "fullDurationSeconds", "performanceEmbedding",
        "compositionID", "artistID", "eraGroup", "albumName",
        "relativeBinary", "relativeValue", "youtubeVideoID",
    ),
}


# Added by 20261205000000_performance_features.sql and loaded by performance_features.py;
# this script never writes them (the columns stay NULL after a catalog load).
FEATURE_DB_COLUMNS = (
    "featureTempo", "featureDynamics", "featureRubato", "featureArticulation", "featurePedaling",
)


class ValidationError(Exception):
    pass


@dataclass
class Catalog:
    rows: dict[str, list[tuple]]
    counts: dict[str, int]
    statuses: dict[str, int]
    sha256: dict[str, str]

    def summary(self) -> dict:
        return {
            "source_rows": self.counts,
            "youtube_statuses": self.statuses,
            "load_rows": {name: len(rows) for name, rows in self.rows.items()},
            "load_total": sum(len(rows) for rows in self.rows.values()),
            "cold_start_ids": sorted(COLD_START_IDS),
            "sha256": self.sha256,
        }


def fail(label: str, message: str) -> None:
    raise ValidationError(f"{label}: {message}")


def read_csv(data_dir: Path, table: str) -> tuple[list[dict[str, str]], str]:
    path = data_dir / f"{table}.csv"
    content = path.read_bytes()
    checksum = hashlib.sha256(content).hexdigest()
    with io.StringIO(content.decode("utf-8-sig"), newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        if tuple(reader.fieldnames or ()) != HEADERS[table]:
            fail(table, "CSV header differs from the approved import package")
        rows = list(reader)
    if any(None in row or any(value is None for value in row.values()) for row in rows):
        fail(table, "malformed CSV row")
    if len(rows) != EXPECTED_COUNTS[table]:
        fail(table, f"expected {EXPECTED_COUNTS[table]} rows, found {len(rows)}")
    return rows, checksum


def required(row: dict[str, str], column: str, label: str) -> str:
    value = row[column]
    if not value or value != value.strip():
        fail(label, f"{column} is blank or has surrounding whitespace")
    return value


def numeric(value: str, label: str, column: str) -> Decimal | None:
    if value == "":
        return None
    try:
        number = Decimal(value)
    except InvalidOperation:
        fail(label, f"{column} is not numeric")
    if not number.is_finite() or number < 0 or number >= 100_000_000:
        fail(label, f"{column} is outside numeric(12,4)")
    if number != number.quantize(Decimal("0.0001")):
        fail(label, f"{column} has more than four decimal places")
    return number


def finite_float(value: str, label: str, column: str) -> float | None:
    if value == "":
        return None
    try:
        number = float(value)
    except ValueError:
        fail(label, f"{column} is not numeric")
    if not math.isfinite(number) or number < 0:
        fail(label, f"{column} is not a finite nonnegative number")
    return number


def json_array(value: str, label: str, column: str, length: int) -> list:
    try:
        result = json.loads(value)
    except (ValueError, TypeError):
        fail(label, f"{column} is not a JSON array")
    if not isinstance(result, list) or len(result) != length:
        fail(label, f"{column} must have {length} elements")
    return result


def real_values(values: list, label: str, column: str) -> list[float]:
    result = []
    for value in values:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            fail(label, f"{column} contains a nonnumeric element")
        number = float(value)
        if not math.isfinite(number):
            fail(label, f"{column} contains a nonfinite element")
        try:
            stored = struct.unpack("!f", struct.pack("!f", number))[0]
        except OverflowError:
            fail(label, f"{column} contains a value outside float32 range")
        if not math.isfinite(stored):
            fail(label, f"{column} contains a value outside float32 range")
        result.append(number)
    return result


def validate(data_dir: Path) -> Catalog:
    source = {}
    sha256 = {}
    for table in EXPECTED_COUNTS:
        source[table], sha256[table] = read_csv(data_dir, table)

    loaded: dict[str, list[tuple]] = {table: [] for table in EXPECTED_COUNTS}
    ids: dict[str, set[str]] = {}
    for table, key in (
        ("composer", "composerID"), ("artist", "artistID"),
        ("composition", "compositionID"), ("performance", "performanceID"),
    ):
        seen = set()
        for number, row in enumerate(source[table], 2):
            label = f"{table}.csv row {number}"
            identifier = required(row, key, label)
            if not re.fullmatch(rf"{table}_[0-9]+", identifier):
                fail(label, f"invalid {key}")
            if identifier in seen:
                fail(label, f"duplicate {key}: {identifier}")
            seen.add(identifier)
        ids[table] = seen

    for table in ("composer", "artist"):
        key = f"{table}ID"
        for number, row in enumerate(source[table], 2):
            label = f"{table}.csv row {number}"
            loaded[table].append((row[key], required(row, "name", label)))

    composition_eras = {}
    for number, row in enumerate(source["composition"], 2):
        label = f"composition.csv row {number}"
        composer_id = required(row, "composerID", label)
        era = required(row, "eraGroup", label)
        if composer_id not in ids["composer"]:
            fail(label, "composerID does not reference composer.csv")
        if era not in ERAS:
            fail(label, "invalid eraGroup")
        if row["groupID"] != "":
            fail(label, "groupID is not represented in the approved schema")
        composition_eras[row["compositionID"]] = era
        loaded["composition"].append(
            (row["compositionID"], required(row, "title", label), era, composer_id)
        )

    statuses: Counter[str] = Counter()
    selected_ids = set()
    for number, row in enumerate(source["performance"], 2):
        label = f"performance.csv row {number}"
        performance_id = row["performanceID"]
        composition_id = required(row, "compositionID", label)
        artist_id = required(row, "artistID", label)
        if composition_id not in ids["composition"] or artist_id not in ids["artist"]:
            fail(label, "compositionID or artistID has no catalog reference")
        era = required(row, "eraGroup", label)
        if era not in ERAS or era != composition_eras[composition_id]:
            fail(label, "eraGroup is invalid or differs from composition.csv")
        status = required(row, "youtubeMatchStatus", label)
        if status not in EXPECTED_STATUSES:
            fail(label, "unknown youtubeMatchStatus")
        statuses[status] += 1
        start = numeric(row["clipStartSeconds"], label, "clipStartSeconds")
        end = numeric(row["clipEndSeconds"], label, "clipEndSeconds")
        duration = finite_float(row["fullDurationSeconds"], label, "fullDurationSeconds")
        if status in {"matched_auto", "review_required"}:
            if start is None or end is None or duration is None:
                fail(label, "matched video lacks timeline data")
            if not (start < end and float(end) <= duration):
                fail(label, "invalid YouTube timeline")
        elif any(value is not None for value in (start, end, duration)):
            fail(label, "unavailable video unexpectedly has timeline data")
        embedding = real_values(
            json_array(row["performanceEmbedding"], label, "performanceEmbedding", 64),
            label, "performanceEmbedding",
        )
        relative_value = real_values(
            json_array(row["relativeValue"], label, "relativeValue", 5),
            label, "relativeValue",
        )
        relative_binary = json_array(row["relativeBinary"], label, "relativeBinary", 5)
        if any(type(value) is not int or value not in (-1, 0, 1) for value in relative_binary):
            fail(label, "relativeBinary must contain only -1, 0, or 1")
        if any(
            (1 if value > 0 else -1 if value < 0 else 0) != sign
            for value, sign in zip(relative_value, relative_binary)
        ):
            fail(label, "relativeBinary differs from relativeValue signs")
        if status == "matched_auto":
            selected_ids.add(performance_id)
            loaded["performance"].append((
                performance_id, required(row, "sourcePerformanceID", label),
                start, end, duration, json.dumps(embedding, separators=(",", ":")),
                composition_id, artist_id, era, required(row, "albumName", label),
                relative_binary, relative_value, required(row, "youtubeVideoID", label),
            ))
    if dict(statuses) != EXPECTED_STATUSES:
        fail("performance", f"unexpected status counts: {dict(statuses)}")
    missing_cold = COLD_START_IDS - selected_ids
    if missing_cold:
        fail("performance", f"cold-start IDs excluded: {sorted(missing_cold)}")
    return Catalog(
        rows=loaded,
        counts={name: len(rows) for name, rows in source.items()},
        statuses=dict(statuses),
        sha256=sha256,
    )


def verify_schema(connection) -> tuple[str, dict[str, list[str]]]:
    vector_type = connection.execute(
        "SELECT to_regtype('extensions.vector')::text"
    ).fetchone()[0]
    if vector_type is None:
        raise ValidationError("extensions.vector type does not exist")
    columns = {}
    for table in EXPECTED_COUNTS:
        exists = connection.execute(
            "SELECT to_regclass(%s)::text", (f"public.{table}",)
        ).fetchone()[0]
        if exists is None:
            raise ValidationError(f"public.{table} does not exist")
        actual = [
            row[0] for row in connection.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema = 'public' AND table_name = %s "
                "ORDER BY ordinal_position",
                (table,),
            ).fetchall()
        ]
        approved = DB_COLUMNS[table]
        if table == "performance" and tuple(actual) == approved + FEATURE_DB_COLUMNS:
            approved += FEATURE_DB_COLUMNS  # the later performance_features migration
        if tuple(actual) != approved:
            raise ValidationError(f"public.{table} columns differ from the approved schema")
        columns[table] = actual
    return vector_type, columns


def load(catalog: Catalog) -> None:
    database_url = os.environ.get("CLASSICFY_DATABASE_URL")
    if not database_url:
        raise ValidationError("CLASSICFY_DATABASE_URL is required for --apply")
    try:
        import psycopg
    except ImportError as exc:
        raise ValidationError("install scripts/load/requirements.txt before --apply") from exc

    # No upsert or delete: any existing catalog rows abort before the first write.
    # The transaction rolls back on any later constraint, count, or connection error.
    try:
        with psycopg.connect(database_url, connect_timeout=10) as connection:
            with connection.transaction():
                # Refuse a session where RLS could hide existing catalog rows.
                connection.execute("SET LOCAL row_security = off")
                connection.execute(
                    "SELECT pg_advisory_xact_lock(hashtext('classicfy_catalog_load_v1'))"
                )
                verify_schema(connection)
                for table in EXPECTED_COUNTS:
                    count = connection.execute(f"SELECT count(*) FROM public.{table}").fetchone()[0]
                    if count:
                        raise ValidationError(
                            f"public.{table} already has {count} rows; no catalog rows were loaded"
                        )
                with connection.cursor() as cursor:
                    for table, rows in catalog.rows.items():
                        columns = DB_COLUMNS[table]
                        column_sql = ", ".join(f'"{column}"' for column in columns)
                        placeholders = ["%s"] * len(columns)
                        if table == "performance":
                            placeholders[5] = "%s::extensions.vector(64)"
                            placeholders[10] = "%s::smallint[]"
                            placeholders[11] = "%s::real[]"
                        query = (
                            f"INSERT INTO public.{table} ({column_sql}) VALUES "
                            f"({', '.join(placeholders)})"
                        )
                        cursor.executemany(query, rows)
                for table, rows in catalog.rows.items():
                    count = connection.execute(f"SELECT count(*) FROM public.{table}").fetchone()[0]
                    if count != len(rows):
                        raise ValidationError(f"public.{table}: expected {len(rows)}, found {count}")
                cold_count = connection.execute(
                    'SELECT count(*) FROM public.performance WHERE "performanceID" = ANY(%s)',
                    (sorted(COLD_START_IDS),),
                ).fetchone()[0]
                if cold_count != len(COLD_START_IDS):
                    raise ValidationError("cold-start performance count differs after insert")
    except psycopg.Error as exc:
        raise ValidationError(
            f"database error; transaction rolled back (SQLSTATE {exc.sqlstate or 'unknown'})"
        ) from None


def inspect_target() -> dict:
    """Read target identity and catalog state without any database writes."""
    database_url = os.environ.get("CLASSICFY_DATABASE_URL")
    if not database_url:
        raise ValidationError("CLASSICFY_DATABASE_URL is required for --check-target")
    try:
        import psycopg
    except ImportError as exc:
        raise ValidationError("install scripts/load/requirements.txt before --check-target") from exc
    try:
        with psycopg.connect(database_url, connect_timeout=10) as connection:
            with connection.transaction():
                connection.execute("SET TRANSACTION READ ONLY")
                connection.execute("SET LOCAL row_security = off")
                database, role = connection.execute(
                    "SELECT current_database(), current_user"
                ).fetchone()
                vector_type, columns = verify_schema(connection)
                tables = {}
                for table in EXPECTED_COUNTS:
                    tables[table] = connection.execute(
                        f"SELECT count(*) FROM public.{table}"
                    ).fetchone()[0]
                return {
                    "host": connection.info.host,
                    "port": connection.info.port,
                    "database": database,
                    "role": role,
                    "vector_type": vector_type,
                    "catalog_columns": columns,
                    "catalog_rows": tables,
                }
    except psycopg.Error as exc:
        raise ValidationError(
            f"target inspection failed (SQLSTATE {exc.sqlstate or 'unknown'})"
        ) from None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--data-dir", type=Path, default=DEFAULT_DATA_DIR,
        help="directory containing the four approved CSV files",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--apply", action="store_true",
        help="connect to the database and insert; default is offline dry-run",
    )
    mode.add_argument(
        "--check-target", action="store_true",
        help="read target DB identity, schema, and catalog counts without inserting",
    )
    args = parser.parse_args()
    try:
        catalog = validate(args.data_dir)
        if args.check_target:
            print(json.dumps(
                {"mode": "check-target", "target": inspect_target(), **catalog.summary()},
                ensure_ascii=False, indent=2,
            ))
            return 0
        if args.apply:
            load(catalog)
        print(json.dumps(
            {"mode": "applied" if args.apply else "dry-run", **catalog.summary()},
            ensure_ascii=False, indent=2,
        ))
        return 0
    except (OSError, UnicodeError, csv.Error, ValidationError) as exc:
        print(f"catalog import stopped: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
