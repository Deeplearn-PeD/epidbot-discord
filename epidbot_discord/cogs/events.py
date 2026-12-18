"""Greetings and housekeeping tied to Discord events."""

import logging

import discord
from discord.ext import commands

from ..bot import EpidBotBot
from ..i18n import tr

logger = logging.getLogger(__name__)


class EventsCog(commands.Cog):
    def __init__(self, bot: EpidBotBot) -> None:
        self.bot = bot

    @commands.Cog.listener("on_guild_join")
    async def on_guild_join(self, guild: discord.Guild) -> None:
        """Welcome a new server in its system channel, if we may post there."""
        if not self.bot.guild_allowed(guild):
            logger.info("Joined guild %s (%s), which is not on the allowlist", guild.name, guild.id)
            return
        channel = guild.system_channel
        me = guild.me
        if channel is None or me is None or not channel.permissions_for(me).send_messages:
            return
        try:
            # A Locale enum ("pt-BR"), not a string.
            await channel.send(tr(guild.preferred_locale.value, "event.joined"))
        except discord.HTTPException as error:
            logger.warning("Could not post the welcome message in guild %s: %s", guild.id, error)
        logger.info("Joined guild %s (%s)", guild.name, guild.id)


__all__ = ["EventsCog"]
