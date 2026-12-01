"""Shared builders for AI embedding tests (no real AI server or DB involved)."""

import asyncio
from datetime import datetime, timedelta, timezone

from classicfy_backend.schemas.ai import LikeInput, Snapshot
from conftest import USER_A

KST = timezone(timedelta(hours=9))
ERAS = ("baroque", "classical_transition", "romantic_impressionist")


def unit(position=0):
    """Exactly L2-normalized 64-d vector (one-hot) so norm validation is exact."""
    vector = [0.0] * 64
    vector[position % 64] = 1.0
    return vector


def like(pid, composition, era, position=0, created=None):
    return LikeInput(pid, composition, era, unit(position),
                     created or datetime(2026, 11, 26, 12, tzinfo=KST))


def snapshot(ab=(), likes=(), version=11, user_id=USER_A):
    return Snapshot(user_id=user_id, version=version,
                    ab_profiles={era: unit(index) for index, era in enumerate(ab)}, likes=list(likes))


def era_entry(era, like_count, work_count, weight, position=5):
    return {"eraGroup": era, "embedding": unit(position), "likeCount": like_count,
            "workCount": work_count, "abWeight": weight}


def valid_response(snap, **overrides):
    """Build a contract-correct response for `snap` (stats derived independently)."""
    entries = []
    for era in sorted(snap.target_eras):
        in_era = [item for item in snap.likes if item.era_group == era]
        works = len({item.composition_id for item in in_era})
        weight = 0.0 if era not in snap.ab_profiles else {0: 1.0, 1: 0.3}.get(works, 0.0)
        entries.append(era_entry(era, len(in_era), works, weight))
    body = {"userID": str(snap.user_id), "requestVersion": snap.version,
            "computedAt": "2026-12-01T01:00:00Z", "eraEmbeddings": entries}
    body.update(overrides)
    return body


async def wait_idle(scheduler, timeout=60.0):
    """Await the per-user scheduler tasks themselves (no polling, no sleeps).

    The timeout is only a hang guard that fails loudly with the scheduler state.
    """
    tasks = [state.task for state in scheduler.states.values() if state.task is not None]
    if tasks:
        _done, pending = await asyncio.wait(tasks, timeout=timeout)
        assert not pending, f"scheduler hung: {scheduler.states}"
