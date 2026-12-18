"""Where a turn's messages go.

A :class:`Poster` hides the difference between a normal channel, thread or
DM (messages anyone there can see) and an ephemeral slash-command response
(only the invoking user sees it). The rest of the UI code is written against
this one interface.
"""

import contextlib
import io
from datetime import timedelta
from typing import Any, Protocol

import discord

from ..render.answer import FilePayload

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


def interaction_locale(interaction: discord.Interaction) -> str | None:
    """The invoking user's locale as a string such as ``pt-BR``."""
    locale = interaction.locale
    return getattr(locale, "value", None)


__all__ = [
    "ChannelPoster",
    "EphemeralPoster",
    "Poster",
    "StatusRef",
    "TOKEN_LIFETIME",
    "interaction_locale",
    "status_message_id",
    "to_discord_files",
]
