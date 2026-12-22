"""An in-process stand-in for the parts of EpidBot the app talks to.

It mirrors the behaviours the client relies on: API-key auth, the
API-access and e-mail gates, session creation, plot serving, image upload,
the REST chat job, and the streaming WebSocket — including the chatter a real
server sends before a new turn has produced anything (a re-sent pending
question and the previous turn's ``turn_interrupted``).
"""

import asyncio
import contextlib
import json
import time
from collections.abc import Awaitable, Callable
from typing import Any

from aiohttp import web, web_ws
from aiohttp.typedefs import Handler

DEFAULT_KEY = "ek_test_key_1234567890abcdef"

#: A plain successful turn: thinking, one tool, a chunk, then the answer.
DEFAULT_COMPLETE = {"content": "Dengue cases are **rising**.", "images": [], "usage": None}


class TurnContext:
    """Handle a test script uses to drive one WebSocket turn."""

    def __init__(self, bot: "FakeEpidBot", ws: web_ws.WebSocketResponse, session_id: int) -> None:
        self.bot = bot
        self.session_id = session_id
        self.cancelled = asyncio.Event()
        self.payload: dict[str, Any] = {}
        self._ws = ws
        self._answer_event = asyncio.Event()
        self._answer: dict[str, Any] | None = None

    async def send(self, type: str, data: dict[str, Any] | None = None) -> None:
        await self._ws.send_json({"type": type, "data": data or {}, "session_id": self.session_id})

    async def send_raw(self, frame: dict[str, Any]) -> None:
        """Send an arbitrary frame (for events tagged with another session)."""
        await self._ws.send_json(frame)

    async def close(self, code: int = 1000) -> None:
        await self._ws.close(code=code)

    async def wait_for_answer(self, timeout: float = 5.0) -> dict[str, Any] | None:
        """Block until the client answers the pending question."""
        try:
            await asyncio.wait_for(self._answer_event.wait(), timeout)
        except TimeoutError:
            return None
        return self._answer

    def _on_frame(self, frame: dict[str, Any]) -> None:
        kind = frame.get("type")
        if kind == "cancel":
            self.cancelled.set()
        elif kind == "clarification_response":
            self._answer = frame.get("payload") or {}
            self._answer_event.set()


TurnScript = Callable[[TurnContext], Awaitable[None]]


def asking_script(seen: list) -> TurnScript:
    """A turn that asks one question and records the answer it received."""

    async def script(ctx: TurnContext) -> None:
        await ctx.send("tool_start", {"tool_name": "ask_user_question"})
        await ctx.send(
            "clarification_request",
            {
                "batch_id": "b1",
                "question": "Which state?",
                "questions": [
                    {
                        "header": "State",
                        "question": "Which state?",
                        "options": [{"label": "RJ"}, {"label": "SP"}],
                    }
                ],
            },
        )
        seen.append(await ctx.wait_for_answer())
        await ctx.send("complete", {"content": "done", "images": []})

    return script


async def default_script(ctx: TurnContext) -> None:
    await ctx.send("thinking", {"content": "Looking at the data"})
    await ctx.send("tool_start", {"tool_name": "download", "tool_display": "Download data"})
    await ctx.send("chunk", {"content": "Dengue cases are "})
    await ctx.send("complete", DEFAULT_COMPLETE)


class FakeEpidBot:
    def __init__(
        self,
        *,
        api_key: str = DEFAULT_KEY,
        api_enabled: bool = True,
        email_verified: bool = True,
    ) -> None:
        self.key = api_key
        self.api_enabled = api_enabled
        self.email_verified = email_verified
        self.base_url = ""
        #: (method, path, json body or None) of every REST request, in order.
        self.requests: list[tuple[str, str, Any]] = []
        #: Every frame received over the stream, across turns.
        self.ws_inbox: list[dict[str, Any]] = []
        #: Auth headers of each stream handshake, for asserting how we auth.
        self.ws_handshakes: list[dict[str, str]] = []
        self.sessions: dict[int, dict[str, Any]] = {}
        self.uploads: list[dict[str, Any]] = []
        #: Frames sent right after the stream handshake, before ``start``.
        self.stale_chatter: list[dict[str, Any]] = []
        #: Sent as ``turn_interrupted`` right after ``start`` when set.
        self.superseded_partial: str | None = None
        self.on_turn: TurnScript = default_script
        #: When set, every stream is refused with this WebSocket close code.
        self.ws_close_code: int | None = None
        #: When set, the stream endpoint answers with this HTTP status instead
        #: of upgrading (what a reverse proxy or EpidBot may do).
        self.ws_handshake_status: int | None = None
        #: The bot token Discord's stand-in accepts (see ``discord_identity``).
        self.discord_token = "discord-token"
        #: REST chat job: final state after ``rest_delay_s`` seconds.
        self.rest_delay_s = 0.0
        self.rest_result: dict[str, Any] | None = None
        #: ``(method, path)`` entries that answer 429 once, then behave normally.
        self.rate_limit_once: set[tuple[str, str]] = set()
        #: ``Retry-After`` header sent by those 429 responses.
        self.retry_after: str = "0.01"
        #: ``(method, path) -> status`` entries that fail once.
        self.fail_once: dict[tuple[str, str], int] = {}
        #: ``(method, path)`` entries: kill the client's connection instead of
        #: answering, once (what a stale keep-alive connection looks like).
        self.drop_once: set[tuple[str, str]] = set()
        #: Agent-generated files: id -> (data, filename, mime, signed token).
        self.files: dict[int, tuple[bytes, str, str, str]] = {}
        self._jobs: dict[str, dict[str, Any]] = {}
        self._plots: dict[str, tuple[bytes, str]] = {}
        self._plot_ids: dict[int, str] = {}
        self._next_id = 1
        self._runner: web.AppRunner | None = None
        self._tasks: set[asyncio.Task[None]] = set()

    # -- lifecycle ----------------------------------------------------------

    async def start(self) -> None:
        # aiohttp requires the (request, handler) signature to be registered
        # through ``web.middleware``; plain callables are treated as factories.
        async def inject(request: web.Request, handler: Handler) -> web.StreamResponse:
            return await self._inject(request, handler)

        app = web.Application(middlewares=[web.middleware(inject)])
        app.add_routes(
            [
                web.get("/api/v1/health", self._health),
                web.get("/api/v1/auth/me", self._me),
                web.get("/api/v1/usage", self._usage),
                web.post("/api/v1/sessions", self._create_session),
                web.get("/api/v1/sessions/{sid}/messages", self._messages),
                web.post("/api/v1/chat", self._chat_submit),
                web.get("/api/v1/chat/{job_id}", self._chat_poll),
                web.post("/api/v1/chat/images", self._chat_image),
                web.get("/api/v1/sessions/plots/{name}", self._plot_by_name),
                web.get("/api/v1/plots/{pid}/file", self._plot_by_id),
                web.get("/api/v1/files/{fid}/download", self._file_download),
                web.get("/api/v1/chat/stream", self._stream),
                # Not EpidBot: Discord's answer to "who am I", for `check`.
                web.get("/api/v10/users/@me", self._discord_me),
            ]
        )
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await site.start()
        host, port = self._runner.addresses[0]
        self.base_url = f"http://{host}:{port}"

    async def stop(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        if self._runner is not None:
            await self._runner.cleanup()

    # -- failure injection --------------------------------------------------

    async def _inject(self, request: web.Request, handler: Handler) -> web.StreamResponse:
        hit = (request.method, request.path)
        if hit in self.drop_once:
            self.drop_once.discard(hit)
            self.requests.append((request.method, request.path, None))
            request.transport.abort()
            return web.Response(status=599)  # never sent: the transport is gone
        if hit in self.rate_limit_once or hit in self.fail_once:
            # Short-circuited before the route handler can record it.
            self.requests.append((request.method, request.path, None))
        if hit in self.rate_limit_once:
            self.rate_limit_once.discard(hit)
            return web.json_response(
                {"detail": "Rate limit exceeded"},
                status=429,
                headers={"Retry-After": self.retry_after},
            )
        if hit in self.fail_once:
            return web.json_response({"detail": "boom"}, status=self.fail_once.pop(hit))
        return await handler(request)

    # -- helpers for tests --------------------------------------------------

    def add_plot(
        self, name: str, data: bytes = b"\x89PNG fake", content_type: str = "image/png"
    ) -> int:
        plot_id = self._next_id
        self._next_id += 1
        self._plots[name] = (data, content_type)
        self._plot_ids[plot_id] = name
        return plot_id

    def plot_ids(self) -> dict[int, str]:
        """Copy of the ``plot id -> name`` mapping used by ``/plots/{id}/file``."""
        return dict(self._plot_ids)

    # -- auth ---------------------------------------------------------------

    def _gate(
        self, request: web.Request, *, need_api_access: bool = True
    ) -> tuple[int, str] | None:
        if request.headers.get("X-API-Key") != self.key:
            return 401, "Invalid API key"
        if need_api_access and not self.api_enabled:
            return 403, "API access not enabled"
        return None

    @staticmethod
    def _refused(status: int, detail: str) -> web.Response:
        return web.json_response({"detail": detail}, status=status)

    @staticmethod
    async def _body(request: web.Request) -> Any:
        raw = await request.read()
        if not raw:
            return None
        try:
            return json.loads(raw)
        except ValueError:
            return raw.decode("utf-8", "replace")

    # -- REST routes --------------------------------------------------------

    async def _health(self, request: web.Request) -> web.Response:
        self.requests.append(("GET", request.path, None))
        return web.json_response({"status": "ok"})

    async def _me(self, request: web.Request) -> web.Response:
        self.requests.append(("GET", request.path, None))
        if request.headers.get("X-API-Key") != self.key:
            return self._refused(401, "Not authenticated")
        return web.json_response(
            {
                "id": 7,
                "username": "alice",
                "email": "alice@example.org",
                "email_verified": self.email_verified,
                "is_api_enabled": self.api_enabled,
                "role": "user",
                "plan": "pro",
            }
        )

    async def _usage(self, request: web.Request) -> web.Response:
        self.requests.append(("GET", request.path, None))
        refused = self._gate(request)
        if refused:
            return self._refused(*refused)
        return web.json_response(
            {
                "quota": {
                    "plan": "pro",
                    "tokens_limit": 1000,
                    "tokens_used": 250,
                    "tokens_remaining": 750,
                    "reset_date": "2026-12-19",
                },
                "recent_usage": [],
                "warnings": [],
            }
        )

    async def _create_session(self, request: web.Request) -> web.Response:
        body = await self._body(request)
        self.requests.append(("POST", request.path, body))
        refused = self._gate(request)
        if refused:
            return self._refused(*refused)
        session_id = self._next_id
        self._next_id += 1
        self.sessions[session_id] = {
            "id": session_id,
            "name": (body or {}).get("name") or "Session",
            "message_count": 0,
        }
        return web.json_response(self.sessions[session_id])

    async def _messages(self, request: web.Request) -> web.Response:
        self.requests.append(("GET", request.path, None))
        refused = self._gate(request)
        if refused:
            return self._refused(*refused)
        session_id = int(request.match_info["sid"])
        if session_id not in self.sessions:
            return self._refused(404, "Session not found")
        return web.json_response(
            {
                "session_id": session_id,
                "is_streaming": False,
                "messages": self.sessions[session_id].setdefault("messages", []),
            }
        )

    async def _chat_submit(self, request: web.Request) -> web.Response:
        body = await self._body(request)
        self.requests.append(("POST", request.path, body))
        refused = self._gate(request)
        if refused:
            return self._refused(*refused)
        if not self.email_verified:
            return self._refused(
                403,
                "Email verification required. Please verify your email address before using chat.",
            )
        job_id = f"job_{self._next_id}"
        self._next_id += 1
        session_id = (body or {}).get("session_id")
        self._jobs[job_id] = {
            "job_id": job_id,
            "status": "processing",
            "session_id": session_id,
            "_done_at": time.monotonic() + self.rest_delay_s,
        }
        return web.json_response(
            {"job_id": job_id, "session_id": session_id, "status": "processing"}
        )

    async def _chat_poll(self, request: web.Request) -> web.Response:
        self.requests.append(("GET", request.path, None))
        refused = self._gate(request)
        if refused:
            return self._refused(*refused)
        job = self._jobs[request.match_info["job_id"]]
        if job["status"] == "processing" and time.monotonic() >= job["_done_at"]:
            job.update(
                self.rest_result or {"status": "completed", "content": "Done.", "images": []}
            )
        public = {k: v for k, v in job.items() if not k.startswith("_")}
        return web.json_response(public)

    async def _chat_image(self, request: web.Request) -> web.Response:
        refused = self._gate(request)
        if refused:
            return self._refused(*refused)
        form = await request.post()
        field = form.get("file")
        data = field.file.read() if field is not None and field.file is not None else b""
        name = f"att_{len(self.uploads) + 1}.png"
        self.uploads.append({"filename": field.filename if field else None, "size": len(data)})
        self.requests.append(
            ("POST", request.path, {"filename": field.filename if field else None})
        )
        plot_id = self.add_plot(name, data)
        return web.json_response(
            {
                "plot_id": plot_id,
                "url": f"/api/v1/plots/{plot_id}/file",
                "path": f"/plots/attachments/{name}",
            }
        )

    async def _serve_plot(self, request: web.Request, name: str) -> web.Response:
        self.requests.append(("GET", request.path, None))
        refused = self._gate(request)
        if refused:
            return self._refused(*refused)
        entry = self._plots.get(name)
        if entry is None:
            return self._refused(404, "Plot not found")
        data, content_type = entry
        return web.Response(body=data, content_type=content_type)

    async def _file_download(self, request: web.Request) -> web.Response:
        fid = int(request.match_info["fid"])
        entry = self.files.get(fid)
        if entry is None:
            return web.json_response({"detail": "Download link not found"}, status=404)
        data, filename, mime_type, token = entry
        if request.query.get("token") != token:
            return web.json_response(
                {"detail": "A valid download token or owner authentication is required"},
                status=401,
            )
        return web.Response(
            body=data,
            content_type=mime_type,
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    async def _plot_by_name(self, request: web.Request) -> web.Response:
        return await self._serve_plot(request, request.match_info["name"])

    async def _plot_by_id(self, request: web.Request) -> web.Response:
        pid = int(request.match_info["pid"])
        name = self._plot_ids.get(pid)
        if name is None:
            return self._refused(404, "Plot not found")
        return await self._serve_plot(request, name)

    # -- WebSocket ----------------------------------------------------------

    async def _stream(self, request: web.Request) -> web.StreamResponse:
        self.ws_handshakes.append(
            {
                name: value
                for name, value in request.headers.items()
                if name.lower() in ("x-api-key", "authorization")
            }
        )
        if self.ws_handshake_status is not None:
            return web.json_response(
                {"detail": "Invalid or expired authentication"}, status=self.ws_handshake_status
            )
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        if self.ws_close_code is not None:
            await ws.close(code=self.ws_close_code, message=b"Refused by the test")
            return ws
        # The client sends the key as headers and as a query parameter;
        # EpidBot deployments differ in which one they read. Accept either.
        key = (
            request.headers.get("X-API-Key")
            or request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
            or request.query.get("api_key")
        )
        if key != self.key:
            await ws.close(code=4001, message=b"Authentication required")
            return ws
        if not self.api_enabled:
            await ws.close(code=4003, message=b"API access not enabled")
            return ws
        if not self.email_verified:
            await ws.close(code=4003, message=b"Email verification required")
            return ws
        for frame in self.stale_chatter:
            await ws.send_json(frame)
        contexts: dict[int, TurnContext] = {}
        async for msg in ws:
            if msg.type is not web_ws.WSMsgType.TEXT:
                continue
            frame = msg.json()
            self.ws_inbox.append(frame)
            kind = frame.get("type")
            if kind == "start":
                payload = frame.get("payload") or {}
                ctx = TurnContext(self, ws, int(payload.get("session_id") or 0))
                contexts[ctx.session_id] = ctx
                ctx.payload = payload
                if self.superseded_partial is not None:
                    await ws.send_json(
                        {
                            "type": "turn_interrupted",
                            "data": {"partial_content": self.superseded_partial},
                            "session_id": ctx.session_id,
                        }
                    )
                task = asyncio.create_task(self._run_script(ctx))
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)
            elif kind == "ping":
                await ws.send_json({"type": "pong"})
            else:
                sid = int((frame.get("payload") or {}).get("session_id") or 0)
                if sid in contexts:
                    contexts[sid]._on_frame(frame)
        return ws

    # -- Discord stand-in -----------------------------------------------------

    async def _discord_me(self, request: web.Request) -> web.Response:
        """``GET /users/@me`` as Discord serves it to a bot token."""
        if request.headers.get("Authorization") != f"Bot {self.discord_token}":
            return web.json_response({"message": "401: Unauthorized"}, status=401)
        return web.json_response({"id": 42, "username": "EpidBotTestBot", "discriminator": "0"})

    async def _run_script(self, ctx: TurnContext) -> None:
        with contextlib.suppress(ConnectionError, RuntimeError, asyncio.CancelledError):
            await self.on_turn(ctx)
