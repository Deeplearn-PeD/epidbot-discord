"""The turn state machine: stream events in, sink calls out.

This is the heart of the app and knows nothing about Discord. It consumes
one chat turn through a transport and reports to a :class:`TurnSink`:

* ``progress`` as the turn advances (tool running, todos, answer preview),
* ``ask`` when EpidBot raises a clarifying question — awaiting the user's
  answer for at most the clarification timeout,
* then exactly one of ``completed``, ``stopped`` or ``failed``.

Cancelling is cooperative: :meth:`TurnRunner.cancel` flags the turn, tells
EpidBot and unblocks a pending question; the stream's own ``cancelled``
event then ends the turn. Cancelling the task that runs the turn (the bot
shutting down) also tells EpidBot, and then just stops.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, Self

from ..epidbot import (
    ChatTurn,
    EpidBotClient,
    TurnEvent,
    TurnRequest,
    UnsupportedOperationError,
)
from ..epidbot.errors import EpidBotError, EpidBotTransportError, error_from_event
from ..render.progress import PREVIEW_CHARS, THINKING, WAITING, ProgressState

logger = logging.getLogger(__name__)

StopReason = Literal["cancelled", "interrupted", "timeout", "shutdown"]


@dataclass(frozen=True, slots=True)
class ClarificationQuestion:
    """A question batch raised mid-turn by the agent."""

    batch_id: str | None
    question: str
    context: str | None
    allow_free_text: bool
    #: ``[{"header", "question", "options": [{"label", "description"}], "multiple"}]``
    questions: list[dict[str, Any]]

    @classmethod
    def from_event(cls, data: dict[str, Any]) -> Self:
        questions = data.get("questions")
        if not isinstance(questions, list):
            questions = []
        return cls(
            batch_id=data.get("batch_id"),
            question=str(data.get("question") or ""),
            context=data.get("context"),
            allow_free_text=bool(data.get("allow_free_text", True)),
            questions=[q for q in questions if isinstance(q, dict)],
        )

    @property
    def typed_ok(self) -> bool:
        """A typed answer is unambiguous only for a single question."""
        return len(self.questions) == 1 and self.allow_free_text


@dataclass(frozen=True, slots=True)
class ClarificationReply:
    """The user's answer; ``text=""`` means "skip, use defaults"."""

    answers: list[dict[str, Any]] | None = None
    text: str | None = None

    @classmethod
    def skip(cls) -> ClarificationReply:
        return cls(text="")

    @property
    def skipped(self) -> bool:
        return self.answers is None and not self.text


@dataclass(slots=True)
class TurnResult:
    content: str
    images: list[str] = field(default_factory=list)
    usage: dict[str, Any] | None = None
    session_id: int | None = None


class TurnSink(Protocol):
    async def progress(self, state: ProgressState) -> None: ...

    async def ask(self, question: ClarificationQuestion) -> ClarificationReply: ...

    async def completed(self, result: TurnResult) -> None: ...

    async def stopped(self, reason: StopReason, partial: str) -> None: ...

    async def failed(self, error: Exception) -> None: ...


class TurnRunner:
    def __init__(
        self,
        client: EpidBotClient,
        request: TurnRequest,
        sink: TurnSink,
        *,
        timeout_s: float = 900.0,
        clarification_timeout_s: float = 280.0,
        live_preview: bool = True,
    ) -> None:
        self._client = client
        self._request = request
        self._sink = sink
        self._timeout_s = timeout_s
        self._clarification_timeout_s = clarification_timeout_s
        self._live_preview = live_preview
        self._turn: ChatTurn | None = None
        self.cancelled = asyncio.Event()

    async def run(self) -> None:
        """Drive the turn to completion; never raises for expected failures.

        Opening the stream counts too: a refused key or an unreachable server
        must reach the user just like a failure mid-turn.
        """
        state = ProgressState()
        partial: list[str] = []
        try:
            # Shown at once: EpidBot can be silent for a while before its first event.
            await self._sink.progress(state)
            async with self._client.turn(self._request) as turn:
                self._turn = turn
                try:
                    if self.cancelled.is_set():
                        await turn.cancel()
                    async with asyncio.timeout(self._timeout_s):
                        async for event in turn:
                            if await self._handle(turn, state, partial, event):
                                return
                    raise EpidBotTransportError("The stream ended before the turn finished")
                except asyncio.CancelledError:
                    # Stopped from outside (the bot is shutting down): the last
                    # moment to tell EpidBot, as the stream closes right after.
                    await self._quiet_cancel()
                    await self._sink.stopped("shutdown", "".join(partial))
                    raise
        except TimeoutError:
            logger.info(
                "Turn for session %s timed out after %.0fs",
                self._request.session_id,
                self._timeout_s,
            )
            await self._quiet_cancel()
            await self._sink.stopped("timeout", "".join(partial))
        except (EpidBotError, UnsupportedOperationError, OSError) as error:
            await self._sink.failed(error)
        except Exception as error:
            logger.exception("Turn for session %s failed unexpectedly", self._request.session_id)
            await self._sink.failed(error)
        finally:
            self._turn = None

    async def _handle(
        self, turn: ChatTurn, state: ProgressState, partial: list[str], event: TurnEvent
    ) -> bool:
        """Apply one stream event; True once the turn has ended."""
        kind = event.type
        if kind == "chunk":
            partial.append(str(event.data.get("content") or ""))
            if self._live_preview:
                state.preview = "".join(partial)[-PREVIEW_CHARS:]
            state.apply(kind, event.data)
            await self._sink.progress(state)
        elif kind == "clarification_request":
            await self._handle_question(turn, state, event.data)
        elif kind == "complete":
            await self._sink.completed(
                TurnResult(
                    content=str(event.data.get("content") or ""),
                    images=list(event.data.get("images") or []),
                    usage=event.data.get("usage"),
                    session_id=event.session_id,
                )
            )
            return True
        elif kind == "error":
            raise error_from_event(event.data)
        elif kind == "cancelled":
            await self._sink.stopped("cancelled", "".join(partial))
            return True
        elif kind == "turn_interrupted":
            partial_text = str(event.data.get("partial_content") or "")
            await self._sink.stopped("interrupted", partial_text or "".join(partial))
            return True
        elif kind not in _IGNORED:
            state.apply(kind, event.data)
            await self._sink.progress(state)
        return False

    async def cancel(self) -> None:
        """Ask EpidBot to stop the turn and unblock any pending question."""
        self.cancelled.set()
        await self._quiet_cancel()

    async def _quiet_cancel(self) -> None:
        turn = self._turn
        if turn is None:
            return
        with contextlib.suppress(EpidBotError, UnsupportedOperationError):
            await turn.cancel()

    async def _handle_question(
        self, turn: ChatTurn, state: ProgressState, data: dict[str, Any]
    ) -> None:
        question = ClarificationQuestion.from_event(data)
        state.phase = WAITING
        await self._sink.progress(state)
        reply = await self._ask(question)
        await turn.answer(question.batch_id, answers=reply.answers, text=reply.text)
        state.phase = THINKING
        await self._sink.progress(state)
        if self.cancelled.is_set():
            await self._quiet_cancel()

    async def _ask(self, question: ClarificationQuestion) -> ClarificationReply:
        """Wait for the user's answer, the turn's cancellation, or the timeout."""
        asking = asyncio.create_task(self._sink.ask(question))
        watching = asyncio.create_task(self.cancelled.wait())
        try:
            done, _ = await asyncio.wait(
                {asking, watching},
                timeout=self._clarification_timeout_s,
                return_when=asyncio.FIRST_COMPLETED,
            )
        except asyncio.CancelledError:
            _discard(asking, watching)
            raise
        if asking in done and not asking.cancelled():
            reply = asking.result()  # sink errors propagate
            return reply if reply is not None else ClarificationReply.skip()
        # Timed out or cancelled: tell EpidBot to move on with defaults.
        _discard(asking, watching)
        logger.info(
            "Clarification for session %s skipped (%s)",
            self._request.session_id,
            "cancelled" if self.cancelled.is_set() else "no answer",
        )
        return ClarificationReply.skip()


def _discard(*tasks: asyncio.Task[object]) -> None:
    """Cancel tasks we no longer need, swallowing whatever they end with."""
    for task in tasks:
        task.add_done_callback(_swallow)
        if not task.done():
            task.cancel()


def _swallow(task: asyncio.Task[object]) -> None:
    """Mark a finished task's exception as handled (no "never retrieved" logs)."""
    if not task.cancelled():
        task.exception()


#: Events that carry nothing for the status message.
_IGNORED = frozenset(
    {
        "complexity_assessment",
        "background_offer",
        "background_ack",
        "clarification_ack",
        "job_started",
        "job_result",
        "pong",
        "typing_indicator",
        "presence_update",
        "notification",
        "activity",
    }
)


__all__ = [
    "ClarificationQuestion",
    "ClarificationReply",
    "StopReason",
    "TurnResult",
    "TurnRunner",
    "TurnSink",
]
