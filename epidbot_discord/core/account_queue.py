"""Per-account FIFO queue of turns.

EpidBot runs one turn per account at a time — a new ``start`` cancels the
turn in flight — so turns are serialized here instead of racing on the
server. Each account has a worker that takes turns in arrival order; a turn
cancelled while still queued is skipped without touching EpidBot.
"""

import asyncio
import logging
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from time import monotonic

logger = logging.getLogger(__name__)


@dataclass(slots=True, eq=False)
class TurnJob:
    """One queued turn: what to run, and whether it was cancelled meanwhile.

    Compared by identity (``eq=False``) so jobs can key dictionaries.
    """

    account_id: int
    conversation_id: str
    run: Callable[[], Awaitable[None]]
    #: Set to cancel; checked before the turn starts and observed while running.
    cancelled: asyncio.Event = field(default_factory=asyncio.Event)
    enqueued_at: float = field(default_factory=monotonic)

    @property
    def waited(self) -> float:
        return monotonic() - self.enqueued_at


@dataclass(slots=True)
class _AccountQueue:
    pending: deque[TurnJob] = field(default_factory=deque)
    running: TurnJob | None = None
    wake: asyncio.Event = field(default_factory=asyncio.Event)
    worker: asyncio.Task[None] | None = None


class AccountQueues:
    def __init__(self) -> None:
        self._accounts: dict[int, _AccountQueue] = {}
        self._closed = False

    async def submit(self, job: TurnJob) -> int:
        """Enqueue a turn; returns its position (0 = starts immediately)."""
        if self._closed:
            raise RuntimeError("Queues are closed")
        queue = self._accounts.setdefault(job.account_id, _AccountQueue())
        queue.pending.append(job)
        if queue.worker is None:
            queue.worker = asyncio.create_task(
                self._work(job.account_id, queue), name=f"epidbot-queue-{job.account_id}"
            )
        queue.wake.set()
        return self.position(job.account_id, job)

    def position(self, account_id: int, job: TurnJob) -> int:
        """0 while running or starting, otherwise the number of turns ahead."""
        queue = self._accounts.get(account_id)
        if queue is None:
            return 0
        if queue.running is job:
            return 0
        try:
            ahead = queue.pending.index(job)
        except ValueError:
            return 0
        return ahead + (1 if queue.running is not None else 0)

    def running(self, account_id: int) -> TurnJob | None:
        queue = self._accounts.get(account_id)
        return queue.running if queue is not None else None

    def pending(self, account_id: int) -> list[TurnJob]:
        queue = self._accounts.get(account_id)
        return list(queue.pending) if queue is not None else []

    def find(self, conversation_id: str, account_id: int | None = None) -> TurnJob | None:
        """The queued or running turn of a conversation, if any."""
        for owner, queue in self._accounts.items():
            if account_id is not None and owner != account_id:
                continue
            if queue.running is not None and queue.running.conversation_id == conversation_id:
                return queue.running
            for job in queue.pending:
                if job.conversation_id == conversation_id:
                    return job
        return None

    def cancel_pending(self, predicate: Callable[[TurnJob], bool]) -> int:
        """Remove queued turns matching ``predicate``; returns how many."""
        removed = 0
        for queue in self._accounts.values():
            keep = deque()
            for job in queue.pending:
                if predicate(job):
                    job.cancelled.set()
                    removed += 1
                else:
                    keep.append(job)
            queue.pending = keep
        return removed

    async def aclose(self, timeout_s: float = 5.0) -> None:
        """Stop accepting turns and wind everything down.

        Queued turns are dropped. A running turn is cancelled — which also
        tells EpidBot to stop — and its worker awaited, so nothing goes on
        using the services after they are closed.
        """
        self._closed = True
        workers: list[asyncio.Task[None]] = []
        for queue in self._accounts.values():
            for job in queue.pending:
                job.cancelled.set()
            queue.pending.clear()
            queue.wake.set()
            if queue.worker is not None:
                workers.append(queue.worker)
        if not workers:
            return
        for worker in workers:
            worker.cancel()
        _, still_running = await asyncio.wait(workers, timeout=timeout_s)
        if still_running:
            logger.error(
                "%d turn(s) did not stop within %.0fs of shutdown", len(still_running), timeout_s
            )

    async def _work(self, account_id: int, queue: _AccountQueue) -> None:
        try:
            while True:
                while not queue.pending:
                    if self._closed:
                        return
                    queue.wake.clear()
                    await queue.wake.wait()
                job = queue.pending.popleft()
                if job.cancelled.is_set():
                    continue
                queue.running = job
                try:
                    await job.run()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    logger.exception(
                        "Turn for conversation %s failed unexpectedly", job.conversation_id
                    )
                finally:
                    queue.running = None
        finally:
            queue.worker = None


__all__ = ["AccountQueues", "TurnJob"]
