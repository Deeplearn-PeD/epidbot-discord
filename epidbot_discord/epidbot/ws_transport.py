"""WebSocket chat transport: one short-lived connection per turn.

Why one connection per turn rather than one per account: EpidBot allows a
single in-flight turn per account (a new ``start`` cancels the previous one),
so a connection never needs to multiplex and nothing has to be kept alive
between questions.

Events are filtered here so the caller only sees what belongs to *this* turn:

* messages tagged with another ``session_id`` belong to another of the
  account's sessions (for example a browser tab) and are dropped;
* right after connecting, the server re-sends a still-pending question from an
  earlier connection, and superseding an older turn makes it emit that turn's
  ``turn_interrupted``/``cancelled``. Both arrive before the new turn has
  produced anything, so non-error events seen before the first sign of life
  from the new turn are dropped. A ``tool_start`` always precedes a question,
  so a genuine question is never lost this way.
"""

import asyncio
import contextlib
import logging
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import aiohttp
from yarl import URL

from .errors import (
    WS_CLOSE_FORBIDDEN,
    WS_CLOSE_UNAUTHORIZED,
    EpidBotError,
    EpidBotTimeoutError,
    EpidBotTransportError,
    error_from_ws_close,
)
from .transport import (
    MAX_CHAT_IMAGES,
    ChatTurn,
    TurnEvent,
    TurnRequest,
    build_answer_message,
)

logger = logging.getLogger(__name__)

#: The server emits a heartbeat at least every 15 s while a turn runs, so a
#: longer silence means the connection is dead.
DEFAULT_IDLE_TIMEOUT_S = 90.0

#: Event types proving the new turn is alive.
_TURN_ACTIVITY = frozenset(
    {
        "thinking",
        "chunk",
        "tool_start",
        "tool_complete",
        "tool_timeout",
        "todo_update",
        "complexity_assessment",
        "heartbeat",
        "tool_progress",
        "timeout_warning",
        "background_offer",
    }
)

#: End-of-turn events and questions that, seen before the new turn produced
#: anything, can only be leftovers of an older turn.
_PRE_TURN_NOISE = frozenset({"cancelled", "turn_interrupted", "clarification_request"})

_CLOSED_TYPES = frozenset(
    {aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING, aiohttp.WSMsgType.CLOSED}
)

#: Handshake HTTP statuses that mean what the post-handshake close codes mean.
_HANDSHAKE_CLOSE_CODES = {401: WS_CLOSE_UNAUTHORIZED, 403: WS_CLOSE_FORBIDDEN}


def _as_int(value: object) -> int | None:
    if value is None:
        return None
    try:
        return int(value)  # ty: ignore[invalid-argument-type]  # any JSON scalar
    except (TypeError, ValueError):
        return None


class StreamTurn(ChatTurn):
    """Live turn over one WebSocket. Created by :meth:`WebSocketTransport.turn`."""

    def __init__(
        self,
        ws: aiohttp.ClientWebSocketResponse,
        request: TurnRequest,
        *,
        idle_timeout_s: float,
    ) -> None:
        self._ws = ws
        self._request = request
        self._idle_timeout_s = idle_timeout_s
        self._queue: asyncio.Queue[TurnEvent | EpidBotError | None] = asyncio.Queue()
        self._reader: asyncio.Task[None] | None = None
        self._saw_turn = False
        self._received_any = False
        self._cancel_requested = False

    async def __aiter__(self) -> AsyncIterator[TurnEvent]:
        if self._reader is None:
            self._reader = asyncio.create_task(
                self._read(), name=f"epidbot-stream-{self._request.session_id}"
            )
        while True:
            item = await self._queue.get()
            if item is None:
                return
            if isinstance(item, EpidBotError):
                raise item
            yield item

    async def close(self) -> None:
        """Stop reading. Safe to call more than once."""
        reader, self._reader = self._reader, None
        if reader is None:
            return
        reader.cancel()
        try:
            await reader
        except asyncio.CancelledError:
            # Awaiting a cancelled task re-raises its CancelledError here;
            # only re-raise when *this* coroutine is the one being cancelled.
            if not reader.cancelled():
                raise
        except Exception:
            logger.exception("Unexpected error in the EpidBot stream reader")

    async def cancel(self) -> None:
        self._cancel_requested = True
        await self._send({"type": "cancel", "payload": {"session_id": self._request.session_id}})

    async def answer(
        self,
        batch_id: str | None,
        *,
        answers: list[dict[str, Any]] | None = None,
        text: str | None = None,
    ) -> None:
        await self._send(
            build_answer_message(self._request.session_id, batch_id, answers=answers, text=text)
        )

    async def _send(self, frame: dict[str, Any]) -> None:
        try:
            await self._ws.send_json(frame)
        except (aiohttp.ClientError, RuntimeError) as e:
            # ``e``'s text may carry the keyed stream URL; quote only its type.
            raise EpidBotTransportError(
                f"Could not send {frame.get('type')} to EpidBot ({type(e).__name__})"
            ) from e

    async def _read(self) -> None:
        try:
            await self._read_loop()
        except EpidBotError as e:
            await self._queue.put(e)
        except asyncio.CancelledError:
            raise
        except (aiohttp.ClientError, OSError, ValueError) as e:
            # As in _send: the exception's text may embed the keyed URL.
            await self._queue.put(EpidBotTransportError(f"Stream failed ({type(e).__name__})"))
        finally:
            await self._queue.put(None)

    async def _read_loop(self) -> None:
        while True:
            try:
                msg = await asyncio.wait_for(self._ws.receive(), timeout=self._idle_timeout_s)
            except TimeoutError:
                raise EpidBotTimeoutError(
                    f"No data from EpidBot for {self._idle_timeout_s:.0f} s"
                ) from None
            if msg.type is aiohttp.WSMsgType.TEXT:
                event = self._classify(msg.json())
                if event is not None:
                    await self._queue.put(event)
                    if event.terminal:
                        return
            elif msg.type is aiohttp.WSMsgType.ERROR:
                # ``msg.data`` is an exception whose text may embed the keyed URL.
                raise EpidBotTransportError(f"Stream failed ({type(msg.data).__name__})")
            elif msg.type in _CLOSED_TYPES:
                raise self._closed_error(msg)

    def _classify(self, raw: object) -> TurnEvent | None:
        if not isinstance(raw, dict) or not isinstance(raw.get("type"), str):
            return None
        data = raw.get("data")
        event = TurnEvent(
            type=raw["type"],
            data=data if isinstance(data, dict) else {},
            session_id=_as_int(raw.get("session_id")),
        )
        self._received_any = True
        if event.session_id is not None and event.session_id != self._request.session_id:
            return None
        if event.type == "error":
            return event
        if not self._saw_turn and not self._cancel_requested:
            if event.type in _PRE_TURN_NOISE:
                return None
            if event.type in _TURN_ACTIVITY:
                self._saw_turn = True
        return event

    def _closed_error(self, msg: aiohttp.WSMessage) -> EpidBotError:
        reason = msg.extra if isinstance(msg.extra, str) else None
        code = self._ws.close_code
        if not self._received_any:
            # Closed during the handshake: the server only does that to
            # refuse the key or the account (close codes 4001 / 4003).
            return error_from_ws_close(code, reason)
        return EpidBotTransportError(
            f"EpidBot closed the stream before the turn finished (code={code})"
        )


class WebSocketTransport:
    """Opens ``/api/v1/chat/stream`` for each turn, authenticated by API key."""

    def __init__(
        self,
        http: aiohttp.ClientSession,
        base_url: str,
        api_key: str,
        *,
        connect_timeout_s: float = 15.0,
        idle_timeout_s: float = DEFAULT_IDLE_TIMEOUT_S,
    ) -> None:
        base = URL(base_url.rstrip("/"))
        self._http = http
        self._stream_url = base.with_scheme("wss" if base.scheme == "https" else "ws")
        self._stream_url = self._stream_url / "api/v1/chat/stream"
        self._api_key = api_key
        self._connect_timeout_s = connect_timeout_s
        self._idle_timeout_s = idle_timeout_s

    def _handshake_headers(self) -> dict[str, str]:
        """Auth headers for the upgrade request, as defence in depth.

        Which credential the stream gate reads has varied across EpidBot
        deployments, so the key travels in the headers *and* in the query.
        A refusal still maps by HTTP status or close code.
        """
        return {
            "X-API-Key": self._api_key,
            "Authorization": f"Bearer {self._api_key}",
        }

    @asynccontextmanager
    async def turn(self, request: TurnRequest) -> AsyncGenerator[StreamTurn]:
        try:
            async with asyncio.timeout(self._connect_timeout_s):
                ws = await self._http.ws_connect(
                    self._stream_url.update_query(api_key=self._api_key),
                    headers=self._handshake_headers(),
                    timeout=aiohttp.ClientWSTimeout(ws_close=10.0),  # ty: ignore[unknown-argument]  # attrs
                    heartbeat=20.0,
                )
        except TimeoutError as e:
            raise EpidBotTimeoutError("Timed out connecting to the EpidBot stream") from e
        except aiohttp.WSServerHandshakeError as e:
            # A reverse proxy or EpidBot itself refuses the key or the account
            # here. aiohttp's text for this error carries the URL, which
            # embeds the API key: map the status, never stringify the error.
            close_code = _HANDSHAKE_CLOSE_CODES.get(e.status)
            if close_code is not None:
                raise error_from_ws_close(close_code, None) from e
            raise EpidBotTransportError(f"EpidBot refused the stream (HTTP {e.status})") from e
        except aiohttp.ClientError as e:
            raise EpidBotTransportError(
                f"Could not open the EpidBot stream ({type(e).__name__})"
            ) from e

        turn = StreamTurn(ws, request, idle_timeout_s=self._idle_timeout_s)
        try:
            try:
                await ws.send_json(self._start_frame(request))
            except BaseException:
                # ``start`` may have reached EpidBot all the same: withdraw the
                # turn instead of leaving it run for an account nobody is watching.
                with contextlib.suppress(Exception):
                    await turn.cancel()
                raise
            yield turn
        finally:
            await turn.close()
            await ws.close()

    @staticmethod
    def _start_frame(request: TurnRequest) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "message": request.message,
            "session_id": request.session_id,
            "locale": request.locale,
        }
        if request.images:
            payload["images"] = list(request.images[:MAX_CHAT_IMAGES])
        return {"type": "start", "payload": payload}


__all__ = ["DEFAULT_IDLE_TIMEOUT_S", "StreamTurn", "WebSocketTransport"]
