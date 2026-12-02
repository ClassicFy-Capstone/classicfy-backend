"""In-process, per-user trailing-edge debounce scheduler for AI embedding calculation.

Single event loop, single Uvicorn worker. All state is mutated only on the loop thread;
`notify`/`ensure_current` are the thread-safe entry points for synchronous routers.
There is exactly one asyncio task per active user, so a finishing run can never clear
the state of a newer run, and "latest change" is just `latest_version`/`last_change`.
The queue is memory-only: pending work is lost on restart (see docs).
"""

import asyncio
import logging
from dataclasses import dataclass, field
from uuid import UUID

import httpx

from classicfy_backend.config import Settings
from classicfy_backend.services.ai_client import PermanentEmbeddingError, TransientEmbeddingError
from classicfy_backend.services.embedding_service import EmbeddingService

logger = logging.getLogger("classicfy.embedding")


@dataclass
class UserState:
    latest_version: int = -1   # highest requestVersion known to need computing
    done_version: int = -1     # highest version stored (or confirmed empty) in this process
    failed_version: int | None = None  # version whose retries were exhausted / was permanent
    last_change: float = 0.0   # loop.time() of the last accepted real change
    task: asyncio.Task | None = field(default=None, repr=False)


@dataclass(frozen=True)
class UserStateSnapshot:
    latest_version: int
    done_version: int
    failed_version: int | None
    running: bool  # a per-user task is pending, debouncing, computing or retrying


class EmbeddingScheduler:
    def __init__(self, settings: Settings, service: EmbeddingService, http: httpx.AsyncClient | None = None):
        self.settings = settings
        self.service = service
        self.http = http
        self.states: dict[UUID, UserState] = {}
        self.loop: asyncio.AbstractEventLoop | None = None
        self.semaphore: asyncio.Semaphore | None = None
        self.closing = False
        self.active = 0       # runs currently inside the global concurrency gate
        self.max_active = 0   # observed peak, for tests/diagnostics

    async def start(self) -> None:
        self.loop = asyncio.get_running_loop()
        self.semaphore = asyncio.Semaphore(self.settings.ai_max_concurrency)
        self.closing = False

    async def stop(self) -> None:
        self.closing = True
        tasks = [state.task for state in self.states.values() if state.task is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self.http is not None:
            await self.http.aclose()

    # ---- thread-safe entry points -------------------------------------------------
    def notify(self, user_id: UUID, version: int) -> None:
        """A committed, real taste change produced `version`. Safe from any thread."""
        self._submit(self._on_change, user_id, version)

    def ensure_current(self, user_id: UUID, version: int) -> None:
        """Future recommendation API hook: make sure `version` has been computed.

        Needed after a restart, when the in-memory state was lost. No-op if this version
        was already computed or already failed in this process (no unbounded re-registration).
        """
        self._submit(self._on_change, user_id, version)

    def status(self, user_id: UUID) -> UserState | None:
        return self.states.get(user_id)

    def state_snapshot(self, user_id: UUID) -> "UserStateSnapshot | None":
        """Immutable, read-only copy of one user's state for threads other than the loop thread.

        The loop thread mutates several fields one by one, so two identical consecutive reads
        are required; an unstable read yields None ("state unknown"). None also means: no state
        for this user (e.g. after a restart) or the scheduler is not running.
        """
        if self.loop is None or self.closing:
            return None
        for _ in range(3):
            first, second = self._read_state(user_id), self._read_state(user_id)
            if first == second:
                return first
        return None

    def _read_state(self, user_id: UUID) -> "UserStateSnapshot | None":
        state = self.states.get(user_id)
        if state is None:
            return None
        task = state.task
        return UserStateSnapshot(
            latest_version=state.latest_version, done_version=state.done_version,
            failed_version=state.failed_version, running=task is not None and not task.done(),
        )

    def _submit(self, callback, *args) -> None:
        loop = self.loop
        if loop is None or self.closing:
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        try:
            if running is loop:
                callback(*args)
            else:
                loop.call_soon_threadsafe(callback, *args)
        except RuntimeError:  # loop already closed during shutdown
            pass

    # ---- loop-thread logic --------------------------------------------------------
    def _on_change(self, user_id: UUID, version: int) -> None:
        if self.closing:
            return
        state = self.states.setdefault(user_id, UserState())
        # Out-of-order / duplicate / already-computed events must not reset the debounce.
        if version <= state.latest_version or version <= state.done_version:
            return
        if state.failed_version is not None and version <= state.failed_version:
            return
        state.latest_version = version
        state.failed_version = None
        state.last_change = self.loop.time()
        if state.task is None:
            state.task = self.loop.create_task(self._run_user(user_id, state))

    async def _debounce(self, state: UserState) -> None:
        while True:
            remaining = state.last_change + self.settings.ai_debounce_seconds - self.loop.time()
            if remaining <= 0:
                return
            await asyncio.sleep(remaining)

    def _retry_delay(self, retry_number: int) -> float:
        delays = self.settings.ai_retry_delays_seconds
        if not delays:
            return 0.0
        return delays[min(retry_number - 1, len(delays) - 1)]

    async def _run_user(self, user_id: UUID, state: UserState) -> None:
        try:
            while not self.closing:
                await self._debounce(state)
                target = state.latest_version
                if target <= state.done_version:
                    break
                await self._compute(user_id, state, target)
                if state.latest_version <= max(state.done_version, state.failed_version or -1):
                    break
        except asyncio.CancelledError:
            raise
        except Exception:  # never let a scheduler bug kill the loop silently
            logger.exception("embedding scheduler failure user=%s", user_id)
        finally:
            state.task = None

    async def _compute(self, user_id: UUID, state: UserState, target: int) -> None:
        """Run one logical job (initial attempt + limited retries). Updates state only."""
        failures = 0
        while True:
            try:
                async with self.semaphore:
                    if state.latest_version > target:
                        # A newer real change arrived while waiting for a slot (first attempt
                        # or retry). Give up the slot and debounce again; never wait while holding it.
                        return
                    self.active += 1
                    self.max_active = max(self.max_active, self.active)
                    try:
                        outcome = await self.service.process(user_id)
                    finally:
                        self.active -= 1
            except TransientEmbeddingError as exc:
                failures += 1
                logger.warning("transient embedding failure user=%s attempt=%d: %s", user_id, failures, exc)
                if failures > self.settings.ai_max_retries:
                    state.failed_version = target
                    logger.error("embedding retries exhausted user=%s version=%s", user_id, target)
                    return
                await asyncio.sleep(self._retry_delay(failures))
                if state.latest_version > target:
                    return  # a newer real change took over; restart with a fresh debounce
                continue
            except PermanentEmbeddingError as exc:
                state.failed_version = target
                logger.error("permanent embedding failure user=%s version=%s: %s", user_id, target, exc)
                return
            except Exception:
                # Unexpected bug while processing `target`: fail only that version (not retried,
                # not re-registered). A newer registered version is still processed by the caller.
                state.failed_version = target
                logger.exception("unexpected embedding failure user=%s version=%s", user_id, target)
                return
            if outcome.status == "gone":
                state.done_version = max(state.done_version, target)
            elif outcome.status == "stale":
                # A newer commit exists; its notify may not have arrived yet. Recompute fresh.
                state.latest_version = max(state.latest_version, outcome.version)
                state.last_change = self.loop.time()
            else:  # stored / empty: the snapshot version is now covered
                state.done_version = max(state.done_version, outcome.version)
                state.failed_version = None
            return
