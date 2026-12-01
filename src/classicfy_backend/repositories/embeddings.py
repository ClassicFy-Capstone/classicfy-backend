"""Snapshot read and version-guarded save of AI user-era embeddings."""

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from classicfy_backend.config import Settings
from classicfy_backend.db import read_connection, write_connection
from classicfy_backend.eras import ERA_COLD_START_INDEX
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

            likes = []
            for row in connection.execute(
                '''SELECT l."performanceID", p."compositionID", p."eraGroup",
                          c."eraGroup" AS "compositionEraGroup",
                          p."performanceEmbedding"::text AS "embedding", l."createdAt"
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
                    created_at=row["createdAt"],
                ))
        return Snapshot(user_id=user_id, version=version, ab_profiles=ab_profiles, likes=likes)

    def save_results(self, snapshot: Snapshot, results: list[EraResult]) -> SaveOutcome:
        """Store every era atomically, only while requestVersion still equals the snapshot's.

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
        return SaveOutcome(stored=True, current_version=current)
