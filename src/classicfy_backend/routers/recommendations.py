import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Request
from pydantic import AfterValidator

from classicfy_backend.auth import CurrentUser
from classicfy_backend.config import Settings
from classicfy_backend.repositories.likes import ProfileNotFound
from classicfy_backend.repositories.recommendations import RecommendationRepository
from classicfy_backend.routers.scheduling import (
    get_scheduler, read_scheduler_state, request_embedding_refresh,
)
from classicfy_backend.schemas.catalog import ErrorResponse
from classicfy_backend.schemas.recommendations import RecommendationResponse
from classicfy_backend.services.ranking import build_recommendation

logger = logging.getLogger("classicfy.recommendation")

router = APIRouter(
    prefix="/api/v1", tags=["recommendations"],
    responses={
        401: {"model": ErrorResponse, "description": "Invalid or missing access token"},
        403: {"model": ErrorResponse, "description": "Anonymous users are not allowed"},
        404: {"model": ErrorResponse, "description": "Composition or user profile not found"},
        500: {"model": ErrorResponse, "description": "Internal server error"},
        503: {"model": ErrorResponse, "description": "Database or authentication unavailable"},
    },
)


def get_repository() -> RecommendationRepository:
    return RecommendationRepository(Settings())


def reject_nul(value: str) -> str:
    if "\x00" in value:
        raise ValueError("Composition ID must not contain NUL characters")
    return value


def log_data_problems(composition_id: str, user_id, data, response: RecommendationResponse) -> None:
    """Operator diagnostics only (IDs and counts, never vectors). The response stays a normal 200."""
    reason = response.unavailableReason
    if reason == "invalid_embedding":
        logger.warning("invalid stored user embedding user=%s era=%s", user_id, data.composition_era)
    elif reason == "not_computed" and data.era_cold_start_completed:
        # Not a normal "waiting for the first calculation": Cold Start stores the embedding itself.
        logger.warning("cold start completed but no usable embedding row user=%s era=%s",
                       user_id, data.composition_era)
    elif response.personalizationStatus == "personalized" and response.rankedCount < response.total:
        logger.warning("candidates without a usable embedding composition=%s unranked=%d of %d",
                       composition_id, response.total - response.rankedCount, response.total)


Repository = Annotated[RecommendationRepository, Depends(get_repository)]
CompositionID = Annotated[str, Path(min_length=1), AfterValidator(reject_nul)]


@router.get("/compositions/{compositionID}/recommendations", response_model=RecommendationResponse)
def get_recommendations(compositionID: CompositionID, user_id: CurrentUser,
                        repository: Repository, request: Request):
    """Rank every performance of one work by cosine similarity to the caller's era embedding.

    May indirectly ask the in-process scheduler to refresh the user's embeddings (AI call and
    user_era_embedding write) when their freshness cannot be established; it never waits for it.
    """
    # Scheduler state is read BEFORE the DB snapshot (see services.ranking.decide_freshness).
    state = read_scheduler_state(request, user_id)
    try:
        data = repository.load(user_id, compositionID)
    except ProfileNotFound:
        raise HTTPException(status_code=404, detail="User profile not found") from None
    if data is None:
        raise HTTPException(status_code=404, detail="Composition not found")
    outcome = build_recommendation(compositionID, data, state, get_scheduler(request) is not None)
    log_data_problems(compositionID, user_id, data, outcome.response)
    # The read transaction and its connection are already closed here.
    if outcome.refresh_wanted:
        request_embedding_refresh(request, user_id, data.request_version)
    return outcome.response
