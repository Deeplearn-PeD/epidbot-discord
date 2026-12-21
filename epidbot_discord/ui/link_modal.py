"""The form that collects a user's EpidBot API key."""

import logging

import discord

from ..core.accounts import AccountLinkError
from ..i18n import tr

KEY_MIN, KEY_MAX = 8, 200

logger = logging.getLogger(__name__)


class LinkModal(discord.ui.Modal):
    def __init__(self, accounts, user_id: int, locale: str | None) -> None:
        super().__init__(title=tr(locale, "link.title"))
        self._accounts = accounts
        self._user_id = user_id
        self._locale = locale
        self.add_item(
            discord.ui.Label(
                text=tr(locale, "link.key_label"),
                description=tr(locale, "link.prompt"),
                component=discord.ui.TextInput(
                    placeholder=tr(locale, "link.key_placeholder")[:100],
                    style=discord.TextStyle.paragraph,
                    min_length=KEY_MIN,
                    max_length=KEY_MAX,
                    required=True,
                ),
            )
        )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        locale = getattr(interaction.locale, "value", None)
        key = self._key_value()
        try:
            credential, warning = await self._accounts.link(self._user_id, key)
        except AccountLinkError as refused:
            logger.warning(
                "Link refused for user %s: %s (%s)",
                self._user_id,
                refused.detail or refused.reason,
                refused.reason,
            )
            await interaction.response.send_message(
                refused_text(refused.reason, locale), ephemeral=True
            )
            return
        except Exception:
            await interaction.response.send_message(tr(locale, "error.unknown"), ephemeral=True)
            raise
        text = tr(
            locale,
            "link.success",
            username=credential.epidbot_username or "?",
            plan=credential.plan or "?",
            hint=masked(credential.api_key),
        )
        if warning:
            text += f"\n⚠️ {tr(locale, f'error.{warning}')}"
        await interaction.response.send_message(text, ephemeral=True)

    def _key_value(self) -> str:
        label = next(child for child in self.children if isinstance(child, discord.ui.Label))
        field = label.component
        return field.value.strip() if isinstance(field, discord.ui.TextInput) else ""


def refused_text(reason: str, locale: str | None) -> str:
    """What to tell the user when a key was refused, by :attr:`AccountLinkError.reason`."""
    if reason == "auth":
        return tr(locale, "link.bad_key", reason=reason)
    if reason in ("api_access", "email_unverified"):
        return tr(locale, f"error.{reason}")
    return tr(locale, "error.unknown")


def masked(api_key: str) -> str:
    """``ek_…wxyz`` — enough to tell keys apart, not enough to use one."""
    return f"{api_key[:3]}…{api_key[-4:]}" if len(api_key) >= 8 else "…"


__all__ = ["KEY_MAX", "KEY_MIN", "LinkModal", "masked", "refused_text"]
