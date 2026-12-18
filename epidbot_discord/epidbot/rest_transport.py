"""Polling chat transport over the REST API (``POST /chat`` + ``GET /chat/{id}``).

A fallback for networks where the stream cannot be used. It cannot stream
progress, cancel, or carry clarification questions — the agent proceeds with
defaults when it would have asked one — so it is never selected automatically:
a turn that may have started is not retried on another transport.
"""

import asyncio
import logging
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

from .transport import ChatTurn, TurnEvent, TurnRequest

if TYPE_CHECKING:
    from .client import EpidBotClient

logger = logging.getLogger(__name__)


class RestTurn(ChatTurn):
    """Turn that polls a REST chat job. Created by :meth:`RestTransport.turn`."""

    def __init__(self, client: "EpidBotClient", request: TurnRequest) -> None:
        self._client = client
        self._request = request

    async def __aiter__(self) -> AsyncIterator[TurnEvent]:
        if self._request.images:
            raise ValueError("The REST transport does not support attached images")
        submitted = await self._client.submit_chat(
            self._request.message,
            session_id=self._request.session_id,
            locale=self._request.locale,
        )
        job_id = submitted["job_id"]
        session_id = submitted.get("session_id", self._request.session_id)
        while True:
            await asyncio.sleep(self._client.poll_interval_s)
            job = await self._client.chat_job(job_id)
            status = job.get("status")
            if status == "completed":
                if job.get("error"):
                    yield TurnEvent("error", {"error": job["error"]}, session_id)
                else:
                    yield TurnEvent(
                        "complete",
                        {
                            "content": job.get("content") or "",
                            "images": job.get("images") or [],
                            "usage": None,
                        },
                        session_id,
                    )
                return
            if status == "failed":
                yield TurnEvent("error", {"error": job.get("error") or "Unknown error"}, session_id)
                return
            if status == "cancelled":
                yield TurnEvent("cancelled", {}, session_id)
                return
            logger.debug("Chat job %s is %s", job_id, status)


class RestTransport:
    """Submits each turn as a background job and polls for its result."""

    def __init__(self, client: "EpidBotClient") -> None:
        self._client = client

    @asynccontextmanager
    async def turn(self, request: TurnRequest) -> AsyncGenerator[RestTurn]:
        yield RestTurn(self._client, request)


__all__ = ["RestTransport", "RestTurn"]
