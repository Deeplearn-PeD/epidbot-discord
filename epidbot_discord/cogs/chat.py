"""Conversation without commands: DMs, @mentions, replies and bot threads."""

import logging
import time

import discord
from discord.ext import commands

from ..bot import EpidBotBot
from ..core.triggers import DM, MENTION, THREAD, classify_message
from ..i18n import tr
from ..store.repository import THREAD as THREAD_KIND
from .support import (
    THREAD_ARCHIVE_MINUTES,
    USER_MENTIONS,
    Launch,
    can_open_thread,
    conversation_key,
    launch_turn,
    not_linked_text,
    thread_name,
)

logger = logging.getLogger(__name__)


class ChatCog(commands.Cog):
    def __init__(self, bot: EpidBotBot) -> None:
        self.bot = bot
        self._last_turn_at: dict[int, float] = {}

    @commands.Cog.listener("on_message")
    async def on_message(self, message: discord.Message) -> None:
        """React to messages that are questions for (or answers to) EpidBot."""
        bot = self.bot
        if message.author.bot or message.webhook_id is not None:
            return
        services = bot.services
        if not bot.guild_allowed(message.guild):
            return
        if bot.user is None:  # pragma: no cover - only before READY
            return

        channel = message.channel
        thread_owners = (
            await services.repo.conversation_owners(THREAD_KIND, channel.id)
            if isinstance(channel, discord.Thread)
            else set()
        )
        trigger = classify_message(
            message, bot_user_id=bot.user.id, thread_is_managed=bool(thread_owners)
        )
        if trigger is None:
            return

        user = message.author
        if thread_owners and user.id not in thread_owners:
            # A thread the bot opened is one person's conversation; whoever
            # else posts in it is told how to start their own (once in a while).
            if self._within_cooldown(user.id):
                await channel.send(
                    tr(
                        services.ui_locale_for(user.id),
                        "user.not_owner",
                        owner=f"<@{min(thread_owners)}>",
                    ),
                    reference=message,
                    allowed_mentions=USER_MENTIONS,
                )
            return
        key = conversation_key(channel, user.id)

        # A message typed while EpidBot waits for an answer is that answer.
        if trigger.kind in (DM, THREAD) and services.pending.submit_text(key, message.content):
            return

        if trigger.kind == MENTION and not trigger.prompt and not trigger.images:
            await message.channel.send(
                tr(services.ui_locale_for(user.id), "ask.no_content"),
                reference=message,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            return

        key = conversation_key(channel, user.id)
        if await services.credential_for(user.id) is None:
            # Checked before a thread is opened: there is nothing to answer in it.
            await channel.send(
                not_linked_text(user.mention, key, services.ui_locale_for(user.id)),
                reference=message,
                allowed_mentions=USER_MENTIONS,
            )
            return

        if not self._within_cooldown(user.id):
            return

        target: discord.abc.Messageable = channel
        if (
            trigger.kind == MENTION
            and bot.settings.thread_mode == "auto"
            and await can_open_thread(channel, message.guild.me if message.guild else None)
        ):
            try:
                target = await message.create_thread(
                    name=thread_name(trigger.prompt or "…"),
                    auto_archive_duration=THREAD_ARCHIVE_MINUTES,
                )
                key = conversation_key(target, user.id)
            except discord.HTTPException as error:
                logger.warning("Could not open a thread; answering inline: %s", error)

        await launch_turn(
            bot,
            Launch(
                user=user,
                prompt=trigger.prompt,
                target=target,
                key=key,
                ui_locale=services.ui_locale_for(user.id),
                answer_locale=await services.answer_locale_for(user.id, None),
                attachments=trigger.images,
                skipped_attachments=trigger.skipped,
            ),
        )

    def _within_cooldown(self, user_id: int) -> bool:
        """Rate-limit how fast one user may start turns."""
        now = time.monotonic()
        last = self._last_turn_at.get(user_id, 0.0)
        if now - last < self.bot.settings.user_cooldown_s:
            return False
        self._last_turn_at[user_id] = now
        if len(self._last_turn_at) > 10_000:
            cutoff = now - self.bot.settings.user_cooldown_s
            self._last_turn_at = {uid: at for uid, at in self._last_turn_at.items() if at > cutoff}
        return True


__all__ = ["ChatCog"]
