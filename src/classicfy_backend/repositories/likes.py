from uuid import UUID

from classicfy_backend.config import Settings
from classicfy_backend.db import DatabaseQueryError, read_connection, write_connection
from classicfy_backend.eras import ERA_COLD_START_INDEX
from classicfy_backend.performance_features import FEATURE_SELECT, with_features
from classicfy_backend.repositories.era_keywords import clear_era_keyword
from classicfy_backend.schemas.catalog import EraGroup
from classicfy_backend.schemas.likes import LikeListResponse, LikeMutationResponse


class ProfileNotFound(Exception):
    pass


class PerformanceNotFound(Exception):
    pass


def validated_era(performance_era: str | None, composition_era: str | None) -> EraGroup:
    if performance_era not in ERA_COLD_START_INDEX or performance_era != composition_era:
        raise DatabaseQueryError
    return performance_era


def lock_profile(connection, user_id: UUID) -> list[int]:
    # All future taste writers (Cold Start / AI storage) must acquire this first.
    profile = connection.execute(
        'SELECT "isEraColdStart" FROM public.user_profile WHERE "userID" = %s FOR UPDATE',
        (user_id,),
    ).fetchone()
    if profile is None:
        raise ProfileNotFound
    flags = profile["isEraColdStart"]
    if (not isinstance(flags, list) or len(flags) != 3
            or any(type(flag) is not int or flag not in (0, 1) for flag in flags)):
        raise DatabaseQueryError
    return flags


def get_performance_era(connection, performance_id: str) -> EraGroup:
    row = connection.execute(
        '''SELECT p."eraGroup", c."eraGroup" AS "compositionEraGroup"
           FROM public.performance p
           JOIN public.composition c ON c."compositionID" = p."compositionID"
           WHERE p."performanceID" = %s''', (performance_id,),
    ).fetchone()
    if row is None:
        raise PerformanceNotFound
    return validated_era(row["eraGroup"], row["compositionEraGroup"])


def increase_version(connection, user_id: UUID) -> int:
    result = connection.execute(
        '''UPDATE public.user_profile SET "requestVersion" = "requestVersion" + 1
           WHERE "userID" = %s RETURNING "requestVersion"''', (user_id,),
    ).fetchone()
    if result is None:
        raise DatabaseQueryError
    return result["requestVersion"]


class LikeRepository:
    def __init__(self, settings: Settings):
        self.settings = settings

    def put(self, user_id: UUID, performance_id: str) -> LikeMutationResponse:
        with write_connection(self.settings) as connection:
            lock_profile(connection, user_id)
            get_performance_era(connection, performance_id)
            row = connection.execute(
                '''INSERT INTO public.user_like ("performanceID", "userID", "createdAt")
                   VALUES (%s, %s, clock_timestamp())
                   ON CONFLICT ("performanceID", "userID") DO NOTHING
                   RETURNING "performanceID", "createdAt"''', (performance_id, user_id),
            ).fetchone()
            changed = row is not None
            version = None
            if changed:
                version = increase_version(connection, user_id)
            else:
                row = connection.execute(
                    '''SELECT "performanceID", "createdAt" FROM public.user_like
                       WHERE "userID" = %s AND "performanceID" = %s''',
                    (user_id, performance_id),
                ).fetchone()
            if row is None:
                raise DatabaseQueryError
            result = LikeMutationResponse.model_validate({**row, "isLiked": True, "changed": changed})
            result._request_version = version
        return result

    def delete(self, user_id: UUID, performance_id: str) -> LikeMutationResponse:
        with write_connection(self.settings) as connection:
            flags = lock_profile(connection, user_id)
            era = get_performance_era(connection, performance_id)
            deleted = connection.execute(
                '''DELETE FROM public.user_like WHERE "userID" = %s AND "performanceID" = %s
                   RETURNING "performanceID"''', (user_id, performance_id),
            ).fetchone()
            version = None
            if deleted is not None:
                version = increase_version(connection, user_id)
                if flags[ERA_COLD_START_INDEX[era]] == 0:
                    # Validate and count from one statement snapshot. The profile
                    # lock serializes taste writers, not concurrent catalog edits.
                    supported_eras = list(ERA_COLD_START_INDEX)
                    remaining = connection.execute(
                        '''SELECT COALESCE(bool_or(
                               p."eraGroup" IS NULL OR c."eraGroup" IS NULL
                               OR NOT (p."eraGroup" = ANY(%s::text[]))
                               OR NOT (c."eraGroup" = ANY(%s::text[]))
                               OR p."eraGroup" IS DISTINCT FROM c."eraGroup"
                           ), false) AS "invalid",
                           COALESCE(bool_or(
                               p."eraGroup" = %s AND c."eraGroup" = %s
                           ), false) AS "remaining"
                           FROM public.user_like l
                           JOIN public.performance p ON p."performanceID" = l."performanceID"
                           JOIN public.composition c ON c."compositionID" = p."compositionID"
                           WHERE l."userID" = %s''',
                        (supported_eras, supported_eras, era, era, user_id),
                    ).fetchone()
                    if remaining["invalid"]:
                        raise DatabaseQueryError
                    if not remaining["remaining"]:
                        connection.execute(
                            '''DELETE FROM public.user_era_embedding
                               WHERE "userID" = %s AND "eraGroup" = %s''', (user_id, era),
                        )
                        # The era has no taste input left: clear its keywords with the row.
                        clear_era_keyword(connection, user_id, era)
            result = LikeMutationResponse(
                performanceID=performance_id, isLiked=False, changed=deleted is not None, createdAt=None,
            )
            result._request_version = version
        return result

    def list(self, user_id: UUID) -> LikeListResponse:
        with read_connection(self.settings) as connection:
            profile = connection.execute(
                'SELECT "userID" FROM public.user_profile WHERE "userID" = %s', (user_id,),
            ).fetchone()
            if profile is None:
                raise ProfileNotFound
            rows = connection.execute(
                f'''SELECT l."performanceID", p."compositionID", c."title" AS "compositionTitle",
                          c."composerID", co."name" AS "composerName", p."artistID",
                          a."name" AS "artistName", p."eraGroup", l."createdAt",
                          c."eraGroup" AS "compositionEraGroup", {FEATURE_SELECT}
                   FROM public.user_like l
                   JOIN public.performance p ON p."performanceID" = l."performanceID"
                   JOIN public.composition c ON c."compositionID" = p."compositionID"
                   JOIN public.composer co ON co."composerID" = c."composerID"
                   JOIN public.artist a ON a."artistID" = p."artistID"
                   WHERE l."userID" = %s
                   ORDER BY l."createdAt" DESC NULLS LAST, l."performanceID" ASC''', (user_id,),
            ).fetchall()
            for row in rows:
                validated_era(row["eraGroup"], row["compositionEraGroup"])
            items = [with_features(row) for row in rows]
            result = LikeListResponse(items=items, total=len(items))
        return result
