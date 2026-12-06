"""Read-only snapshot for one recommendation request.

Profile state, the user's era embedding and all candidate performances are read inside ONE
REPEATABLE READ, READ ONLY transaction (`read_connection`), so they describe the same moment.
Nothing is written and the connection is closed before the caller does anything else.
"""

from dataclasses import dataclass
from uuid import UUID

from classicfy_backend.config import Settings
from classicfy_backend.db import DatabaseQueryError, read_connection
from classicfy_backend.eras import ERA_COLD_START_INDEX
from classicfy_backend.performance_features import FEATURE_SELECT
from classicfy_backend.repositories.cold_start import validated_flags
from classicfy_backend.repositories.likes import ProfileNotFound


@dataclass(frozen=True)
class RecommendationData:
    composition_era: str | None        # None when missing or not a supported era
    request_version: int
    has_any_taste_input: bool          # Cold Start flag or current like in ANY era
    era_has_taste_input: bool          # same, restricted to the composition's era
    embedding_row_present: bool
    user_embedding: str | None         # current `embedding` as pgvector text (never abInitialEmbedding)
    candidates: list[dict]             # catalog order; includes "embedding" text and metadata
    era_cold_start_completed: bool = False  # diagnostics only: completed A/B must have an embedding row


class RecommendationRepository:
    def __init__(self, settings: Settings):
        self.settings = settings

    def load(self, user_id: UUID, composition_id: str) -> RecommendationData | None:
        """None when the composition does not exist; ProfileNotFound when the profile is missing."""
        with read_connection(self.settings) as connection:
            composition = connection.execute(
                'SELECT "eraGroup" FROM public.composition WHERE "compositionID" = %s', (composition_id,),
            ).fetchone()
            if composition is None:
                return None
            profile = connection.execute(
                'SELECT "requestVersion", "isEraColdStart" FROM public.user_profile WHERE "userID" = %s',
                (user_id,),
            ).fetchone()
            if profile is None:
                raise ProfileNotFound
            flags = validated_flags(profile["isEraColdStart"])
            version = profile["requestVersion"]
            if type(version) is not int or version < 0:
                raise DatabaseQueryError

            era = composition["eraGroup"]
            era = era if era in ERA_COLD_START_INDEX else None
            has_any_like = connection.execute(
                'SELECT EXISTS (SELECT 1 FROM public.user_like WHERE "userID" = %s) AS "found"', (user_id,),
            ).fetchone()["found"]
            era_has_input = False
            row_present, user_embedding = False, None
            if era is not None:
                era_has_input = flags[ERA_COLD_START_INDEX[era]] == 1 or connection.execute(
                    '''SELECT EXISTS (
                           SELECT 1 FROM public.user_like l
                           JOIN public.performance p ON p."performanceID" = l."performanceID"
                           JOIN public.composition c ON c."compositionID" = p."compositionID"
                           WHERE l."userID" = %s AND p."eraGroup" = %s AND c."eraGroup" = %s
                       ) AS "found"''', (user_id, era, era),
                ).fetchone()["found"]
                if era_has_input:
                    row = connection.execute(
                        '''SELECT "embedding"::text AS "embedding" FROM public.user_era_embedding
                           WHERE "userID" = %s AND "eraGroup" = %s''', (user_id, era),
                    ).fetchone()
                    row_present = row is not None
                    user_embedding = row["embedding"] if row else None
            candidates = connection.execute(
                f'''SELECT p."performanceID", p."artistID", a."name" AS "artistName",
                          p."albumName", p."eraGroup", p."youtubeVideoID",
                          p."clipStartSeconds", p."clipEndSeconds", p."fullDurationSeconds",
                          p."performanceEmbedding"::text AS "embedding", {FEATURE_SELECT}
                   FROM public.performance p JOIN public.artist a ON a."artistID" = p."artistID"
                   WHERE p."compositionID" = %s
                   ORDER BY a."name" ASC NULLS LAST, p."performanceID" ASC''', (composition_id,),
            ).fetchall()
        return RecommendationData(
            composition_era=era, request_version=version,
            era_cold_start_completed=era is not None and flags[ERA_COLD_START_INDEX[era]] == 1,
            has_any_taste_input=any(flag == 1 for flag in flags) or has_any_like,
            era_has_taste_input=era_has_input, embedding_row_present=row_present,
            user_embedding=user_embedding, candidates=candidates,
        )
