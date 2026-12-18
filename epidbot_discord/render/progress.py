"""What to show while a turn runs: the state, the status embed, throttled edits.

Discord limits how often a message may be edited, so updates are coalesced
by :class:`StatusPublisher` into at most one edit per interval.
"""

import asyncio
import logging
from dataclasses import dataclass, field
from time import monotonic
from typing import TYPE_CHECKING, Any, Self

import discord

from ..i18n import tr

if TYPE_CHECKING:
    from ..ui.poster import Poster, StatusRef

logger = logging.getLogger(__name__)

#: Characters of the answer-in-progress shown in the status embed.
PREVIEW_CHARS = 900
MAX_TODO_LINES = 8

QUEUED = "queued"
THINKING = "thinking"
WORKING = "working"
ANSWERING = "answering"
WAITING = "waiting"

_COLOR = discord.Colour.blurple()
_COLOR_WAITING = discord.Colour.gold()
_COLOR_QUEUED = discord.Colour.greyple()

_TODO_ICON = {"completed": "☑", "in_progress": "▶", "pending": "☐"}


@dataclass(slots=True)
class ProgressState:
    """Everything the status embed shows about a turn."""

    started_at: float = field(default_factory=monotonic)
    phase: str = THINKING
    tool: str | None = None
    tool_count: int = 0
    todos: list[dict[str, Any]] = field(default_factory=list)
    download: dict[str, Any] | None = None
    slow: bool = False
    preview: str = ""
    #: Queue position while waiting for an earlier turn of the same account.
    position: int = 0

    @classmethod
    def queued(cls, position: int) -> Self:
        return cls(phase=QUEUED, position=position)

    @property
    def elapsed(self) -> int:
        return int(monotonic() - self.started_at)

    def apply(self, event_type: str, data: dict[str, Any]) -> None:
        """Fold one stream event into the state."""
        if event_type == "thinking":
            self.phase = THINKING
            self.tool = None
        elif event_type == "tool_start":
            self.phase = WORKING
            self.tool = data.get("tool_display") or data.get("tool_name") or None
            self.tool_count += 1
            self.download = None
        elif event_type in ("tool_complete", "tool_timeout"):
            self.phase = THINKING
            self.tool = None
            self.download = None
        elif event_type == "tool_progress":
            progress = data.get("download_progress")
            self.download = progress if isinstance(progress, dict) else None
        elif event_type == "todo_update":
            self.todos = list(data.get("todos") or [])
        elif event_type == "timeout_warning":
            self.slow = True
        elif event_type == "chunk":
            self.phase = ANSWERING
            self.tool = None


def describe(state: ProgressState, locale: str | None) -> str:
    if state.phase == QUEUED:
        return tr(locale, "status.queued", position=state.position)
    if state.phase == WORKING:
        return tr(locale, "status.working", tool=state.tool or "…")
    if state.phase == ANSWERING:
        return tr(locale, "status.answering")
    if state.phase == WAITING:
        return tr(locale, "status.waiting")
    return tr(locale, "status.thinking")


def _download_line(download: dict[str, Any], locale: str | None) -> str:
    if download.get("message"):
        return str(download["message"])
    if download.get("bytes_total"):
        done = int(download.get("bytes_downloaded") or 0) / 1_000_000
        total = int(download["bytes_total"]) / 1_000_000
        return f"⬇️ {done:.1f} / {total:.1f} MB"
    return tr(
        locale,
        "status.download",
        done=int(download.get("files_completed") or 0),
        total=int(download.get("files_total") or 0),
        mb=f"{int(download.get('bytes_downloaded') or 0) / 1_000_000:.1f}",
    )


def build_status_embed(state: ProgressState, locale: str | None) -> discord.Embed:
    color = _COLOR
    if state.phase == WAITING:
        color = _COLOR_WAITING
    elif state.phase == QUEUED:
        color = _COLOR_QUEUED
    embed = discord.Embed(title=describe(state, locale), color=color)

    lines: list[str] = []
    if state.phase == WORKING and state.download:
        lines.append(_download_line(state.download, locale))
    if state.slow:
        lines.append(tr(locale, "status.slow"))
    if state.todos and state.phase != ANSWERING:
        for todo in state.todos[:MAX_TODO_LINES]:
            icon = _TODO_ICON.get(str(todo.get("status", "pending")), "☐")
            lines.append(f"{icon} {todo.get('content') or todo.get('active_form') or ''}".rstrip())
    if state.preview and state.phase == ANSWERING:
        lines.append("---")
        lines.append(state.preview[-PREVIEW_CHARS:])
    if lines:
        embed.description = "\n".join(lines)[:4096]
    embed.set_footer(text=tr(locale, "status.footer", elapsed=state.elapsed))
    return embed


class StatusPublisher:
    """Posts one status message per turn and edits it at most every interval."""

    def __init__(self, poster: "Poster", state: ProgressState, interval_s: float = 5.0) -> None:
        self._poster = poster
        self.state = state
        self._interval = max(1.0, interval_s)
        self._ref: StatusRef | None = None
        self._dirty = True
        self._last_edit = 0.0
        self._ticker: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()

    @property
    def active(self) -> bool:
        return self._ticker is not None and not self._ticker.done()

    @property
    def ref(self) -> "StatusRef | None":
        """Where the status is shown: ``None`` if it could not be posted."""
        return self._ref

    async def start(self, adopt: "StatusRef | None" = None) -> None:
        """Post the initial status (or take over an existing one) and keep it fresh."""
        if self.active:
            return
        if adopt is not None:
            self._ref = adopt
        else:
            try:
                self._ref = await self._poster.send_status(
                    build_status_embed(self.state, self._poster.locale)
                )
            except discord.HTTPException as e:
                logger.warning("Could not post the status message: %s", e)
                self._ref = None
        self._last_edit = monotonic()
        self._ticker = asyncio.create_task(self._run(), name="epidbot-status")

    async def _run(self) -> None:
        while True:
            await asyncio.sleep(self._interval)
            self._dirty = True
            await self.refresh()

    async def refresh(self, *, force: bool = False) -> None:
        """Edit the status message, unless the last edit was too recent."""
        if self._ref is None:
            return
        now = monotonic()
        if not force and now - self._last_edit < self._interval:
            self._dirty = True
            return
        async with self._lock:
            self._last_edit = monotonic()
            self._dirty = False
            try:
                await self._poster.edit_status(
                    self._ref, build_status_embed(self.state, self._poster.locale)
                )
            except discord.HTTPException as e:
                logger.debug("Could not update the status message: %s", e)

    async def stop(self) -> None:
        """Stop refreshing and remove the status message (best effort)."""
        ref = await self._halt()
        if ref is not None:
            try:
                await self._poster.clear_status(ref)
            except discord.HTTPException as e:
                logger.debug("Could not remove the status message: %s", e)

    async def finish(self, embed: discord.Embed) -> None:
        """Stop refreshing and turn the status message into its final form."""
        ref = await self._halt()
        if ref is None:
            await self._poster.send("", embed=embed)
            return
        try:
            await self._poster.edit_status(ref, embed)
        except discord.HTTPException as e:
            logger.debug("Could not finalize the status message: %s", e)

    async def _halt(self) -> "StatusRef | None":
        """Stop the refresher; returns the status reference to dispose of."""
        ticker, self._ticker = self._ticker, None
        if ticker is not None:
            ticker.cancel()
            try:
                await ticker
            except asyncio.CancelledError:
                # Awaiting a cancelled task re-raises its CancelledError here;
                # only propagate when *this* coroutine is the one cancelled.
                if not ticker.cancelled():
                    raise
            except Exception:
                logger.exception("Status refresher failed")
        ref, self._ref = self._ref, None
        return ref


__all__ = [
    "ANSWERING",
    "MAX_TODO_LINES",
    "PREVIEW_CHARS",
    "QUEUED",
    "THINKING",
    "WAITING",
    "WORKING",
    "ProgressState",
    "StatusPublisher",
    "build_status_embed",
    "describe",
]
