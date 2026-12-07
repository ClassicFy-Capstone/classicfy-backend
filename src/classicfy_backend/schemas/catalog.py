from typing import Annotated, Literal

from pydantic import BaseModel, Field


EraGroup = Literal["baroque", "classical_transition", "romantic_impressionist"]


class ErrorResponse(BaseModel):
    detail: str


class Composition(BaseModel):
    compositionID: str
    title: str | None
    composerID: str
    composerName: str | None
    eraGroup: EraGroup | None
    performanceCount: int


class CompositionPage(BaseModel):
    items: list[Composition]
    total: int
    limit: int
    offset: int


FeatureValue = Annotated[float, Field(ge=-1.0, le=1.0, allow_inf_nan=False)]


class PerformanceFeatures(BaseModel):
    """The five style features of one performance, by name (catalog-api.md)."""
    tempo: FeatureValue
    dynamics: FeatureValue
    rubato: FeatureValue
    articulation: FeatureValue
    pedaling: FeatureValue


class PerformanceKeywords(BaseModel):
    """Sign-derived keywords; an axis without a clear sign is null."""
    energy: Literal["역동적인", "차분한"] | None
    flexibility: Literal["밀당하는", "정석적인"] | None
    texture: Literal["부드러운", "또렷한"] | None


class PerformanceSummary(BaseModel):
    performanceID: str
    artistID: str
    artistName: str | None
    albumName: str | None
    eraGroup: EraGroup | None
    youtubeVideoID: str | None
    clipStartSeconds: float | None
    clipEndSeconds: float | None
    fullDurationSeconds: float | None
    # Both null until the features are loaded.
    features: PerformanceFeatures | None
    keywords: PerformanceKeywords | None


class PerformanceList(BaseModel):
    compositionID: str
    items: list[PerformanceSummary]
    total: int


class PerformanceDetail(PerformanceSummary):
    sourcePerformanceID: str | None
    compositionID: str
    compositionTitle: str | None
    composerID: str
    composerName: str | None
    relativeBinary: list[Literal[-1, 0, 1]] | None
    relativeValue: list[float] | None
