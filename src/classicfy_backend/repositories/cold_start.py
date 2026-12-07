"""A/B Cold Start: per-era status reads and the first-completion transaction.

The submit transaction takes the same profile row lock as every other taste writer
(likes, AI result storage) before anything else, so all decisions are re-validated
under that lock and a status read is only advisory. Nothing here calls the AI server
or the scheduler: the caller notifies the scheduler with `request_version` after COMMIT.
"""

import logging
from dataclasses import dataclass
from uuid import UUID

from classicfy_backend.cold_start_questions import is_approved_option, question_for
from classicfy_backend.config import Settings
from classicfy_backend.db import DatabaseQueryError, read_connection, write_connection
from classicfy_backend.eras import ERA_COLD_START_INDEX
from classicfy_backend.era_taste import AbSelectionError
from classicfy_backend.repositories.embeddings import SnapshotDataError, parse_vector
from classicfy_backend.repositories.era_keywords import recover_ab_performance_id
from classicfy_backend.repositories.likes import ProfileNotFound, increase_version, lock_profile, validated_era
from classicfy_backend.schemas.catalog import EraGroup
from classicfy_backend.schemas.cold_start import ColdStartSelectionResponse, ColdStartStatusResponse

logger = logging.getLogger("classicfy.cold_start")

PERSONALIZATION_EXISTS_DETAIL = "personalization exists"


class PerformanceNotApproved(Exception):
    """The performance is not option A or B of this era's approved question (HTTP 422)."""


class PersonalizationExists(Exception):
    """Likes or a user embedding already exist for this era; A/B cannot start (HTTP 409)."""

    detail = PERSONALIZATION_EXISTS_DETAIL


@dataclass(frozen=True)
class ColdStartResult:
    """Public response plus the internal requestVersion committed by this call.

    `request_version` is None when nothing changed, so the caller must not notify.
    """

    response: ColdStartSelectionResponse
    request_version: int | None


def validated_flags(flags) -> list[int]:
    if (not isinstance(flags, list) or len(flags) != 3
            or any(type(flag) is not int or flag not in (0, 1) for flag in flags)):
        raise DatabaseQueryError
    return flags


def valid_vector(value) -> list[float]:
    """Stored data must already be valid: it is never normalized or repaired."""
    try:
        return parse_vector(value)
    except SnapshotDataError:
        raise DatabaseQueryError from None


def check_completed_row(row) -> None:
    """A completed era must have both a valid fixed initial vector and a current vector."""
    if row is None:
        raise DatabaseQueryError
    valid_vector(row["abInitial"])
    valid_vector(row["embedding"])


def liked_eras(connection, user_id: UUID) -> set[str]:
    """Eras of all current likes. Any inconsistent like fails the whole operation."""
    rows = connection.execute(
        '''SELECT DISTINCT p."eraGroup" AS "performanceEra", c."eraGroup" AS "compositionEra"
           FROM public.user_like l
           JOIN public.performance p ON p."performanceID" = l."performanceID"
           JOIN public.composition c ON c."compositionID" = p."compositionID"
           WHERE l."userID" = %s''', (user_id,),
    ).fetchall()
    return {validated_era(row["performanceEra"], row["compositionEra"]) for row in rows}


def era_embedding_rows(connection, user_id: UUID) -> dict[str, dict]:
    return {
        row["eraGroup"]: row for row in connection.execute(
            '''SELECT "eraGroup", "embedding"::text AS "embedding",
                      "abInitialEmbedding"::text AS "abInitial"
               FROM public.user_era_embedding WHERE "userID" = %s''', (user_id,),
        ).fetchall()
    }


class ColdStartRepository:
    def __init__(self, settings: Settings):
        self.settings = settings

    def get_status(self, user_id: UUID) -> ColdStartStatusResponse:
        """Advisory snapshot of all three eras from one REPEATABLE READ, read-only transaction."""
        with read_connection(self.settings) as connection:
            profile = connection.execute(
                'SELECT "isEraColdStart" FROM public.user_profile WHERE "userID" = %s', (user_id,),
            ).fetchone()
            if profile is None:
                raise ProfileNotFound
            flags = validated_flags(profile["isEraColdStart"])
            rows = era_embedding_rows(connection, user_id)
            likes = liked_eras(connection, user_id)
            eras = []
            for era, index in ERA_COLD_START_INDEX.items():
                row = rows.get(era)
                selected = None
                if flags[index] == 1:
                    check_completed_row(row)
                    state = dict(isCompleted=True, canStart=False, hasEmbedding=True,
                                 reason="already_completed")
                    try:  # exact vector equality with exactly one approved option, never a guess
                        selected = recover_ab_performance_id(connection, era, valid_vector(row["abInitial"]))
                    except AbSelectionError:
                        logger.warning("A/B selection not recoverable user=%s era=%s", user_id, era)
                else:
                    blocked = era in likes or row is not None
                    if row is not None and era not in likes:
                        # Not produced by any known flow; blocked, reported, never repaired here.
                        logger.warning("embedding row without likes in incomplete era user=%s era=%s",
                                       user_id, era)
                    state = dict(
                        isCompleted=False, canStart=not blocked,
                        hasEmbedding=row is not None and row["embedding"] is not None,
                        reason="personalization_exists" if blocked else None,
                    )
                question = question_for(era)
                eras.append({
                    "eraGroup": era, **state, "selectedPerformanceID": selected,
                    "question": {"compositionID": question.composition_id, "options": [
                        {"label": "A", "performanceID": question.option_a},
                        {"label": "B", "performanceID": question.option_b}]},
                })
            return ColdStartStatusResponse.model_validate({"eras": eras})

    def submit_selection(self, user_id: UUID, era: EraGroup, performance_id: str) -> ColdStartResult:
        if not is_approved_option(era, performance_id):
            raise PerformanceNotApproved
        index = ERA_COLD_START_INDEX[era]
        with write_connection(self.settings) as connection:
            flags = lock_profile(connection, user_id)
            vector_text = self._selected_vector(connection, era, performance_id)

            if flags[index] == 1:
                # Already completed: any valid approved performance is a no-change success.
                # The earlier choice is not stored, so it is neither compared nor changed.
                row = connection.execute(
                    '''SELECT "embedding"::text AS "embedding", "abInitialEmbedding"::text AS "abInitial"
                       FROM public.user_era_embedding WHERE "userID" = %s AND "eraGroup" = %s''',
                    (user_id, era),
                ).fetchone()
                check_completed_row(row)
                return ColdStartResult(
                    ColdStartSelectionResponse(eraGroup=era, isCompleted=True, changed=False), None)

            if era in liked_eras(connection, user_id) or connection.execute(
                    'SELECT 1 FROM public.user_era_embedding WHERE "userID" = %s AND "eraGroup" = %s',
                    (user_id, era)).fetchone() is not None:
                raise PersonalizationExists

            # Plain INSERT: a conflict is an unexpected state and must roll everything back
            # (psycopg's error becomes DatabaseQueryError). Existing rows are never overwritten.
            connection.execute(
                '''INSERT INTO public.user_era_embedding
                       ("userID", "eraGroup", "embedding", "abInitialEmbedding", "updatedAt")
                   VALUES (%s, %s, %s::extensions.vector, %s::extensions.vector, clock_timestamp())''',
                (user_id, era, vector_text, vector_text),
            )
            # The array position comes from our constant mapping, never from user input.
            updated = connection.execute(
                f'UPDATE public.user_profile SET "isEraColdStart"[{index + 1}] = 1 '
                f'WHERE "userID" = %s AND "isEraColdStart"[{index + 1}] = 0', (user_id,),
            )
            if updated.rowcount != 1:
                raise DatabaseQueryError
            version = increase_version(connection, user_id)
            result = ColdStartResult(
                ColdStartSelectionResponse(eraGroup=era, isCompleted=True, changed=True), version)
        return result

    @staticmethod
    def _selected_vector(connection, era: EraGroup, performance_id: str) -> str:
        """Validate the approved performance in the database; return its stored vector text.

        An approved performance that is missing or inconsistent is a server data problem
        (500), not a client error. The exact stored text is reused for both vectors.
        """
        row = connection.execute(
            '''SELECT p."compositionID", p."eraGroup" AS "performanceEra",
                      c."eraGroup" AS "compositionEra",
                      p."performanceEmbedding"::text AS "embedding"
               FROM public.performance p
               JOIN public.composition c ON c."compositionID" = p."compositionID"
               WHERE p."performanceID" = %s''', (performance_id,),
        ).fetchone()
        if row is None:
            raise DatabaseQueryError
        if (validated_era(row["performanceEra"], row["compositionEra"]) != era
                or row["compositionID"] != question_for(era).composition_id):
            raise DatabaseQueryError
        valid_vector(row["embedding"])
        return row["embedding"]
