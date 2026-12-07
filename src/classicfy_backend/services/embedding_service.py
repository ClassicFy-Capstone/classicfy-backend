"""One calculation pass: snapshot -> AI call -> validate -> version-guarded save."""

import asyncio
import logging
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from classicfy_backend.config import Settings
from classicfy_backend.era_taste import snapshot_keywords
from classicfy_backend.db import DatabaseQueryError, DatabaseUnavailable
from classicfy_backend.repositories.embeddings import EmbeddingRepository, SnapshotDataError
from classicfy_backend.repositories.likes import ProfileNotFound
from classicfy_backend.schemas.ai import ContractError, build_request, validate_response
from classicfy_backend.services.ai_client import (
    AIClient, PermanentEmbeddingError, TransientEmbeddingError, build_http_client,
)

logger = logging.getLogger("classicfy.embedding")


@dataclass(frozen=True)
class ProcessOutcome:
    # stored: results saved; empty: nothing to compute; stale: DB version moved, nothing saved;
    # gone: profile no longer exists.
    status: Literal["stored", "empty", "stale", "gone"]
    version: int  # snapshot version (stored/empty) or newer DB version (stale)


def era_keyword_updates(snapshot):
    """eraKeyword updates for the snapshot; never allowed to block the embedding save."""
    try:
        return snapshot_keywords(snapshot)
    except Exception:  # noqa: BLE001  (keyword data problems must not stop recommendations)
        logger.exception("eraKeyword computation failed user=%s; keywords left unchanged", snapshot.user_id)
        return None


class EmbeddingService:
    def __init__(self, repository: EmbeddingRepository, ai_client: AIClient):
        self.repository = repository
        self.ai_client = ai_client

    async def process(self, user_id: UUID) -> ProcessOutcome:
        # Blocking psycopg runs in worker threads. No DB connection or lock is held
        # while awaiting the AI server: snapshot and save are separate transactions.
        try:
            snapshot = await asyncio.to_thread(self.repository.load_snapshot, user_id)
        except ProfileNotFound:
            return ProcessOutcome("gone", -1)
        except (DatabaseUnavailable, DatabaseQueryError):
            raise TransientEmbeddingError("snapshot read failed") from None
        except SnapshotDataError:
            raise PermanentEmbeddingError("invalid stored taste data") from None
        if snapshot.is_empty:
            return ProcessOutcome("empty", snapshot.version)
        try:
            payload = build_request(snapshot)
        except ContractError:
            raise PermanentEmbeddingError("invalid request data") from None
        body = await self.ai_client.calculate(payload)
        try:
            results = validate_response(snapshot, body)
        except ContractError as exc:
            raise PermanentEmbeddingError(f"invalid AI response: {exc}") from None
        keywords = era_keyword_updates(snapshot)
        try:
            outcome = await asyncio.to_thread(self.repository.save_results, snapshot, results, keywords)
        except ProfileNotFound:
            return ProcessOutcome("gone", -1)
        except (DatabaseUnavailable, DatabaseQueryError):
            raise TransientEmbeddingError("result save failed") from None
        if outcome.stored:
            return ProcessOutcome("stored", snapshot.version)
        logger.info("discarded stale AI response user=%s sent=%s current=%s",
                    user_id, snapshot.version, outcome.current_version)
        return ProcessOutcome("stale", outcome.current_version)


def build_scheduler(settings: Settings, transport=None):
    """Return a scheduler, or None when no AI server is configured."""
    from classicfy_backend.services.embedding_scheduler import EmbeddingScheduler

    if not settings.ai_server_url or not settings.ai_server_url.strip():
        return None
    http = build_http_client(settings, transport)
    service = EmbeddingService(EmbeddingRepository(settings), AIClient(http))
    return EmbeddingScheduler(settings, service, http)
