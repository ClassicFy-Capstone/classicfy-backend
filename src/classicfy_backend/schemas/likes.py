from datetime import datetime, timezone
from typing import Annotated, Self

from pydantic import AfterValidator, AwareDatetime, BaseModel, Field, PrivateAttr, model_validator

from classicfy_backend.schemas.catalog import EraGroup, PerformanceFeatures, PerformanceKeywords


def as_utc(value: datetime) -> datetime:
    return value.astimezone(timezone.utc)


UTCDatetime = Annotated[AwareDatetime, AfterValidator(as_utc)]


class LikeMutationResponse(BaseModel):
    performanceID: str
    isLiked: bool
    changed: bool
    createdAt: UTCDatetime | None
    # Internal only (never serialized): requestVersion committed by this change.
    _request_version: int | None = PrivateAttr(default=None)

    @model_validator(mode="after")
    def check_timestamp(self) -> Self:
        if self.isLiked != (self.createdAt is not None):
            raise ValueError("Liked responses require a timestamp; cancellations require null")
        return self


class LikedPerformance(BaseModel):
    performanceID: str
    compositionID: str
    compositionTitle: str | None
    composerID: str
    composerName: str | None
    artistID: str
    artistName: str | None
    eraGroup: EraGroup
    createdAt: UTCDatetime
    # Same as the catalog performance fields; both null until the features are loaded.
    features: PerformanceFeatures | None
    keywords: PerformanceKeywords | None


class LikeListResponse(BaseModel):
    items: list[LikedPerformance]
    total: int = Field(ge=0)

    @model_validator(mode="after")
    def check_total(self) -> Self:
        if self.total != len(self.items):
            raise ValueError("Total must match the number of items")
        return self
