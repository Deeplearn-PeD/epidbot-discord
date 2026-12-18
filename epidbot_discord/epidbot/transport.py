"""Chat transport contract.

A *turn* is one user message processed by EpidBot. It is a stream of server
events (:class:`TurnEvent`) plus two controls that must work while the stream
is being consumed: cancelling the turn and answering a clarification question.

Two implementations exist: ``WebSocketTransport`` (default: streaming,
questions, cancel) and ``RestTransport`` (polling only).
"""

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from typing import Any, Protocol

#: ``start`` accepts at most this many attached image paths.
MAX_CHAT_IMAGES = 4

#: Server event types after which the turn is over and the stream ends.
TERMINAL_EVENTS = frozenset({"complete", "error", "cancelled", "turn_interrupted"})


class UnsupportedOperationError(Exception):
    """The configured transport does not support this control."""


@dataclass(slots=True, frozen=True)
class TurnRequest:
    """Everything a turn needs from the caller."""

    message: str
    session_id: int
    locale: str = "en"
    #: Server-side paths returned by ``POST /api/v1/chat/images``.
    images: tuple[str, ...] = ()


@dataclass(slots=True, frozen=True)
class TurnEvent:
    """One server message; ``type`` is the server's ``type`` string verbatim."""

    type: str
    data: dict[str, Any] = field(default_factory=dict)
    session_id: int | None = None

    @property
    def terminal(self) -> bool:
        return self.type in TERMINAL_EVENTS


def build_answer_message(
    session_id: int,
    batch_id: str | None,
    *,
    answers: list[dict[str, Any]] | None = None,
    text: str | None = None,
) -> dict[str, Any]:
    """Build a ``clarification_response`` frame.

    ``answers`` is the structured form for question batches
    (``[{"header": ..., "values": [...], "custom": ...}]``); ``text`` is the
    legacy single-string form. An empty string means "skip, use defaults".
    """
    if answers is not None:
        payload: dict[str, Any] = {"session_id": session_id, "answers": answers}
        if batch_id:
            payload["batch_id"] = batch_id
    else:
        payload = {"session_id": session_id, "response": text or ""}
    return {"type": "clarification_response", "payload": payload}


class ChatTurn(ABC):
    """A running turn: iterate over its events, call its controls meanwhile."""

    @abstractmethod
    def __aiter__(self) -> AsyncIterator[TurnEvent]: ...

    async def cancel(self) -> None:
        """Ask EpidBot to stop this turn."""
        raise UnsupportedOperationError("This transport cannot cancel a turn")

    async def answer(
        self,
        batch_id: str | None,
        *,
        answers: list[dict[str, Any]] | None = None,
        text: str | None = None,
    ) -> None:
        """Answer the pending clarification question of this turn."""
        raise UnsupportedOperationError("This transport cannot answer questions")


class ChatTransport(Protocol):
    """Factory of turns bound to one EpidBot account."""

    def turn(self, request: TurnRequest) -> AbstractAsyncContextManager[ChatTurn]: ...


__all__ = [
    "MAX_CHAT_IMAGES",
    "TERMINAL_EVENTS",
    "ChatTransport",
    "ChatTurn",
    "TurnEvent",
    "TurnRequest",
    "UnsupportedOperationError",
    "build_answer_message",
]
