"""ClassicFy: read-only verification of the service catalog and performance embeddings.

Run it yourself against an approved database; it never prints connection data. Usage and exit
codes (0 = no problems, 1 = completed with items to review, 2 = connection/safety/runtime
failure) are described in scripts/validate/README.md.

Reads ONLY: public.composition, public.performance, public.artist, public.composer and the
pgvector extension metadata. No user tables, no AI server, no recommendation API.
Every statement runs in ONE READ ONLY, REPEATABLE READ transaction (classicfy_backend.db.read_connection)
and every statement text is checked to start with SELECT / WITH / SHOW before it is sent.

Needs: CLASSICFY_DATABASE_URL in this process's environment (read by classicfy_backend.config.Settings).
"""

import argparse
import json
import math
import random
import re
import statistics
import sys
import time
from collections import Counter, defaultdict

from psycopg import sql

from classicfy_backend.config import Settings
from classicfy_backend.db import DatabaseQueryError, DatabaseUnavailable, read_connection
from classicfy_backend.schemas.ai import EMBEDDING_DIMENSION, NORM_TOLERANCE
from classicfy_backend.services.ranking import rank_candidates, usable_vector

ERAS = ("baroque", "classical_transition", "romantic_impressionist")
SCORE_TOLERANCE = 1e-5                                        # provisional score criterion (Python vs pgvector)
NEAR_TIE = 1e-6
READ_ONLY_STATEMENT = re.compile(r"\s*(SELECT|WITH|SHOW)\b", re.IGNORECASE)
SAMPLE_IDS = 5
VECTORS_PER_COMPOSITION = 6                                 # 4 synthetic + 2 catalog vectors


def q(connection, query, params=None):
    """Execute a statement only if it is a read statement."""
    text = query.as_string(connection) if isinstance(query, sql.Composable) else query
    if not READ_ONLY_STATEMENT.match(text):
        raise RuntimeError("refusing to run a non-read statement")
    return connection.execute(query, params)


def title(text):
    print()
    print("=" * 78)
    print(text)
    print("=" * 78)


def describe(values):
    if not values:
        return "n=0"
    return (f"n={len(values)} min={min(values)} median={statistics.median(values):g} "
            f"mean={statistics.fmean(values):.2f} max={max(values)}")


# ---- vector classification (mirrors the API's contract; nothing is repaired) ----------
def classify(value):
    if value is None:
        return "null", None
    try:
        data = json.loads(value)
    except ValueError:
        return "unparsable", None
    if not isinstance(data, list) or len(data) != EMBEDDING_DIMENSION:
        return "wrong_dimension", None
    numbers = []
    for item in data:
        if isinstance(item, bool) or not isinstance(item, (int, float)) or not math.isfinite(item):
            return "non_finite_or_non_numeric", None
        numbers.append(float(item))
    norm = math.sqrt(math.fsum(x * x for x in numbers))
    if norm == 0.0:
        return "zero_vector", norm
    if abs(norm - 1.0) > NORM_TOLERANCE:
        return "norm_out_of_tolerance", norm
    return "valid", norm


def unit_vector(position):
    vector = [0.0] * EMBEDDING_DIMENSION
    vector[position % EMBEDDING_DIMENSION] = 1.0
    return vector


def random_unit_vector(seed):
    rng = random.Random(seed)
    values = [rng.uniform(-1.0, 1.0) for _ in range(EMBEDDING_DIMENSION)]
    norm = math.sqrt(math.fsum(x * x for x in values))
    return [x / norm for x in values]


def inversions(py_order, pg_order, py_scores, pg_scores):
    """Every pair that Python and pgvector order differently, with both score gaps (unrounded values)."""
    position = {item: k for k, item in enumerate(pg_order)}
    found = []
    for i, a in enumerate(py_order):
        for b in py_order[i + 1:]:
            if position[a] > position[b]:            # Python puts a before b, pgvector puts b before a
                gap_py = abs(py_scores[a] - py_scores[b])
                gap_pg = abs(pg_scores[a] - pg_scores[b])
                found.append((a, b, gap_py, gap_pg, max(gap_py, gap_pg) <= NEAR_TIE))
    return found


def vector_literal(vector):
    return "[" + ",".join(repr(x) for x in vector) + "]"


def non_negative_int(text):
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError("must be an integer") from None
    if value < 0:
        raise argparse.ArgumentTypeError("must not be negative")
    return value


def parse_arguments(argv=None):
    parser = argparse.ArgumentParser(
        description="Read-only verification of the service catalog and performance embeddings. "
                    "Reads CLASSICFY_DATABASE_URL from the environment; never prints it.")
    parser.add_argument("--expected-compositions", type=non_negative_int, default=None, metavar="N",
                        help="compare the composition count with N (a difference is a problem); "
                             "without it the actual count is only printed")
    parser.add_argument("--expected-performances", type=non_negative_int, default=None, metavar="N",
                        help="compare the performance count with N (a difference is a problem); "
                             "without it the actual count is only printed")
    return parser.parse_args(argv)


def count_problems(compositions, performances, expected_compositions, expected_performances):
    """Catalog-size problems; a count is only compared when the caller stated an expectation."""
    found = []
    if expected_compositions is not None and compositions != expected_compositions:
        found.append(f"composition count {compositions} differs from the expected {expected_compositions}")
    if expected_performances is not None and performances != expected_performances:
        found.append(f"performance count {performances} differs from the expected {expected_performances}")
    return found


def main(expected_compositions=None, expected_performances=None):
    problems = []   # things worth the team's attention, collected for the summary
    started = time.perf_counter()
    with read_connection(Settings()) as connection:
        connect_ms = (time.perf_counter() - started) * 1000
        connection.execute("SET LOCAL statement_timeout = '60s'")   # transaction setting, not a data statement

        # ---- B. safety facts ----------------------------------------------------------
        title("B. Safety facts")
        read_only = q(connection, "SHOW transaction_read_only").fetchone()["transaction_read_only"]
        isolation = q(connection, "SHOW transaction_isolation").fetchone()["transaction_isolation"]
        version = q(connection, "SELECT version() AS v").fetchone()["v"].split(" on ")[0]
        extension = q(connection, '''SELECT e.extversion AS version, n.nspname AS schema FROM pg_extension e
                                     JOIN pg_namespace n ON n.oid = e.extnamespace WHERE e.extname = 'vector' ''').fetchone()
        print(f"transaction_read_only = {read_only}; isolation = {isolation}; statement_timeout = 60s")
        print(f"server = {version}")
        if read_only != "on":
            print("ABORT: the transaction is not read-only")
            return 2
        if isolation != "repeatable read":
            print("ABORT: the transaction is not REPEATABLE READ (a consistent snapshot is required)")
            return 2
        if extension is None:
            print("ABORT: pgvector extension not found")
            return 2
        schema = extension["schema"]
        if not re.fullmatch(r"[a-z_][a-z0-9_]*", schema):
            print("ABORT: unexpected extension schema name")
            return 2
        print(f"pgvector = {extension['version']} (schema {schema}); connect_ms = {connect_ms:.0f}")

        # ---- C. catalog counts --------------------------------------------------------
        title("C. Catalog counts")
        compositions = q(connection, '''
            SELECT c."compositionID" AS id, c."eraGroup" AS era, c."title" AS title, co."name" AS composer_name,
                   count(p."performanceID") AS candidates
            FROM public.composition c LEFT JOIN public.composer co ON co."composerID" = c."composerID"
            LEFT JOIN public.performance p ON p."compositionID" = c."compositionID"
            GROUP BY c."compositionID", c."eraGroup", c."title", co."name"
            ORDER BY c."compositionID"''').fetchall()
        performances = q(connection, '''
            SELECT p."performanceID" AS id, p."compositionID" AS composition_id, p."eraGroup" AS era,
                   c."eraGroup" AS composition_era, p."youtubeVideoID" AS video, p."clipStartSeconds" AS clip_start,
                   p."clipEndSeconds" AS clip_end, p."fullDurationSeconds" AS duration, p."albumName" AS album,
                   a."name" AS artist_name, p."performanceEmbedding"::text AS embedding
            FROM public.performance p JOIN public.composition c ON c."compositionID" = p."compositionID"
            LEFT JOIN public.artist a ON a."artistID" = p."artistID" ORDER BY p."performanceID"''').fetchall()
        total_performances = q(connection, 'SELECT count(*) AS n FROM public.performance').fetchone()["n"]
        with_candidates = sum(1 for c in compositions if c["candidates"] > 0)
        expectation = {None: "no expectation given"}
        print(f"compositions = {len(compositions)}  (expected: {expectation.get(expected_compositions, expected_compositions)})")
        print(f"performances = {total_performances}  (expected: {expectation.get(expected_performances, expected_performances)}); "
              f"joined rows = {len(performances)}")
        print(f"compositions with >=1 performance = {with_candidates}; without = {len(compositions) - with_candidates}")
        problems += count_problems(len(compositions), total_performances, expected_compositions, expected_performances)
        if len(performances) != total_performances:
            problems.append("some performances have no matching composition row in the join")
        per_era = defaultdict(lambda: {"compositions": 0, "with_perf": 0, "performances": 0})
        for c in compositions:
            bucket = per_era[c["era"]]
            bucket["compositions"] += 1
            bucket["with_perf"] += c["candidates"] > 0
        for p in performances:
            per_era[p["era"]]["performances"] += 1
        print("per era (performance.eraGroup for performances; composition.eraGroup for compositions):")
        for era in list(ERAS) + [e for e in per_era if e not in ERAS]:
            b = per_era[era]
            print(f"  {str(era):24s} compositions={b['compositions']:4d} (with performances {b['with_perf']:4d}) performances={b['performances']:5d}")

        title("D. Candidates per composition")
        counts = [c["candidates"] for c in compositions]
        print("all compositions: " + describe(counts))
        for era in ERAS:
            print(f"  {era:24s} " + describe([c["candidates"] for c in compositions if c["era"] == era]))
        buckets = Counter("4+" if n >= 4 else str(n) for n in counts)
        print("compositions by candidate count: " + ", ".join(f"{k}: {buckets.get(k, 0)}" for k in ("0", "1", "2", "3", "4+")))

        # ---- F. era and metadata consistency ----------------------------------------------
        title("F. Era and playback metadata consistency")
        era_mismatch = [p["id"] for p in performances if p["era"] != p["composition_era"]]
        era_null = [p["id"] for p in performances if p["era"] is None]
        comp_era_null = [c["id"] for c in compositions if c["era"] is None]
        print(f"performance era != composition era: {len(era_mismatch)} {era_mismatch[:SAMPLE_IDS]}")
        print(f"performance era NULL: {len(era_null)}; composition era NULL: {len(comp_era_null)}")
        if era_mismatch or era_null or comp_era_null:
            problems.append("era inconsistencies exist (see section F)")
        checks = {
            "youtubeVideoID NULL or blank": [p["id"] for p in performances if not (p["video"] or "").strip()],
            "clipStartSeconds NULL": [p["id"] for p in performances if p["clip_start"] is None],
            "clipEndSeconds NULL": [p["id"] for p in performances if p["clip_end"] is None],
            "clipEnd <= clipStart": [p["id"] for p in performances
                                      if p["clip_start"] is not None and p["clip_end"] is not None and p["clip_end"] <= p["clip_start"]],
            "fullDurationSeconds NULL": [p["id"] for p in performances if p["duration"] is None],
            "clipEnd > fullDuration": [p["id"] for p in performances
                                        if p["clip_end"] is not None and p["duration"] is not None and p["clip_end"] > p["duration"]],
            "artist name NULL": [p["id"] for p in performances if p["artist_name"] is None],
            "albumName NULL (informational)": [p["id"] for p in performances if p["album"] is None],
        }
        for label, ids in checks.items():
            print(f"{label}: {len(ids)} {ids[:SAMPLE_IDS]}")
            if ids and "informational" not in label:
                problems.append(f"metadata: {label} = {len(ids)}")
        print(f"composition title NULL: {sum(1 for c in compositions if c['title'] is None)}; "
              f"composer name NULL: {sum(1 for c in compositions if c['composer_name'] is None)}")

        # ---- E. embedding validity -------------------------------------------------------
        title("E. performanceEmbedding validity (Python contract check on every row)")
        classes = defaultdict(list)
        norms = []
        for p in performances:
            label, norm = classify(p["embedding"])
            classes[label].append(p["id"])
            if norm is not None:
                norms.append(norm)
        print(f"performances = {len(performances)}; embeddings present = {len(performances) - len(classes['null'])}")
        for label in ("valid", "null", "unparsable", "wrong_dimension", "non_finite_or_non_numeric",
                      "zero_vector", "norm_out_of_tolerance"):
            ids = classes.get(label, [])
            print(f"  {label:28s} {len(ids):6d} {ids[:SAMPLE_IDS] if label != 'valid' else ''}")
            if label != "valid" and ids:
                problems.append(f"embedding {label} = {len(ids)}")
        if norms:
            print(f"L2 norm (non-null, parseable): min={min(norms):.9f} max={max(norms):.9f}")
        print(f"|norm - 1| > {NORM_TOLERANCE}: {len(classes['norm_out_of_tolerance'])} (plus zero vectors: {len(classes['zero_vector'])})")
        agree = sum(1 for p in performances if (usable_vector(p["embedding"]) is not None) == (classify(p["embedding"])[0] == "valid"))
        print(f"usable_vector() agrees with this check on {agree}/{len(performances)} rows")
        if agree != len(performances):
            problems.append("usable_vector() and the script's classification disagree")
        print("note: the column type vector(64) makes wrong-dimension / NaN / Infinity values impossible to store;")
        print("      the counts above are the actual check, that sentence is the type-based expectation.")
        try:
            with connection.transaction():            # savepoint: a missing function must not abort the transaction
                row = q(connection, sql.SQL('''
                    SELECT count(*) FILTER (WHERE "performanceEmbedding" IS NOT NULL) AS present,
                           min({s}.vector_norm("performanceEmbedding")) AS min_norm,
                           max({s}.vector_norm("performanceEmbedding")) AS max_norm,
                           count(*) FILTER (WHERE "performanceEmbedding" IS NOT NULL
                                            AND abs({s}.vector_norm("performanceEmbedding") - 1) > 0.001) AS off_norm
                    FROM public.performance''').format(s=sql.Identifier(schema))).fetchone()
            print(f"pgvector cross-check: present={row['present']} min_norm={row['min_norm']:.9f} "
                  f"max_norm={row['max_norm']:.9f} |norm-1|>0.001 (incl. zero vectors)={row['off_norm']}")
        except Exception as exc:                       # noqa: BLE001 - report the class only
            print(f"pgvector vector_norm() cross-check unavailable ({type(exc).__name__})")

        # ---- rankable candidates per composition --------------------------------------------
        valid_ids = set(classes.get("valid", []))
        rankable = Counter()
        candidates_of = defaultdict(list)
        for p in performances:
            candidates_of[p["composition_id"]].append(p)
            if p["id"] in valid_ids and p["era"] == p["composition_era"]:
                rankable[p["composition_id"]] += 1
        comp_info = {c["id"]: c for c in compositions}
        rank_counts = [rankable.get(c["id"], 0) for c in compositions if c["candidates"] > 0]
        print()
        print("rankable candidates per composition (valid vector AND same era), compositions with candidates only:")
        print("  " + describe(rank_counts))
        print(f"  compositions with 0 rankable candidates: {sum(1 for n in rank_counts if n == 0)}; with exactly 1: {sum(1 for n in rank_counts if n == 1)}")
        if any(n == 0 for n in rank_counts):
            problems.append("some compositions have candidates but none are rankable")

        # ---- G. cross validation ---------------------------------------------------------------
        title("G. Python vs pgvector cosine similarity (synthetic and catalog vectors, no user data)")
        selected = []
        for era in ERAS:
            pool = sorted(((rankable[c["id"]], c["id"]) for c in compositions
                           if c["era"] == era and rankable.get(c["id"], 0) >= 2))
            if not pool:
                message = f"cross-validation: {era} has no composition with >=2 rankable candidates"
                print("  " + message)
                problems.append(message)
                continue
            picks = {pool[0], pool[len(pool) // 2], pool[-1]}
            selected += [(era, cid, n) for n, cid in sorted(picks)]
        if not selected:
            problems.append("cross-validation: no composition was selected, nothing was compared")
        planned = len(selected) * VECTORS_PER_COMPOSITION
        completed = 0
        skipped = []
        total_compared = total_vectors = 0
        errors = []
        top1_ok = top2_ok = bottom2_ok = full_ok = 0
        mismatches = []
        timings = []
        cosine_query = sql.SQL('''SELECT p."performanceID" AS id,
            1 - (p."performanceEmbedding" OPERATOR({s}.<=>) %s::{s}.vector) AS sim
            FROM public.performance p WHERE p."compositionID" = %s AND p."performanceID" = ANY(%s)''').format(
            s=sql.Identifier(schema))
        fetch_query = '''SELECT p."performanceID", p."artistID", a."name" AS "artistName", p."albumName", p."eraGroup",
                                p."youtubeVideoID", p."clipStartSeconds", p."clipEndSeconds", p."fullDurationSeconds",
                                p."performanceEmbedding"::text AS "embedding"
                         FROM public.performance p JOIN public.artist a ON a."artistID" = p."artistID"
                         WHERE p."compositionID" = %s
                         ORDER BY a."name" ASC NULLS LAST, p."performanceID" ASC'''
        for era, composition_id, n_rankable in selected:
            rows = q(connection, fetch_query, (composition_id,)).fetchall()
            ranked_probe = rank_candidates(unit_vector(0), rows, era)
            ids = [r["performanceID"] for r, rank, _s in ranked_probe if rank is not None]
            if len(ids) != n_rankable:
                problems.append(f"{composition_id}: rankable count differs (catalog scan {n_rankable}, ranking {len(ids)})")
            reals = [r for r in rows if r["performanceID"] in ids]
            vectors = [("onehot0", unit_vector(0)), ("onehot33", unit_vector(33)),
                       ("random1", random_unit_vector(20261203)), ("random2", random_unit_vector(20261204))]
            for label, row in (("catalog_first", reals[0] if reals else None), ("catalog_last", reals[-1] if reals else None)):
                vector = usable_vector(row["embedding"]) if row is not None else None
                if vector is None:
                    problems.append(f"{composition_id}/{label}: no usable catalog vector to compare")
                else:
                    vectors.append((label, vector))
            comp_errors, comp_full, comp_done, compared_candidates = [], 0, 0, None
            for label, vector in vectors:
                python = rank_candidates(vector, rows, era)
                py_scores = {r["performanceID"]: score for r, rank, score in python if rank is not None}
                py_order = [r["performanceID"] for r, rank, _s in python if rank is not None]
                pg = {r["id"]: r["sim"] for r in q(connection, cosine_query,
                                                  (vector_literal(vector), composition_id, list(py_scores))).fetchall()}
                if set(pg) != set(py_scores):
                    skipped.append(f"{composition_id}/{label}")
                    problems.append(f"{composition_id}/{label}: Python ranked {len(py_scores)} candidates, "
                                    f"pgvector returned {len(pg)} (comparison skipped)")
                    continue
                pg_order = [i for i, _ in sorted(pg.items(), key=lambda item: (-item[1], item[0]))]
                diffs = [abs(py_scores[i] - pg[i]) for i in py_scores]
                errors += diffs
                comp_errors += diffs
                compared_candidates = len(diffs)
                total_compared += len(diffs)
                total_vectors += 1
                completed += 1
                comp_done += 1
                top1_ok += py_order[:1] == pg_order[:1]
                top2_ok += py_order[:2] == pg_order[:2]
                bottom2_ok += py_order[-2:] == pg_order[-2:]
                same = py_order == pg_order
                full_ok += same
                comp_full += same
                if not same:
                    mismatches.append((composition_id, label, inversions(py_order, pg_order, py_scores, pg)))
            if compared_candidates is not None and compared_candidates != n_rankable:
                problems.append(f"{composition_id}: compared {compared_candidates} candidates but {n_rankable} are rankable")
            max_error = f"{max(comp_errors):.3e}" if comp_errors else "n/a"
            print(f"  {era:24s} {composition_id:18s} candidates={len(rows):3d} rankable={n_rankable:3d} compared={compared_candidates} "
                  f"vectors_done={comp_done}/{VECTORS_PER_COMPOSITION} max_abs_err={max_error} full_rank_match={comp_full}/{comp_done}")
            # timing: SQL fetch and Python ranking are measured separately
            fetch_times = []
            for _ in range(5):
                t = time.perf_counter()
                q(connection, fetch_query, (composition_id,)).fetchall()
                fetch_times.append((time.perf_counter() - t) * 1000)
            rank_times = []
            timing_vector = vectors[2][1]
            for _ in range(50):
                t = time.perf_counter()
                rank_candidates(timing_vector, rows, era)
                rank_times.append((time.perf_counter() - t) * 1000)
            timings.append((composition_id, len(rows), statistics.median(fetch_times), min(fetch_times),
                            statistics.median(rank_times), min(rank_times)))
        print()
        print(f"compositions selected = {len(selected)}; comparisons planned = {planned}; completed = {completed}; "
              f"skipped = {len(skipped)} {skipped[:SAMPLE_IDS]}; candidate scores compared = {total_compared}")
        if total_vectors == 0:
            problems.append("cross-validation: zero comparisons were completed")
        elif completed < planned:
            problems.append(f"cross-validation incomplete: {completed} of {planned} planned comparisons completed")
        if errors:
            print(f"score error vs pgvector: mean_abs={statistics.fmean(errors):.3e} max_abs={max(errors):.3e} "
                  f"(provisional criterion {SCORE_TOLERANCE:g}) -> {'WITHIN' if max(errors) <= SCORE_TOLERANCE else 'EXCEEDS'}")
            if max(errors) > SCORE_TOLERANCE:
                problems.append("score difference between Python and pgvector exceeds 1e-5")
        print(f"rank agreement (same tie rule, unrounded values): top1 {top1_ok}/{total_vectors}, top2 {top2_ok}/{total_vectors}, "
              f"bottom2 {bottom2_ok}/{total_vectors}, full order {full_ok}/{total_vectors}")
        real_total = 0
        for composition_id, label, pairs in mismatches:
            real = [pair for pair in pairs if not pair[4]]
            real_total += len(real)
            worst = max((max(pair[2], pair[3]) for pair in real), default=0.0)
            print(f"  order differs {composition_id}/{label}: inverted pairs={len(pairs)} "
                  f"near-tie (both gaps <= {NEAR_TIE:g})={len(pairs) - len(real)} real={len(real)} largest real gap={worst:.3e}")
            for a, b, gap_py, gap_pg, _near in real[:3]:
                print(f"      real: python {a} before {b} (python gap {gap_py:.3e}, pgvector gap {gap_pg:.3e})")
        if real_total:
            problems.append(f"rank order differs from pgvector beyond near-tie rounding in {real_total} pair(s)")

        # ---- H. timing --------------------------------------------------------------------------
        title("H. Timing (this tool only; NOT the HTTP API: no authentication, no network round trip to a client)")
        print(f"database connection + transaction setup: {connect_ms:.0f} ms (one sample)")
        print("composition              candidates  SQL fetch median/min (ms)  Python rank median/min (ms)")
        for composition_id, n, fetch_med, fetch_min, rank_med, rank_min in sorted(timings, key=lambda t: t[1]):
            print(f"  {composition_id:22s} {n:6d}        {fetch_med:8.2f} / {fetch_min:8.2f}        {rank_med:8.3f} / {rank_min:8.3f}")
        print("small sample: indicative only, not a production performance indicator.")

        final_read_only = q(connection, "SHOW transaction_read_only").fetchone()["transaction_read_only"]
        if final_read_only != "on":
            print("ABORT: the transaction was no longer read-only at the end")
            return 2
        exit_code = 1 if problems else 0

        title("SUMMARY (safe to paste)")
        print(f"read_only_at_start=on read_only_at_end={final_read_only} isolation={isolation}")
        print(f"compositions={len(compositions)} performances={total_performances} with_candidates={with_candidates}")
        print(f"embedding valid={len(classes.get('valid', []))} null={len(classes['null'])} zero={len(classes['zero_vector'])} "
              f"norm_off={len(classes['norm_out_of_tolerance'])} other_invalid={len(classes['unparsable']) + len(classes['wrong_dimension']) + len(classes['non_finite_or_non_numeric'])}")
        print(f"era_mismatch={len(era_mismatch)} era_null_perf={len(era_null)} era_null_comp={len(comp_era_null)}")
        print(f"cross_check compositions={len(selected)} planned={planned} completed={completed} skipped={len(skipped)} "
              f"scores={total_compared} full_rank_match={full_ok}/{total_vectors}"
              + (f" max_abs_err={max(errors):.3e}" if errors else " (nothing compared)"))
        print("PROBLEMS: " + ("none" if not problems else f"{len(problems)} item(s)"))
        for item in problems:
            print(f"  - {item}")
        print(f"EXIT CODE {exit_code}: " + {0: "completed, no problems recorded",
              1: "completed, items need review (this does not by itself mean the backend failed)"}[exit_code])
    return exit_code


if __name__ == "__main__":
    try:
        arguments = parse_arguments()
        code = main(arguments.expected_compositions, arguments.expected_performances)
    except DatabaseUnavailable:
        print("ERROR: database not configured or not reachable (check CLASSICFY_DATABASE_URL)")
        code = 2
    except DatabaseQueryError:
        print("ERROR: a database query failed")
        code = 2
    except Exception as exc:                                  # noqa: BLE001 - never echo message text
        print(f"ERROR: unexpected {type(exc).__name__}")
        code = 2
    sys.exit(code)
