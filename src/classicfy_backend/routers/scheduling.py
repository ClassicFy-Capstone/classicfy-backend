"""Shared, router-level hook that hands a committed taste change to the embedding scheduler."""

import logging
from uuid import UUID

from fastapi import Request

logger = logging.getLogger("classicfy.embedding")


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
