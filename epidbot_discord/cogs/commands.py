"""The ``/epidbot`` command family."""

import io
import logging
from typing import override

import discord
from discord import app_commands
from discord.ext import commands

from ..bot import EpidBotBot
from ..commands_locale import L
from ..epidbot import EpidBotError
from ..i18n import tr
from ..services import Services, conversation_id
from ..store.repository import CHANNEL, EPHEMERAL, ConversationKey
from ..ui import LinkModal, describe_error, interaction_locale, masked
from .support import (
    THREAD_ARCHIVE_MINUTES,
    Launch,
    can_open_thread,
    conversation_key,
    launch_turn,
    thread_name,
)

_ASK_COLOR = discord.Colour.blurple()

logger = logging.getLogger(__name__)

#: Values of ``/epidbot locale``; ``auto`` follows the user's Discord language.
LOCALES: dict[str, str] = {
    "auto": "Discord language",
    "en": "English",
    "pt-BR": "Português (Brasil)",
    "es": "Español",
    "ar": "العربية",
    "zh-CN": "中文",
}

PROMPT_MAX_CHARS = 600


class AskModal(discord.ui.Modal):
    """Longer questions, typed in a form instead of a command option."""

    def __init__(self, cog: "CommandsCog", *, ephemeral: bool, locale: str | None) -> None:
        super().__init__(title=tr(locale, "cmd.ask.modal_title"))
        self._cog = cog
        self._ephemeral = ephemeral
        self.add_item(
            discord.ui.Label(
                text=tr(locale, "cmd.ask.modal_label"),
                component=discord.ui.TextInput(
                    placeholder=tr(locale, "cmd.ask.modal_placeholder"),
                    style=discord.TextStyle.paragraph,
                    max_length=4000,
                    required=True,
                ),
            )
        )

    @override
    async def on_submit(self, interaction: discord.Interaction) -> None:
        label = next(child for child in self.children if isinstance(child, discord.ui.Label))
        field = label.component
        if isinstance(field, discord.ui.TextInput):
            await self._cog.ask(interaction, field.value.strip(), ephemeral=self._ephemeral)


class CommandsCog(commands.Cog):
    """Talk to EpidBot from Discord."""

    group = app_commands.Group(
        name=L("epidbot"),
        description=L("Talk to EpidBot, an AI agent for public-health data"),
        allowed_contexts=app_commands.AppCommandContext(
            guild=True, dm_channel=True, private_channel=False
        ),
    )

    def __init__(self, bot: EpidBotBot) -> None:
        self.bot = bot

    @staticmethod
    def _channel(interaction: discord.Interaction) -> discord.abc.Messageable | None:
        """Where the command was used, if that is a place that holds messages."""
        channel = interaction.channel
        return channel if isinstance(channel, discord.abc.Messageable) else None

    async def _guard(self, interaction: discord.Interaction) -> bool:
        """Reject servers that are not on the allowlist, if one is configured."""
        if self.bot.guild_allowed(interaction.guild):
            return True
        await interaction.response.send_message(
            tr(interaction_locale(interaction), "guild.not_allowed"), ephemeral=True
        )
        return False

    # -- asking -------------------------------------------------------------

    @group.command(
        name=L("ask"),
        description=L("Ask EpidBot a question"),
    )
    @app_commands.describe(
        prompt=L("Your question; leave empty to type a longer one"),
        ephemeral=L("Show the answer only to you"),
    )
    async def ask_command(
        self,
        interaction: discord.Interaction,
        prompt: app_commands.Range[str, 1, PROMPT_MAX_CHARS] | None = None,
        ephemeral: bool = False,
    ) -> None:
        if not await self._guard(interaction):
            return
        locale = interaction_locale(interaction)
        self.bot.services.remember_locale(interaction.user.id, locale)
        if prompt is None:
            await interaction.response.send_modal(
                AskModal(self, ephemeral=ephemeral, locale=locale)
            )
            return
        await self.ask(interaction, prompt, ephemeral=ephemeral)

    async def ask(self, interaction: discord.Interaction, prompt: str, *, ephemeral: bool) -> None:
        """Acknowledge within Discord's 3 s window, then queue the turn."""
        bot = self.bot
        services = bot.services
        user = interaction.user
        channel = self._channel(interaction)
        if channel is None:
            return
        locale = interaction_locale(interaction)

        target: discord.abc.Messageable = channel
        key = conversation_key(channel, user.id)
        if ephemeral:
            # Defer first: the deferred ephemeral response becomes the status message.
            await interaction.response.defer(ephemeral=True, thinking=True)
            if key.kind == CHANNEL:
                key = ConversationKey(EPHEMERAL, key.scope_id, key.owner_id)
        else:
            await interaction.response.send_message(tr(locale, "ask.ack"), ephemeral=True)
            home = channel if isinstance(channel, discord.TextChannel) else None
            if (
                bot.settings.thread_mode == "auto"
                and home is not None
                and await can_open_thread(home, interaction.guild.me if interaction.guild else None)
            ):
                try:
                    echo = await home.send(
                        embed=discord.Embed(
                            title=tr(locale, "ask.echo_title", mention=user.mention),
                            description=prompt[:4096],
                            color=_ASK_COLOR,
                        )
                    )
                    thread = await home.create_thread(
                        name=thread_name(prompt),
                        message=echo,
                        type=discord.ChannelType.public_thread,
                        auto_archive_duration=THREAD_ARCHIVE_MINUTES,
                    )
                except discord.HTTPException as error:
                    logger.warning("Could not open a thread; answering here: %s", error)
                else:
                    target = thread
                    key = conversation_key(thread, user.id)
                    await interaction.edit_original_response(
                        content=tr(locale, "ask.ack_thread", thread=thread.mention)
                    )
        await launch_turn(
            bot,
            Launch(
                user=user,
                prompt=prompt,
                target=target,
                key=key,
                ui_locale=locale,
                answer_locale=await services.answer_locale_for(user.id, locale),
                ephemeral_interaction=interaction if ephemeral else None,
            ),
        )

    # -- the conversation ---------------------------------------------------

    @group.command(
        name=L("new"),
        description=L("Start a fresh EpidBot conversation here"),
    )
    async def new_command(self, interaction: discord.Interaction) -> None:
        if not await self._guard(interaction):
            return
        locale = interaction_locale(interaction)
        channel = self._channel(interaction)
        if channel is None:
            return
        reset = await self.bot.services.conversations.reset(
            conversation_key(channel, interaction.user.id)
        )
        await interaction.response.send_message(
            tr(locale, "cmd.new.done" if reset else "cmd.new.none"), ephemeral=True
        )

    @group.command(
        name=L("cancel"),
        description=L("Stop EpidBot's current answer here"),
    )
    async def cancel_command(self, interaction: discord.Interaction) -> None:
        if not await self._guard(interaction):
            return
        locale = interaction_locale(interaction)
        channel = self._channel(interaction)
        if channel is None:
            return
        outcome = await self.bot.services.coordinator.cancel(
            conversation_key(channel, interaction.user.id), interaction.user.id
        )
        await interaction.response.send_message(
            tr(locale, f"cmd.cancel.{outcome.state}"), ephemeral=True
        )

    @group.command(
        name=L("status"),
        description=L("Your EpidBot account, session and quota"),
    )
    async def status_command(self, interaction: discord.Interaction) -> None:
        if not await self._guard(interaction):
            return
        locale = interaction_locale(interaction)
        channel = self._channel(interaction)
        if channel is None:
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        embed = await build_status_embed(
            self.bot.services,
            interaction.user.id,
            conversation_key(channel, interaction.user.id),
            locale,
        )
        await interaction.followup.send(embed=embed, ephemeral=True)

    @group.command(
        name=L("locale"),
        description=L("Language EpidBot answers you in"),
    )
    @app_commands.describe(language=L("Language to answer in"))
    @app_commands.choices(
        language=[app_commands.Choice(name=name, value=value) for value, name in LOCALES.items()]
    )
    async def locale_command(
        self, interaction: discord.Interaction, language: app_commands.Choice[str]
    ) -> None:
        if not await self._guard(interaction):
            return
        locale = interaction_locale(interaction)
        value = None if language.value == "auto" else language.value
        await self.bot.services.repo.set_locale(interaction.user.id, value)
        answer = await self.bot.services.answer_locale_for(interaction.user.id, locale)
        await interaction.response.send_message(
            tr(locale, "cmd.locale.done", language=answer), ephemeral=True
        )

    @group.command(
        name=L("history"),
        description=L("This conversation in EpidBot, as a file"),
    )
    async def history_command(self, interaction: discord.Interaction) -> None:
        if not await self._guard(interaction):
            return
        locale = interaction_locale(interaction)
        services = self.bot.services
        channel = self._channel(interaction)
        if channel is None:
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        session_id = await services.conversations.current_session(
            conversation_key(channel, interaction.user.id)
        )
        if session_id is None:
            await interaction.followup.send(tr(locale, "cmd.new.none"), ephemeral=True)
            return
        transcript = await services.transcript_for(interaction.user.id, session_id, locale)
        if transcript is None:
            linked = await services.credential_for(interaction.user.id) is not None
            await interaction.followup.send(
                tr(locale, "error.transport" if linked else "link.not_linked_short"),
                ephemeral=True,
            )
            return
        await interaction.followup.send(
            file=discord.File(io.BytesIO(transcript.data), filename=transcript.filename),
            ephemeral=True,
        )

    # -- account ------------------------------------------------------------

    @group.command(
        name=L("link"),
        description=L("Connect your EpidBot account"),
    )
    async def link_command(self, interaction: discord.Interaction) -> None:
        if not await self._guard(interaction):
            return
        locale = interaction_locale(interaction)
        services = self.bot.services
        if not services.accounts.linking_enabled:
            await interaction.response.send_message(tr(locale, "link.shared_mode"), ephemeral=True)
            return
        await interaction.response.send_modal(
            LinkModal(services.accounts, interaction.user.id, locale)
        )

    @group.command(
        name=L("unlink"),
        description=L("Disconnect your EpidBot account"),
    )
    async def unlink_command(self, interaction: discord.Interaction) -> None:
        if not await self._guard(interaction):
            return
        locale = interaction_locale(interaction)
        unlinked = await self.bot.services.accounts.unlink(interaction.user.id)
        await interaction.response.send_message(
            tr(locale, "link.unlinked" if unlinked else "link.not_linked_short"), ephemeral=True
        )

    @group.command(
        name=L("help"),
        description=L("How to talk to EpidBot here"),
    )
    async def help_command(self, interaction: discord.Interaction) -> None:
        if not await self._guard(interaction):
            return
        await interaction.response.send_message(
            tr(interaction_locale(interaction), "cmd.help.text"), ephemeral=True
        )


async def build_status_embed(
    services: Services, user_id: int, key: ConversationKey, locale: str | None
) -> discord.Embed:
    """What ``/epidbot status`` shows."""
    embed = discord.Embed(title=tr(locale, "cmd.status.title"), color=_ASK_COLOR)
    credential = await services.credential_for(user_id)
    if credential is None:
        embed.description = tr(locale, "link.not_linked_short")
        return embed
    embed.add_field(
        name=tr(locale, "cmd.status.account"),
        value=f"**{credential.epidbot_username or '?'}** · {credential.plan or '?'}",
    )
    embed.add_field(name=tr(locale, "cmd.status.key"), value=masked(credential.api_key))

    session_id = await services.conversations.current_session(key)
    if session_id is not None:
        embed.add_field(
            name=tr(locale, "cmd.status.session"),
            value=f"#{session_id} · [↗]({services.settings.session_url(session_id)})",
        )
    job = services.queues.find(conversation_id(key), services.coordinator.account_id_for(user_id))
    if job is None:
        queue = tr(locale, "cmd.status.idle")
    else:
        position = services.queues.position(job.account_id, job)
        queue = (
            tr(locale, "cmd.status.active")
            if position == 0
            else tr(locale, "status.queued", position=position)
        )
    embed.add_field(name=tr(locale, "cmd.status.queue"), value=queue)
    embed.add_field(
        name=tr(locale, "cmd.status.locale"),
        value=await services.answer_locale_for(user_id, locale),
    )
    try:
        quota = (await services.client_for(credential.api_key).usage(1)).get("quota") or {}
        embed.add_field(
            name=tr(locale, "cmd.status.quota"),
            value=tr(
                locale,
                "cmd.status.quota_value",
                used=f"{int(quota.get('tokens_used') or 0):,}",
                limit=f"{int(quota.get('tokens_limit') or 0):,}",
                date=quota.get("reset_date") or "—",
            ),
        )
    except EpidBotError as error:
        embed.add_field(name=tr(locale, "cmd.status.quota"), value=describe_error(error, locale))
    return embed


__all__ = ["LOCALES", "PROMPT_MAX_CHARS", "AskModal", "CommandsCog", "build_status_embed"]
