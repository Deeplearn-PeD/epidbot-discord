"""The bot class: intents, startup, command sync and the shared error handler."""

import asyncio
import contextlib
import logging
import time
from typing import Any, override

import discord
from discord import app_commands
from discord.ext import commands

from .commands_locale import PtBrTranslator
from .config import Settings
from .i18n import tr
from .services import Services
from .ui import interaction_locale

logger = logging.getLogger(__name__)

COGS = ("epidbot_discord.cogs",)


class EpidBotBot(commands.Bot):
    def __init__(self, settings: Settings) -> None:
        intents = discord.Intents.none()
        intents.guilds = True
        intents.guild_messages = True
        intents.dm_messages = True
        # Only needed to read plain replies inside the bot's own threads;
        # DMs and @mentions work without it.
        intents.message_content = True
        # Passing the application id spares discord.py a request for it at login.
        options: dict[str, Any] = {}
        if settings.discord_application_id:
            options["application_id"] = settings.discord_application_id
        super().__init__(
            command_prefix=commands.when_mentioned,
            intents=intents,
            help_command=None,
            allowed_mentions=discord.AllowedMentions.none(),
            activity=discord.CustomActivity(
                name="Ask me about epidemiological data · /epidbot help"
            ),
            **options,
        )
        self.settings = settings
        self._services: Services | None = None
        self._recovered = False
        self._heartbeat: asyncio.Task[None] | None = None

    @property
    def services(self) -> Services:
        """Everything the cogs share. Exists once :meth:`setup_hook` has run."""
        if self._services is None:
            raise RuntimeError("The bot is not set up yet: services are created in setup_hook")
        return self._services

    @services.setter
    def services(self, value: Services | None) -> None:
        self._services = value

    # -- lifecycle ----------------------------------------------------------

    @override
    async def setup_hook(self) -> None:
        self._services = await Services.create(self.settings)
        for cog in COGS:
            await self.load_extension(cog)
        await self.tree.set_translator(PtBrTranslator())
        await self.sync_commands()
        await super().setup_hook()
        self._heartbeat = asyncio.create_task(self._beat(), name="epidbot-heartbeat")

    async def _beat(self) -> None:
        """Touch a file now and then while logged in: proof of life for a supervisor."""
        path = self.settings.heartbeat_path
        if path is None:
            return
        while True:
            await asyncio.sleep(self.settings.heartbeat_interval_s)
            if self.is_ready() and not self.is_closed():
                with contextlib.suppress(OSError):
                    path.write_text(f"{time.time():.0f}\n")

    async def on_ready(self) -> None:
        """Account for turns cut off by a stop — but only after a real start.

        READY arrives again on every reconnect; turns keep running through those.
        """
        recovered = 0
        if not self._recovered:
            self._recovered = True
            recovered = await self.services.coordinator.recover_after_restart(self)
        logger.info(
            "Logged in as %s (%s); %d guild(s), %d interrupted turn(s) marked",
            self.user,
            self.user.id if self.user else "?",
            len(self.guilds),
            recovered,
        )

    @override
    async def close(self) -> None:
        heartbeat, self._heartbeat = self._heartbeat, None
        if heartbeat is not None:
            heartbeat.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await heartbeat
        # Wind turns down while they can still reach Discord and EpidBot.
        if self._services is not None:
            await self._services.aclose()
        await super().close()

    # -- commands -----------------------------------------------------------

    async def sync_commands(self) -> None:
        """Guild-scoped sync while developing; global otherwise.

        Syncing both would show every command twice in the development
        guilds, so ``DISCORD_DEV_GUILD_IDS`` switches global syncing off.
        """
        # Syncing both would show every command twice in the development guilds.
        dev_guilds = sorted(self.settings.discord_dev_guild_ids) or [None]
        for guild_id in dev_guilds:
            if guild_id is not None:
                self.tree.copy_global_to(guild=discord.Object(id=guild_id))
            synced = await self.tree.sync(guild=discord.Object(id=guild_id) if guild_id else None)
            commands, subcommands = _count(synced)
            logger.info(
                "Synced %d command(s) and %d sub-command(s) %s",
                commands,
                subcommands,
                f"to guild {guild_id}" if guild_id is not None else "globally",
            )

    def guild_allowed(self, guild: discord.Guild | None) -> bool:
        """False when a server allowlist is configured and this server isn't on it."""
        allowed = self.settings.discord_guild_ids
        return guild is None or not allowed or guild.id in allowed

    async def on_app_command_error(
        self, interaction: discord.Interaction, error: app_commands.AppCommandError
    ) -> None:
        """Tell the user privately that a command failed; the details go to the log."""
        logger.error(
            "Command %s failed",
            interaction.command.qualified_name if interaction.command else "?",
            exc_info=error,
        )
        locale = interaction_locale(interaction)
        try:
            if interaction.response.is_done():
                await interaction.followup.send(tr(locale, "event.command_failed"), ephemeral=True)
            else:
                await interaction.response.send_message(
                    tr(locale, "event.command_failed"), ephemeral=True
                )
        except discord.HTTPException:
            pass


def _count(commands: list[discord.app_commands.AppCommand]) -> tuple[int, int]:
    """``(commands, sub-commands)`` among what Discord now holds."""
    is_subcommand = discord.AppCommandOptionType.subcommand
    subcommands = sum(
        1 for command in commands for option in command.options if option.type is is_subcommand
    )
    return len(commands), subcommands


__all__ = ["COGS", "EpidBotBot"]
