from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError

from classicfy_backend.auth import CurrentUser
from classicfy_backend.config import Settings
from classicfy_backend.repositories.cold_start import (
    ColdStartRepository, PerformanceNotApproved, PersonalizationExists,
)
from classicfy_backend.repositories.likes import ProfileNotFound
from classicfy_backend.routers.scheduling import notify_embedding_change
from classicfy_backend.schemas.catalog import EraGroup, ErrorResponse
from classicfy_backend.schemas.cold_start import (
    ColdStartSelectionRequest, ColdStartSelectionResponse, ColdStartStatusResponse,
)

router = APIRouter(
    prefix="/api/v1/users/me/cold-start", tags=["cold-start"],
    responses={
        401: {"model": ErrorResponse, "description": "Invalid or missing access token"},
        403: {"model": ErrorResponse, "description": "Anonymous users are not allowed"},
        404: {"model": ErrorResponse, "description": "User profile not found"},
        500: {"model": ErrorResponse, "description": "Internal server error"},
        503: {"model": ErrorResponse, "description": "Database or authentication unavailable"},
    },
)


def get_repository() -> ColdStartRepository:
    return ColdStartRepository(Settings())


Repository = Annotated[ColdStartRepository, Depends(get_repository)]


def profile_not_found() -> HTTPException:
    return HTTPException(status_code=404, detail="User profile not found")


@router.get("", response_model=ColdStartStatusResponse)
def get_cold_start_status(user_id: CurrentUser, repository: Repository):
    """Advisory state of the three eras; the submit call re-validates everything."""
    try:
        return repository.get_status(user_id)
    except ProfileNotFound:
        raise profile_not_found() from None


@router.post(
    "/{eraGroup}/selection", response_model=ColdStartSelectionResponse, status_code=201,
    responses={
        200: {"model": ColdStartSelectionResponse,
              "description": "The era was already completed; nothing was changed"},
        201: {"model": ColdStartSelectionResponse, "description": "Cold Start completed for the era"},
        409: {"model": ErrorResponse, "description": "personalization exists: the era already has likes or an embedding"},
        422: {"description": "Invalid era, request body, or a performance that is not an approved option"},
    },
)
def submit_selection(eraGroup: EraGroup, body: ColdStartSelectionRequest, user_id: CurrentUser,
                     repository: Repository, request: Request, response: Response):
    try:
        result = repository.submit_selection(user_id, eraGroup, body.performanceID)
    except ProfileNotFound:
        raise profile_not_found() from None
    except PerformanceNotApproved:
        # Same shape as every other 422; the submitted value is not echoed.
        raise RequestValidationError([{
            "type": "value_error", "loc": ("body", "performanceID"),
            "msg": "Performance is not an approved option for this era",
        }]) from None
    except PersonalizationExists as exc:
        raise HTTPException(status_code=409, detail=exc.detail) from None
    # The repository returned, so its transaction is COMMITTED. Only a real change has a version.
    notify_embedding_change(request, user_id, result.response.changed, result.request_version)
    response.status_code = 201 if result.response.changed else 200
    return result.response
