from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException

from classicfy_backend.auth import CurrentUser
from classicfy_backend.config import Settings
from classicfy_backend.repositories.users import UserRepository
from classicfy_backend.schemas.catalog import ErrorResponse
from classicfy_backend.schemas.users import NicknameUpdate, UserProfile

router = APIRouter(
    prefix="/api/v1/users/me", tags=["users"],
    responses={
        401: {"model": ErrorResponse, "description": "Invalid or missing access token"},
        403: {"model": ErrorResponse, "description": "Anonymous users are not allowed"},
        404: {"model": ErrorResponse, "description": "User profile not found"},
        500: {"model": ErrorResponse, "description": "Internal server error"},
        503: {"model": ErrorResponse, "description": "Database or authentication unavailable"},
    },
)


def get_repository() -> UserRepository:
    return UserRepository(Settings())


Repository = Annotated[UserRepository, Depends(get_repository)]


@router.post("/initialize", response_model=UserProfile)
def initialize(user_id: CurrentUser, repository: Repository):
    return repository.initialize(user_id)


@router.get("", response_model=UserProfile)
def get_profile(user_id: CurrentUser, repository: Repository):
    profile = repository.get(user_id)
    if profile is None:
        raise HTTPException(status_code=404, detail="User profile not found")
    return profile


@router.patch("", response_model=UserProfile)
def update_profile(body: NicknameUpdate, user_id: CurrentUser, repository: Repository):
    profile = repository.update_nickname(user_id, body.nickname)
    if profile is None:
        raise HTTPException(status_code=404, detail="User profile not found")
    return profile
