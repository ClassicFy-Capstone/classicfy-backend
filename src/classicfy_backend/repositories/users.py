from uuid import UUID

from classicfy_backend.config import Settings
from classicfy_backend.db import DatabaseQueryError, read_connection, write_connection
from classicfy_backend.schemas.users import UserProfile

PROFILE_COLUMNS = '"userID", "nickname", "isEraColdStart", "eraKeyword"'


class UserRepository:
    def __init__(self, settings: Settings):
        self.settings = settings

    def initialize(self, user_id: UUID) -> dict:
        with write_connection(self.settings) as connection:
            connection.execute(
                'INSERT INTO public.user_profile ("userID") VALUES (%s) '
                'ON CONFLICT ("userID") DO NOTHING', (user_id,),
            )
            # A separate READ COMMITTED statement sees a concurrent winner's commit.
            # A single INSERT/SELECT CTE could instead see an older snapshot.
            result = connection.execute(
                f'SELECT {PROFILE_COLUMNS} FROM public.user_profile WHERE "userID" = %s',
                (user_id,),
            ).fetchone()
            if result is None:
                raise DatabaseQueryError
            # Validate while the write transaction can still roll back.
            return UserProfile.model_validate(result).model_dump()

    def get(self, user_id: UUID) -> dict | None:
        with read_connection(self.settings) as connection:
            return connection.execute(
                f'SELECT {PROFILE_COLUMNS} FROM public.user_profile WHERE "userID" = %s',
                (user_id,),
            ).fetchone()

    def update_nickname(self, user_id: UUID, nickname: str) -> dict | None:
        with write_connection(self.settings) as connection:
            result = connection.execute(
                'UPDATE public.user_profile SET "nickname" = %s WHERE "userID" = %s '
                f'RETURNING {PROFILE_COLUMNS}', (nickname, user_id),
            ).fetchone()
            if result is None:
                return None
            return UserProfile.model_validate(result).model_dump()
