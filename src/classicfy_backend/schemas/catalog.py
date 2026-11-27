from typing import Literal

from pydantic import BaseModel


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
