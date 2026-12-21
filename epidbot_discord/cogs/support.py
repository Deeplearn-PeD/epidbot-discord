"""Starting a turn from Discord, shared by the command and chat cogs."""

import logging
from dataclasses import dataclass
from typing import Literal

import discord

from ..epidbot import EpidBotError
from ..i18n import tr
from ..services import TurnDraft
from ..store.repository import CHANNEL, DM, THREAD, ConversationKey
from ..ui import ChannelPoster, EphemeralPoster, FallbackPoster, masked

logger = logging.getLogger(__name__)

THREAD_NAME_CHARS = 100
THREAD_ARCHIVE_MINUTES = 60

#: Pings the person being answered to; never @everyone or roles.
USER_MENTIONS = discord.AllowedMentions(everyone=False, users=True, roles=False)


@dataclass(slots=True)
class Launch:
    """Where and how to run a turn."""

    user: discord.User | discord.Member
    prompt: str
    #: Channel, thread or DM where the status message and the answer go.
    target: discord.abc.Messageable
    key: ConversationKey
    ui_locale: str | None
    answer_locale: str
    attachments: tuple[discord.Attachment, ...] = ()
    #: Attachments set aside before the turn (not an image, or too large).
    skipped_attachments: int = 0
    #: Set for private answers: the interaction already deferred ephemerally.
    ephemeral_interaction: discord.Interaction | None = None


LaunchState = Literal["started", "queued", "not_linked", "rejected"]


@dataclass(slots=True, frozen=True)
class LaunchResult:
    state: LaunchState
    skipped_attachments: int = 0
    #: Queue position when the account was busy (0 = started right away).
    position: int = 0


def conversation_key(channel: discord.abc.Messageable, user_id: int) -> ConversationKey:
    """The conversation a message in ``channel`` belongs to for this user."""
    if isinstance(channel, discord.Thread):
        return ConversationKey(THREAD, channel.id, user_id)
    if isinstance(channel, discord.abc.PrivateChannel):
        return ConversationKey(DM, channel.id, user_id)
    # Every channel that holds messages has an id; only discord.py's base class doesn't say so.
    return ConversationKey(CHANNEL, channel.id, user_id)  # ty: ignore[missing-attribute]


def thread_name(prompt: str) -> str:
    from ..core.conversations import session_title

    return session_title(prompt)[:THREAD_NAME_CHARS]


async def can_open_thread(channel: discord.abc.Messageable, me: discord.Member | None) -> bool:
    """Whether the bot may open a public thread on a message in ``channel``."""
    return (
        isinstance(channel, discord.TextChannel)
        and me is not None
        and channel.permissions_for(me).create_public_threads
    )


def not_linked_text(user_mention: str, key: ConversationKey, locale: str | None) -> str:
    """What to tell someone who has not connected an EpidBot account yet."""
    # In a DM the person is already the only reader; no need to ping them.
    mention = "" if key.kind == DM else user_mention
    return tr(locale, "not_linked", mention=mention).lstrip()


async def say(
    channel: discord.abc.Messageable,
    user: discord.User | discord.Member,
    text: str,
    *,
    reference: discord.Message | None = None,
) -> None:
    """Post in ``channel``; when Discord refuses, try the user's direct messages.

    Slash commands reach the bot even in channels it cannot post in, so a
    muted channel would otherwise swallow a notice without a word to whoever
    asked. A DM still works unless the user turned those off.
    """
    try:
        if reference is not None:
            await channel.send(text, reference=reference, allowed_mentions=USER_MENTIONS)
        else:
            await channel.send(text, allowed_mentions=USER_MENTIONS)
        return
    except discord.HTTPException as error:
        logger.warning(
            "Could not post in %s (%s); trying a direct message",
            getattr(channel, "mention", None) or getattr(channel, "id", "?"),
            error,
        )
    create_dm = getattr(user, "create_dm", None)
    if create_dm is None:  # plain stand-ins in tests
        return
    try:
        dm_channel = await create_dm()
        await dm_channel.send(text, allowed_mentions=USER_MENTIONS)
    except discord.HTTPException as error:
        logger.warning("Could not reach the user by direct message either: %s", error)


async def tell(launch: Launch, text: str, *, ephemeral_fallback: bool = True) -> None:
    """Say something to the user: privately if possible, else in the target."""
    interaction = launch.ephemeral_interaction
    if interaction is not None:
        try:
            if interaction.response.is_done():
                await interaction.followup.send(text, ephemeral=True)
            else:
                await interaction.response.send_message(text, ephemeral=True)
            return
        except discord.HTTPException:
            return
    await say(launch.target, launch.user, text)


async def launch_turn(bot, launch: Launch) -> LaunchResult:
    """Queue a turn for the user and account behind ``launch``."""
    services = bot.services
    user = launch.user
    locale = launch.ui_locale

    credential = await services.credential_for(user.id)
    if credential is None:
        await tell(launch, not_linked_text(user.mention, launch.key, locale))
        return LaunchResult("not_linked")

    images: list[str] = []
    skipped = launch.skipped_attachments
    unsupported = launch.attachments and services.settings.epidbot_chat_transport == "rest"
    if unsupported:
        # The REST transport cannot carry images; the notice below says so
        # instead of the turn dying halfway with an obscure error.
        skipped += len(launch.attachments)
        launch.attachments = ()
    if launch.attachments:
        client = services.client_for(credential.api_key)
        for attachment in launch.attachments:
            try:
                data = await attachment.read()
                record = await client.upload_image(
                    data, attachment.filename, (attachment.content_type or "").split(";")[0]
                )
            except (EpidBotError, ValueError, discord.HTTPException) as error:
                logger.warning("Could not attach %s: %s", attachment.filename, error)
                skipped += 1
                continue
            if record.get("path"):
                images.append(str(record["path"]))

    if launch.ephemeral_interaction is not None:
        poster = EphemeralPoster(launch.ephemeral_interaction)
    else:
        # If the channel refuses to carry the conversation, the user's inbox
        # still works; the poster switches there at Discord's first refusal.
        inbox = ChannelPoster(await user.create_dm(), locale)
        poster = FallbackPoster(ChannelPoster(launch.target, locale), inbox, origin=launch.target)
    draft = TurnDraft(
        user_id=user.id,
        key=launch.key,
        prompt=launch.prompt,
        poster=poster,
        ui_locale=locale,
        answer_locale=launch.answer_locale,
        images=tuple(images),
        ephemeral=launch.ephemeral_interaction is not None,
    )
    outcome = await services.coordinator.start(draft)
    if outcome.state == "rejected":
        await poster.send(outcome.message)
    elif skipped:
        reason = "ask.attachments_unsupported" if unsupported else "ask.attachments_skipped"
        await poster.send(tr(locale, reason, count=skipped))
    return LaunchResult(outcome.state, skipped, outcome.position)


__all__ = [
    "Launch",
    "LaunchResult",
    "can_open_thread",
    "conversation_key",
    "launch_turn",
    "masked",
    "not_linked_text",
    "say",
    "tell",
    "thread_name",
]
