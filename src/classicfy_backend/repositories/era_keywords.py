"""eraKeyword writes. Callers must already hold the user_profile row lock (FOR UPDATE)."""

import json
import logging
from collections.abc import Mapping
from uuid import UUID

from classicfy_backend.cold_start_questions import restore_candidate_ids
from classicfy_backend.era_taste import (
    AbSelectionError, EMPTY_ERA, EraKeywords, merge_era_keywords, recover_ab_selection,
)
from classicfy_backend.performance_features import FEATURE_COLUMNS, FEATURE_SELECT

logger = logging.getLogger("classicfy.era_keyword")


def write_era_keywords(connection, user_id: UUID, updates: Mapping[str, EraKeywords | None]) -> bool:
    """Merge per-era updates into user_profile.eraKeyword; None entries keep the stored era.

    A malformed stored value is never repaired here: the keyword write is skipped (and logged)
    so the caller's embedding write still succeeds. Returns True when eraKeyword was written.
    """
    changes = {era: value for era, value in updates.items() if value is not None}
    if not changes:
        return False
    current = connection.execute(
        'SELECT "eraKeyword" FROM public.user_profile WHERE "userID" = %s', (user_id,),
    ).fetchone()
    if current is None:
        return False
    stored = current["eraKeyword"]
    try:
        merged = merge_era_keywords(stored, changes)
    except ValueError:
        logger.warning("eraKeyword left unchanged: stored value is malformed user=%s", user_id)
        return False
    if merged == stored or (stored is None and all(era == list(EMPTY_ERA) for era in merged)):
        return False  # unchanged, or never computed and still nothing to show (stays NULL)
    connection.execute(
        'UPDATE public.user_profile SET "eraKeyword" = %s::text[] WHERE "userID" = %s',
        (merged, user_id),
    )
    return True


def clear_era_keyword(connection, user_id: UUID, era: str) -> bool:
    """The era lost its last taste input (its embedding row was deleted): clear its keywords."""
    current = connection.execute(
        'SELECT "eraKeyword" FROM public.user_profile WHERE "userID" = %s', (user_id,),
    ).fetchone()
    if current is None or current["eraKeyword"] is None:
        return False
    return write_era_keywords(connection, user_id, {era: EMPTY_ERA})


def ab_candidates(connection, era: str) -> dict[str, dict]:
    """The era's current and previous A/B options (restore_candidate_ids) with their stored
    vector (parsed) and feature columns. Used only to recover an existing selection."""
    rows = connection.execute(
        f'''SELECT p."performanceID", p."performanceEmbedding"::text AS "embedding", {FEATURE_SELECT}
            FROM public.performance p WHERE p."performanceID" = ANY(%s)''',
        (list(restore_candidate_ids(era)),),
    ).fetchall()
    return {row["performanceID"]: {**row, "vector": json.loads(row["embedding"])}
            for row in rows if row["embedding"] is not None}


def recover_ab_performance_id(connection, era: str, ab_initial: list[float]) -> str:
    """Selected A/B performanceID by exact embedding equality (reusable, e.g. for a MY API).

    Raises AbSelectionError when zero or several current/previous options match.
    """
    candidates = ab_candidates(connection, era)
    return recover_ab_selection(ab_initial, {pid: row["vector"] for pid, row in candidates.items()})


def selected_ab_features(connection, era: str, ab_initial: list[float]) -> Mapping[str, float] | None:
    """Features of the recovered A/B option, or None (not recoverable exactly / not loaded)."""
    candidates = ab_candidates(connection, era)
    try:
        selected = recover_ab_selection(ab_initial, {pid: row["vector"] for pid, row in candidates.items()})
    except AbSelectionError as exc:
        logger.warning("A/B selection not recoverable era=%s: %s", era, exc)
        return None
    values = {name: candidates[selected][column] for name, column in FEATURE_COLUMNS.items()}
    if any(value is None for value in values.values()):
        return None
    return {name: float(value) for name, value in values.items()}
