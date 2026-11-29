from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator


class UserProfile(BaseModel):
    userID: UUID
    nickname: str | None
    isEraColdStart: Annotated[list[Literal[0, 1]], Field(min_length=3, max_length=3)]
    eraKeyword: list[list[str | None]] | None


class NicknameUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    nickname: Annotated[str, StringConstraints(
        strict=True, strip_whitespace=True, min_length=1, max_length=30,
    )]

    @field_validator("nickname")
    @classmethod
    def reject_nul(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("Nickname must not contain NUL characters")
        return value
