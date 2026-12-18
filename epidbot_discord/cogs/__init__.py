"""Cog registration: ``bot.load_extension("epidbot_discord.cogs")``."""

from ..bot import EpidBotBot
from .chat import ChatCog
from .commands import CommandsCog
from .events import EventsCog


async def setup(bot: EpidBotBot) -> None:
    await bot.add_cog(CommandsCog(bot))
    await bot.add_cog(ChatCog(bot))
    await bot.add_cog(EventsCog(bot))


__all__ = ["setup"]
