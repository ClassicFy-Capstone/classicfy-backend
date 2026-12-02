"""Shared, router-level hook that hands a committed taste change to the embedding scheduler."""

import logging
from uuid import UUID

from fastapi import Request

logger = logging.getLogger("classicfy.embedding")


def get_scheduler(request: Request):
    return getattr(request.app.state, "embedding_scheduler", None)


def read_scheduler_state(request: Request, user_id: UUID):
    """Read-only scheduler state for freshness; any problem means 'unknown' (None)."""
    try:
        scheduler = get_scheduler(request)
        return scheduler.state_snapshot(user_id) if scheduler is not None else None
    except Exception as exc:
        logger.warning("failed to read embedding scheduler state user=%s: %s", user_id, type(exc).__name__)
        return None


def request_embedding_refresh(request: Request, user_id: UUID, version: int) -> None:
    """Ask for an asynchronous refresh after the read transaction ended; never raises."""
    try:
        scheduler = get_scheduler(request)
        if scheduler is not None:
            scheduler.ensure_current(user_id, version)
    except Exception as exc:
        logger.warning("failed to schedule embedding refresh user=%s: %s", user_id, type(exc).__name__)


def notify_embedding_change(request: Request, user_id: UUID, changed: bool, version: int | None) -> None:
    """Call only after COMMIT; a scheduling problem must never turn a saved change into an error.

    `version` is the requestVersion committed by this very change. Nothing is scheduled for
    unchanged requests, when no scheduler is configured, or when no version was produced.
    """
    if not changed:
        return
    try:
        scheduler = getattr(request.app.state, "embedding_scheduler", None)
        if scheduler is not None and version is not None:
            scheduler.notify(user_id, version)
    except Exception:
        logger.warning("failed to schedule embedding calculation user=%s", user_id)
