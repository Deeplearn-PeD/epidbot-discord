"""Async client for the EpidBot API, bound to one API key.

Only the endpoints the Discord app needs are wrapped. Every failure surfaces
as a typed error from :mod:`~epidbot_discord.epidbot.errors`, and the API key
never appears in exception messages or logs.
"""

import asyncio
import json
import logging
import re
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from time import monotonic
from typing import Any, Literal
from urllib.parse import quote

import aiohttp
from yarl import URL

from .errors import (
    EpidBotError,
    EpidBotRateLimitError,
    EpidBotTimeoutError,
    EpidBotTransportError,
    error_from_http,
)
from .rest_transport import RestTransport
from .transport import ChatTransport, ChatTurn, TurnRequest
from .ws_transport import DEFAULT_IDLE_TIMEOUT_S, WebSocketTransport

logger = logging.getLogger(__name__)

API_PREFIX = "/api/v1"

#: Prefix of the EpidBot sessions this app creates, so they are recognisable
#: in the web UI and can be bulk-deleted with ``DELETE /sessions/prefix/…``.
SESSION_PREFIX = "[Discord]"

TransportKind = Literal["ws", "rest"]

#: Image types ``POST /chat/images`` accepts (server-sniffed after upload).
IMAGE_EXTENSIONS = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
}
MAX_IMAGE_BYTES = 10 * 1024 * 1024

#: GETs hitting a 429 are retried once if the server asks to wait at most this long.
MAX_RETRY_AFTER_S = 10.0
#: Pause before re-sending a request that died on the way (a stale keep-alive
#: connection after the machine slept, or a brief network blip).
RETRY_BACKOFF_S = 0.5

_PLOT_BY_NAME = re.compile(r"^/api/v1/sessions/plots/([^/?#]+)$")
_PLOT_BY_ID = re.compile(r"^/api/v1/plots/(\d+)/file$")
_FILE_DOWNLOAD = re.compile(r"^/api/v1/files/(\d+)/download$")
_BARE_FILENAME = re.compile(r"^[\w.-]+\.(png|jpe?g|webp|gif)$", re.IGNORECASE)
_CONTENT_DISPOSITION = re.compile(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)"?', re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class DownloadedFile:
    """A plot fetched with the account's credentials."""

    data: bytes
    filename: str
    content_type: str


def plot_path(ref: str) -> str | None:
    """Normalize an image reference found in an answer to an API path.

    Answers reference plots as ``/api/v1/sessions/plots/<file>``,
    ``/api/v1/plots/<id>/file``, ``/api/v1/files/<id>/download`` (an
    agent-generated file) or, on the REST route, ``plots/<file>``. Query
    strings — download tokens — are dropped: the normalized value is safe
    to log. Anything else (typically an external URL) yields ``None``.
    """
    text = ref.strip().strip("<>")
    try:
        url = URL(text)
    except ValueError:
        return None
    path = url.path
    if _PLOT_BY_NAME.match(path) or _PLOT_BY_ID.match(path) or _FILE_DOWNLOAD.match(path):
        return path
    if not url.is_absolute() and (path.startswith("plots/") or _BARE_FILENAME.match(path)):
        name = path.rsplit("/", 1)[-1]
        return f"{API_PREFIX}/sessions/plots/{name}"
    return None


class EpidBotClient:
    """One API key's view of EpidBot: REST calls plus a chat transport."""

    def __init__(
        self,
        http: aiohttp.ClientSession,
        api_url: str,
        api_key: str,
        *,
        request_timeout_s: float = 30.0,
        transport: TransportKind = "ws",
        poll_interval_s: float = 2.5,
        idle_timeout_s: float = DEFAULT_IDLE_TIMEOUT_S,
    ) -> None:
        self._http = http
        self._base = URL(api_url.rstrip("/")) / API_PREFIX.lstrip("/")
        self._api_key = api_key
        self._request_timeout_s = request_timeout_s
        self.poll_interval_s = poll_interval_s
        self._transport: ChatTransport = (
            WebSocketTransport(http, api_url, api_key, idle_timeout_s=idle_timeout_s)
            if transport == "ws"
            else RestTransport(self)
        )

    @property
    def key_hint(self) -> str:
        """Masked key (``ek_…wxyz``), safe to show and log."""
        key = self._api_key
        return f"{key[:3]}…{key[-4:]}" if len(key) >= 8 else "…"

    @property
    def transport(self) -> ChatTransport:
        return self._transport

    def turn(self, request: TurnRequest) -> AbstractAsyncContextManager[ChatTurn]:
        """Open a chat turn; use as an async context manager."""
        return self._transport.turn(request)

    # -- account ------------------------------------------------------------

    async def health(self) -> dict[str, Any]:
        """Liveness of the EpidBot API (``GET /health``)."""
        return await self._request("GET", "/health")

    async def me(self) -> dict[str, Any]:
        """Profile of the key's owner (``GET /auth/me``)."""
        return await self._request("GET", "/auth/me")

    async def usage(self, limit: int = 5) -> dict[str, Any]:
        """Quota and recent usage (``GET /usage``). Requires API access."""
        return await self._request("GET", "/usage", params={"limit": limit})

    # -- sessions -----------------------------------------------------------

    async def create_session(self, name: str) -> int:
        payload = await self._request("POST", "/sessions", json={"name": name})
        return int(payload["id"])

    async def session_messages(self, session_id: int) -> list[dict[str, Any]]:
        payload = await self._request("GET", f"/sessions/{int(session_id)}/messages")
        return list(payload.get("messages") or [])

    # -- chat (REST route; used by the polling transport) --------------------

    async def submit_chat(
        self, message: str, *, session_id: int, locale: str = "en"
    ) -> dict[str, Any]:
        payload = await self._request(
            "POST",
            "/chat",
            json={"message": message, "session_id": int(session_id), "locale": locale},
        )
        return payload

    async def chat_job(self, job_id: str) -> dict[str, Any]:
        return await self._request("GET", f"/chat/{quote(job_id, safe='')}")

    # -- files --------------------------------------------------------------

    async def upload_image(self, data: bytes, filename: str, content_type: str) -> dict[str, Any]:
        """Attach an image to the next turn (``POST /chat/images``).

        Returns the server record; its ``path`` goes into ``TurnRequest.images``.
        """
        if content_type not in IMAGE_EXTENSIONS:
            raise ValueError(f"Unsupported image type: {content_type}")
        if not data:
            raise ValueError("Empty image")
        if len(data) > MAX_IMAGE_BYTES:
            raise ValueError("Image larger than 10 MB")
        form = aiohttp.FormData()
        form.add_field("file", data, filename=filename, content_type=content_type)
        return await self._request("POST", "/chat/images", data=form)

    async def fetch_plot(self, ref: str) -> DownloadedFile | None:
        """Download a plot or agent file referenced by an answer.

        ``None`` for references this client does not recognise or that no
        longer exist. File links authenticate with the signed token from the
        link itself — an API key is not accepted on that endpoint — so the
        token rides on the request and never on a log line.
        """
        path = plot_path(ref)
        if path is None:
            return None
        status, body, headers = await self._exchange("GET", path, params=_download_token(ref, path))
        if status == 404:
            return None
        if status >= 400:
            raise error_from_http(status, _detail_of(body))
        content_type = headers.get("Content-Type", "application/octet-stream").split(";")[0]
        filename = _filename_from(headers, path)
        file_id = _FILE_DOWNLOAD.match(path)
        if file_id is not None and "." not in filename:
            filename = f"epidbot-file-{file_id.group(1)}{_EXTENSIONS.get(content_type, '')}"
        return DownloadedFile(
            data=body,
            filename=filename,
            content_type=content_type,
        )

    # -- HTTP plumbing ------------------------------------------------------

    def _url(self, path: str) -> URL:
        """Join a path that may or may not already include the API prefix."""
        if path.startswith(API_PREFIX):
            path = path[len(API_PREFIX) :]
        return self._base / path.lstrip("/")

    def _headers(self) -> dict[str, str]:
        return {"X-API-Key": self._api_key}

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        data: aiohttp.FormData | None = None,
    ) -> Any:
        status, body, _ = await self._exchange(method, path, json=json, params=params, data=data)
        if status == 204:
            return None
        if status >= 400:
            raise error_from_http(status, _detail_of(body))
        return _decode_json(body)

    async def _exchange(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        data: aiohttp.FormData | None = None,
    ) -> tuple[int, bytes, dict[str, str]]:
        """One logical HTTP call; returns ``(status, body, headers)``.

        A request that died on the way (DNS, refused, dropped keep-alive
        connection) is re-sent once: GETs on any transport error — they are
        all reads — other methods only when the request provably never left
        (a connect error). Timeouts are never retried: EpidBot may already
        be working on the request, and re-sending could double a chat job.
        """
        url = self._url(path)
        attempts = 2
        for attempt in range(attempts):
            try:
                status, body, headers = await self._send(
                    method, url, json=json, params=params, data=data
                )
            except EpidBotTransportError as error:
                if attempt == attempts - 1 or not _may_retry(method, error):
                    raise
                cause = type(error.__cause__).__name__ if error.__cause__ else "?"
                logger.info("EpidBot request %s %s failed (%s); retrying once", method, path, cause)
                await asyncio.sleep(RETRY_BACKOFF_S)
                continue
            retry_after = _retry_after(headers) if status == 429 else None
            if attempt == attempts - 1 or retry_after is None or retry_after > MAX_RETRY_AFTER_S:
                break
            logger.info("EpidBot rate-limited %s %s; retrying in %.1f s", method, path, retry_after)
            await asyncio.sleep(retry_after)
        if status == 429:
            raise EpidBotRateLimitError(
                "EpidBot rate limit reached", retry_after=_retry_after(headers)
            )
        return status, body, headers

    async def _send(
        self,
        method: str,
        url: URL,
        *,
        json: dict[str, Any] | None,
        params: dict[str, Any] | None,
        data: aiohttp.FormData | None,
    ) -> tuple[int, bytes, dict[str, str]]:
        started = monotonic()
        try:
            async with self._http.request(
                method,
                url,
                params=params,
                json=json,
                data=data,
                headers=self._headers(),
                timeout=aiohttp.ClientTimeout(total=self._request_timeout_s),
            ) as resp:
                body = await resp.read()
                logger.debug(
                    "EpidBot %s %s -> %s (%.0f ms)",
                    method,
                    url.path,
                    resp.status,
                    (monotonic() - started) * 1000,
                )
                return resp.status, body, dict(resp.headers)
        except TimeoutError as e:
            raise EpidBotTimeoutError(f"EpidBot did not answer {method} {url.path} in time") from e
        except aiohttp.ClientError as e:
            raise EpidBotTransportError(
                f"Could not reach EpidBot ({method} {url.path}): {e}"
            ) from e


def _decode_json(body: bytes) -> Any:
    if not body:
        return None
    try:
        return json.loads(body)
    except ValueError as e:
        raise EpidBotTransportError("EpidBot returned a non-JSON response") from e


def _detail_of(body: bytes) -> str:
    """Extract FastAPI's ``detail`` when the body is JSON, else the raw text."""
    try:
        payload = _decode_json(body)
    except EpidBotError:
        payload = None
    detail = payload.get("detail") if isinstance(payload, dict) else None
    if isinstance(detail, list):
        return "; ".join(
            str(item.get("msg", item)) if isinstance(item, dict) else str(item) for item in detail
        )
    if detail is not None:
        return str(detail)
    return body.decode("utf-8", errors="replace")[:500]


def _may_retry(method: str, error: EpidBotError) -> bool:
    """Whether a failed request is safe to send again.

    GETs are reads — always safe. Everything else only on a connect error,
    which proves the request never reached EpidBot.
    """
    if isinstance(error, EpidBotTimeoutError):
        return False
    if method == "GET":
        return True
    return isinstance(error.__cause__, aiohttp.ClientConnectorError)


def _retry_after(headers: dict[str, str]) -> float | None:
    value = headers.get("Retry-After")
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        return None


#: Content types to filename extensions for files that serve without a name.
_EXTENSIONS = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "text/csv": ".csv",
    "application/pdf": ".pdf",
    "application/json": ".json",
    "text/plain": ".txt",
}


def _download_token(ref: str, path: str) -> dict[str, str]:
    """The signed token of a file-download link, for the request query."""
    if not _FILE_DOWNLOAD.match(path):
        return {}
    try:
        token = dict(URL(ref.strip().strip("<>")).query).get("token")
    except ValueError:
        return {}
    return {"token": token} if token else {}


def _filename_from(headers: dict[str, str], path: str) -> str:
    match = _CONTENT_DISPOSITION.search(headers.get("Content-Disposition", ""))
    if match:
        return match.group(1).strip()
    return path.rsplit("/", 1)[-1]


__all__ = [
    "API_PREFIX",
    "DownloadedFile",
    "EpidBotClient",
    "IMAGE_EXTENSIONS",
    "MAX_IMAGE_BYTES",
    "SESSION_PREFIX",
    "TransportKind",
    "plot_path",
]
