"""Snapshot read and version-guarded save of AI user-era embeddings."""

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Mapping
from uuid import UUID

from classicfy_backend.config import Settings
from classicfy_backend.db import read_connection, write_connection
from classicfy_backend.era_taste import EraKeywords
from classicfy_backend.eras import ERA_COLD_START_INDEX
from classicfy_backend.performance_features import FEATURE_COLUMNS, FEATURE_SELECT
from classicfy_backend.repositories.era_keywords import selected_ab_features, write_era_keywords
from classicfy_backend.repositories.likes import ProfileNotFound
from classicfy_backend.schemas.ai import (
    ContractError, EraResult, LikeInput, Snapshot, validate_embedding,
)


class SnapshotDataError(Exception):
    """Stored data is unusable for AI input. Never repaired or skipped silently."""


@dataclass(frozen=True)
class SaveOutcome:
    stored: bool
    current_version: int  # DB requestVersion observed under the profile lock


def parse_vector(value: Any) -> list[float]:
    """pgvector is read as text ('[0.1,0.2,...]'); no pgvector adapter is required."""
    try:
        if isinstance(value, str):
            value = json.loads(value)
        return validate_embedding(value)
    except (ContractError, ValueError):
        raise SnapshotDataError from None


def parse_flags(flags: Any) -> list[int]:
    if (not isinstance(flags, list) or len(flags) != 3
            or any(type(flag) is not int or flag not in (0, 1) for flag in flags)):
        raise SnapshotDataError
    return flags


def row_features(row) -> dict[str, float] | None:
    values = {name: row[column] for name, column in FEATURE_COLUMNS.items()}
    if any(value is None for value in values.values()):
        return None
    return {name: float(value) for name, value in values.items()}


class EmbeddingRepository:
    def __init__(self, settings: Settings):
        self.settings = settings

    def load_snapshot(self, user_id: UUID) -> Snapshot:
        """Read version, A/B state and all likes inside ONE REPEATABLE READ transaction."""
        with read_connection(self.settings) as connection:
            profile = connection.execute(
                'SELECT "requestVersion", "isEraColdStart" FROM public.user_profile WHERE "userID" = %s',
                (user_id,),
            ).fetchone()
            if profile is None:
                raise ProfileNotFound
            version = profile["requestVersion"]
            flags = parse_flags(profile["isEraColdStart"])
            if type(version) is not int or version < 0:
                raise SnapshotDataError

            ab_rows = {
                row["eraGroup"]: row["abInitial"] for row in connection.execute(
                    '''SELECT "eraGroup", "abInitialEmbedding"::text AS "abInitial"
                       FROM public.user_era_embedding WHERE "userID" = %s''', (user_id,),
                ).fetchall()
            }
            ab_profiles = {}
            for era, index in ERA_COLD_START_INDEX.items():
                if flags[index] == 1:
                    if ab_rows.get(era) is None:
                        raise SnapshotDataError  # completed era must have its fixed initial vector
                    ab_profiles[era] = parse_vector(ab_rows[era])
            # eraKeyword input from the same transaction; never part of the AI request.
            ab_features = {era: selected_ab_features(connection, era, vector)
                           for era, vector in ab_profiles.items()}

            likes = []
            for row in connection.execute(
                f'''SELECT l."performanceID", p."compositionID", p."eraGroup",
                          c."eraGroup" AS "compositionEraGroup",
                          p."performanceEmbedding"::text AS "embedding", l."createdAt",
                          {FEATURE_SELECT}
                   FROM public.user_like l
                   JOIN public.performance p ON p."performanceID" = l."performanceID"
                   JOIN public.composition c ON c."compositionID" = p."compositionID"
                   WHERE l."userID" = %s
                   ORDER BY l."createdAt", l."performanceID"''', (user_id,),
            ).fetchall():
                era = row["eraGroup"]
                if era not in ERA_COLD_START_INDEX or era != row["compositionEraGroup"]:
                    raise SnapshotDataError
                if (not isinstance(row["createdAt"], datetime) or row["createdAt"].tzinfo is None
                        or row["embedding"] is None):
                    raise SnapshotDataError
                likes.append(LikeInput(
                    performance_id=row["performanceID"], composition_id=row["compositionID"],
                    era_group=era, embedding=parse_vector(row["embedding"]),
                    created_at=row["createdAt"], features=row_features(row),
                ))
        return Snapshot(user_id=user_id, version=version, ab_profiles=ab_profiles, likes=likes,
                        ab_features=ab_features)

    def save_results(self, snapshot: Snapshot, results: list[EraResult],
                     era_keywords: Mapping[str, EraKeywords | None] | None = None) -> SaveOutcome:
        """Store every era atomically, only while requestVersion still equals the snapshot's.

        eraKeyword updates computed from the same snapshot are written in the same transaction
        (None entries keep the stored era); a stale snapshot stores neither.

        Takes the same profile row lock as every other taste writer, so the version check
        and the writes cannot interleave with a like change. requestVersion is not modified.
        """
        if {result.era_group for result in results} != set(snapshot.target_eras):
            raise ContractError("results do not match the snapshot eras")
        with write_connection(self.settings) as connection:
            profile = connection.execute(
                'SELECT "requestVersion" FROM public.user_profile WHERE "userID" = %s FOR UPDATE',
                (snapshot.user_id,),
            ).fetchone()
            if profile is None:
                raise ProfileNotFound
            current = profile["requestVersion"]
            if current != snapshot.version:
                return SaveOutcome(stored=False, current_version=current)
            for result in results:
                # abInitialEmbedding is intentionally absent: it is never overwritten.
                connection.execute(
                    '''INSERT INTO public.user_era_embedding ("userID", "eraGroup", "embedding", "updatedAt")
                       VALUES (%s, %s, %s::extensions.vector, clock_timestamp())
                       ON CONFLICT ("userID", "eraGroup") DO UPDATE
                       SET "embedding" = EXCLUDED."embedding", "updatedAt" = EXCLUDED."updatedAt"''',
                    (snapshot.user_id, result.era_group, json.dumps(result.embedding)),
                )
            if era_keywords is not None:
                write_era_keywords(connection, snapshot.user_id, era_keywords)
        return SaveOutcome(stored=True, current_version=current)

    def save_era_keywords(self, snapshot: Snapshot, era_keywords: Mapping[str, EraKeywords | None]) -> SaveOutcome:
        """eraKeyword only (backfill): same lock and requestVersion guard, embeddings untouched."""
        with write_connection(self.settings) as connection:
            profile = connection.execute(
                'SELECT "requestVersion" FROM public.user_profile WHERE "userID" = %s FOR UPDATE',
                (snapshot.user_id,),
            ).fetchone()
            if profile is None:
                raise ProfileNotFound
            current = profile["requestVersion"]
            if current != snapshot.version:
                return SaveOutcome(stored=False, current_version=current)
            write_era_keywords(connection, snapshot.user_id, era_keywords)
        return SaveOutcome(stored=True, current_version=current)
