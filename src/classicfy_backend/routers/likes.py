import logging
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Request, Response
from pydantic import AfterValidator

from classicfy_backend.auth import CurrentUser
from classicfy_backend.config import Settings
from classicfy_backend.repositories.likes import LikeRepository, PerformanceNotFound, ProfileNotFound
from classicfy_backend.schemas.catalog import ErrorResponse
from classicfy_backend.schemas.likes import LikeListResponse, LikeMutationResponse

logger = logging.getLogger("classicfy.embedding")

router = APIRouter(
    prefix="/api/v1/users/me/likes", tags=["likes"],
    responses={
        401: {"model": ErrorResponse, "description": "Invalid or missing access token"},
        403: {"model": ErrorResponse, "description": "Anonymous users are not allowed"},
        404: {"model": ErrorResponse, "description": "User profile or performance not found"},
        500: {"model": ErrorResponse, "description": "Internal server error"},
        503: {"model": ErrorResponse, "description": "Database or authentication unavailable"},
    },
)


def get_repository() -> LikeRepository:
    return LikeRepository(Settings())


def reject_nul(value: str) -> str:
    if "\x00" in value:
        raise ValueError("Performance ID must not contain NUL characters")
    return value


def missing_resource_error(exc: ProfileNotFound | PerformanceNotFound) -> HTTPException:
    detail = "User profile not found" if isinstance(exc, ProfileNotFound) else "Performance not found"
    return HTTPException(status_code=404, detail=detail)


def schedule_embedding(request: Request, user_id: UUID, result: LikeMutationResponse) -> None:
    """After COMMIT only; a scheduling problem must never turn a saved like into an error."""
    if not result.changed:
        return
    try:
        scheduler = getattr(request.app.state, "embedding_scheduler", None)
        version = result._request_version
        if scheduler is not None and version is not None:
            scheduler.notify(user_id, version)
    except Exception:
        logger.warning("failed to schedule embedding calculation user=%s", user_id)


Repository = Annotated[LikeRepository, Depends(get_repository)]
PerformanceID = Annotated[str, Path(min_length=1), AfterValidator(reject_nul)]


@router.put(
    "/{performanceID}", response_model=LikeMutationResponse,
    responses={201: {"model": LikeMutationResponse, "description": "Like created"}},
)
def put_like(performanceID: PerformanceID, user_id: CurrentUser, repository: Repository,
             response: Response, request: Request):
    try:
        result = repository.put(user_id, performanceID)
    except (ProfileNotFound, PerformanceNotFound) as exc:
        raise missing_resource_error(exc) from None
    schedule_embedding(request, user_id, result)
    response.status_code = 201 if result.changed else 200
    return result


@router.delete("/{performanceID}", response_model=LikeMutationResponse)
def delete_like(performanceID: PerformanceID, user_id: CurrentUser, repository: Repository, request: Request):
    try:
        result = repository.delete(user_id, performanceID)
    except (ProfileNotFound, PerformanceNotFound) as exc:
        raise missing_resource_error(exc) from None
    schedule_embedding(request, user_id, result)
    return result


@router.get("", response_model=LikeListResponse)
def list_likes(user_id: CurrentUser, repository: Repository):
    try:
        return repository.list(user_id)
    except ProfileNotFound as exc:
        raise missing_resource_error(exc) from None
