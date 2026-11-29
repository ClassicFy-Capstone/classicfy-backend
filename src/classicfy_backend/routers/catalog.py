from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query

from classicfy_backend.auth import get_current_user
from classicfy_backend.config import Settings
from classicfy_backend.repositories.catalog import CatalogRepository
from classicfy_backend.schemas.catalog import (
    Composition, CompositionPage, EraGroup, ErrorResponse, PerformanceDetail, PerformanceList,
)

router = APIRouter(
    prefix="/api/v1",
    tags=["catalog"],
    dependencies=[Depends(get_current_user)],
    responses={
        401: {"model": ErrorResponse, "description": "Invalid or missing access token"},
        403: {"model": ErrorResponse, "description": "Anonymous users are not allowed"},
        500: {"model": ErrorResponse, "description": "Internal server error"},
        503: {"model": ErrorResponse, "description": "Database or authentication unavailable"},
    },
)


def get_repository() -> CatalogRepository:
    return CatalogRepository(Settings())


Repository = Annotated[CatalogRepository, Depends(get_repository)]
CompositionID = Annotated[str, Path(min_length=1)]
PerformanceID = Annotated[str, Path(min_length=1)]


@router.get("/compositions", response_model=CompositionPage)
def list_compositions(
    repository: Repository,
    q: Annotated[str | None, Query(max_length=100)] = None,
    eraGroup: EraGroup | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    return repository.list_compositions(q.strip() if q else "", eraGroup, limit, offset)


@router.get(
    "/compositions/{compositionID}", response_model=Composition,
    responses={404: {"model": ErrorResponse, "description": "Composition not found"}},
)
def get_composition(compositionID: CompositionID, repository: Repository):
    result = repository.get_composition(compositionID)
    if result is None:
        raise HTTPException(status_code=404, detail="Composition not found")
    return result


@router.get(
    "/compositions/{compositionID}/performances", response_model=PerformanceList,
    responses={404: {"model": ErrorResponse, "description": "Composition not found"}},
)
def list_performances(compositionID: CompositionID, repository: Repository):
    result = repository.list_performances(compositionID)
    if result is None:
        raise HTTPException(status_code=404, detail="Composition not found")
    return result


@router.get(
    "/performances/{performanceID}", response_model=PerformanceDetail,
    responses={404: {"model": ErrorResponse, "description": "Performance not found"}},
)
def get_performance(performanceID: PerformanceID, repository: Repository):
    result = repository.get_performance(performanceID)
    if result is None:
        raise HTTPException(status_code=404, detail="Performance not found")
    return result
