"""Where a turn's messages go.

A :class:`Poster` hides the difference between a normal channel, thread or
DM (messages anyone there can see) and an ephemeral slash-command response
(only the invoking user sees it). The rest of the UI code is written against
this one interface.
"""

import contextlib
import io
import logging
from collections.abc import Awaitable
from datetime import timedelta
from typing import Any, Protocol

import discord

from ..i18n import tr
from ..render.answer import FilePayload

logger = logging.getLogger(__name__)

#: Identifies the status message of a turn: a ``Message`` for channels, the
#: original response of an ``Interaction`` for ephemeral replies.
StatusRef = Any


class Poster(Protocol):
    @property
    def locale(self) -> str | None: ...

    async def send_status(self, embed: discord.Embed) -> StatusRef: ...

    async def edit_status(self, ref: StatusRef, embed: discord.Embed) -> None: ...

    async def clear_status(self, ref: StatusRef) -> None: ...

    async def send(
        self,
        content: str = "",
        *,
        embed: discord.Embed | None = None,
        files: list[FilePayload] | None = None,
        view: discord.ui.View | None = None,
    ) -> StatusRef: ...

    async def edit_message(
        self,
        ref: StatusRef,
        *,
        embed: discord.Embed,
        view: discord.ui.View | None = None,
    ) -> None: ...


def status_message_id(ref: StatusRef) -> int | None:
    """The id of a channel's status message; ``None`` for ephemeral responses."""
    return ref.id if isinstance(ref, discord.Message) else None


def to_discord_files(files: list[FilePayload] | None) -> list[discord.File]:
    """Wrap rendered file payloads for upload."""
    return [discord.File(io.BytesIO(f.data), filename=f.filename) for f in files or ()]


class ChannelPoster:
    """Posts to a channel, thread or DM."""

    def __init__(self, channel: discord.abc.Messageable, locale: str | None) -> None:
        self._channel = channel
        self._locale = locale

    @property
    def locale(self) -> str | None:
        return self._locale

    @property
    def channel(self) -> discord.abc.Messageable:
        return self._channel

    async def send_status(self, embed: discord.Embed) -> discord.Message:
        return await self._channel.send(embed=embed)

    async def edit_status(self, ref: discord.Message, embed: discord.Embed) -> None:
        await ref.edit(embed=embed)

    async def clear_status(self, ref: discord.Message) -> None:
        with contextlib.suppress(discord.HTTPException):
            await ref.delete()

    async def send(
        self,
        content: str = "",
        *,
        embed: discord.Embed | None = None,
        files: list[FilePayload] | None = None,
        view: discord.ui.View | None = None,
    ) -> discord.Message:
        # ``None`` embed/view means "no embed", "no components" to discord.py.
        return await self._channel.send(
            content=content or None,
            embed=embed,  # ty: ignore[invalid-argument-type]
            files=to_discord_files(files),
            view=view,  # ty: ignore[invalid-argument-type]
            allowed_mentions=discord.AllowedMentions.none(),
        )

    async def edit_message(
        self,
        ref: discord.Message,
        *,
        embed: discord.Embed,
        view: discord.ui.View | None = None,
    ) -> None:
        await ref.edit(content=None, embed=embed, view=view)


#: Discord stops accepting an interaction's follow-ups 15 minutes after it was
#: created; switch a little earlier to be on the safe side.
TOKEN_LIFETIME = timedelta(minutes=14)


class EphemeralPoster:
    """Posts ephemeral follow-ups to a deferred slash-command interaction.

    The interaction must have been deferred with ``ephemeral=True`` first; its
    original response is reused as the status message. Discord accepts an
    interaction's follow-ups for about 15 minutes only, so once that has passed
    the poster switches to a direct message with the same user: still private,
    and an answer that waited in a queue is not lost.
    """

    def __init__(self, interaction: discord.Interaction) -> None:
        self._interaction = interaction
        self._expires_at = interaction.created_at + TOKEN_LIFETIME
        self._dm: ChannelPoster | None = None

    @property
    def locale(self) -> str | None:
        return interaction_locale(self._interaction)

    @property
    def expired(self) -> bool:
        """True once Discord will refuse this interaction's follow-ups."""
        return discord.utils.utcnow() >= self._expires_at

    async def _by_dm(self) -> ChannelPoster:
        """Answers go to the user's inbox from then on."""
        if self._dm is None:
            channel = await self._interaction.user.create_dm()
            self._dm = ChannelPoster(channel, self.locale)
        return self._dm

    async def send_status(self, embed: discord.Embed) -> StatusRef:
        if self.expired:
            return await (await self._by_dm()).send_status(embed)
        await self._interaction.edit_original_response(embed=embed)
        return self._interaction

    async def edit_status(self, ref: StatusRef, embed: discord.Embed) -> None:
        if isinstance(ref, discord.Message):  # a status that lives in the DM
            await ref.edit(embed=embed)
        elif not self.expired:
            await ref.edit_original_response(embed=embed)

    async def clear_status(self, ref: StatusRef) -> None:
        with contextlib.suppress(discord.HTTPException):
            if isinstance(ref, discord.Message):
                await ref.delete()
            else:
                await ref.delete_original_response()

    async def send(
        self,
        content: str = "",
        *,
        embed: discord.Embed | None = None,
        files: list[FilePayload] | None = None,
        view: discord.ui.View | None = None,
    ) -> StatusRef:
        if self.expired:
            return await (await self._by_dm()).send(content, embed=embed, files=files, view=view)
        return await self._interaction.followup.send(  # ty: ignore[no-matching-overload]  # None embed/view
            content=content or None,
            embed=embed,
            files=to_discord_files(files),
            view=view,
            ephemeral=True,
            wait=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    async def edit_message(
        self,
        ref: StatusRef,
        *,
        embed: discord.Embed,
        view: discord.ui.View | None = None,
    ) -> None:
        # A message in the DM or a webhook message: both edit the same way.
        await ref.edit(content=None, embed=embed, view=view)


class FallbackPoster:
    """Posts through ``primary``; the first refusal switches everything to ``fallback``.

    Slash commands reach the bot even in channels it cannot post in, so a
    muted channel would otherwise hide an entire turn — progress, questions
    and answer alike. Delivery never raises: when even the fallback refuses,
    the message is dropped with a warning and the turn continues.
    """

    def __init__(self, primary: Poster, fallback: Poster, *, origin: Any = None) -> None:
        self._primary = primary
        self._fallback = fallback
        self._active: Poster = primary
        #: Where the conversation was asked, named in the switch notice.
        self._origin = origin

    @property
    def locale(self) -> str | None:
        return self._active.locale

    @property
    def switched(self) -> bool:
        return self._active is self._fallback

    async def _switch(self) -> None:
        if self._active is self._primary:
            logger.warning("Discord refuses this conversation's channel; using the fallback")
            self._active = self._fallback
            # Say why the conversation moved, so a DM answer is not a mystery.
            with contextlib.suppress(Exception):
                await self._fallback.send(self._why())

    def _why(self) -> str:
        """Why the conversation moved: not a member of that server, or no rights there."""
        guild = getattr(self._origin, "guild", None)
        if guild is not None and getattr(guild, "me", None) is None:
            # A user-installed app receives commands in servers it never joined.
            server = getattr(guild, "name", None) or "the server"
            return tr(self.locale, "turn.not_a_member", server=server)
        channel = getattr(self._origin, "mention", None) or "the channel"
        return tr(self.locale, "turn.dm_fallback", channel=channel)

    async def send_status(self, embed: discord.Embed) -> StatusRef:
        try:
            return await self._active.send_status(embed)
        except discord.HTTPException:
            await self._switch()
            return await self._deliver(self._fallback.send_status(embed))

    async def edit_status(self, ref: StatusRef, embed: discord.Embed) -> None:
        try:
            await self._active.edit_status(ref, embed)
        except discord.HTTPException:
            await self._switch()
            await self._quietly(self._fallback.edit_status(ref, embed))

    async def clear_status(self, ref: StatusRef) -> None:
        try:
            await self._active.clear_status(ref)
        except discord.HTTPException:
            await self._switch()
            await self._quietly(self._fallback.clear_status(ref))

    async def send(
        self,
        content: str = "",
        *,
        embed: discord.Embed | None = None,
        files: list[FilePayload] | None = None,
        view: discord.ui.View | None = None,
    ) -> StatusRef:
        try:
            return await self._active.send(content, embed=embed, files=files, view=view)
        except discord.HTTPException:
            await self._switch()
            return await self._deliver(
                self._fallback.send(content, embed=embed, files=files, view=view)
            )

    async def edit_message(
        self,
        ref: StatusRef,
        *,
        embed: discord.Embed,
        view: discord.ui.View | None = None,
    ) -> None:
        try:
            await self._active.edit_message(ref, embed=embed, view=view)
        except discord.HTTPException:
            await self._switch()
            await self._quietly(self._fallback.edit_message(ref, embed=embed, view=view))

    async def _deliver(self, sending: Awaitable[StatusRef]) -> StatusRef:
        """Try the fallback; when even it refuses, give up with a warning."""
        try:
            return await sending
        except discord.HTTPException as error:
            logger.warning("Discord refuses the fallback too; message not delivered: %s", error)
            return None

    async def _quietly(self, sending: Awaitable[None]) -> None:
        try:
            await sending
        except discord.HTTPException as error:
            logger.warning("Fallback update failed: %s", error)


def interaction_locale(interaction: discord.Interaction) -> str | None:
    """The invoking user's locale as a string such as ``pt-BR``."""
    locale = interaction.locale
    return getattr(locale, "value", None)


__all__ = [
    "ChannelPoster",
    "EphemeralPoster",
    "FallbackPoster",
    "Poster",
    "StatusRef",
    "TOKEN_LIFETIME",
    "interaction_locale",
    "status_message_id",
    "to_discord_files",
]
