"""Which EpidBot account a Discord user acts as, and how accounts get linked.

In linking mode each Discord user connects their own EpidBot account with an
API key, stored encrypted. In shared-key mode (``EPIDBOT_API_KEY``) everybody
acts as the one account the bot holds.
"""

import logging
from dataclasses import dataclass

from ..config import Settings
from ..crypto import KeyCipher
from ..epidbot import EpidBotError
from ..store import Repository

logger = logging.getLogger(__name__)

#: Account id used in shared-key mode (no Discord user owns it).
SHARED_ACCOUNT_ID = 0


@dataclass(frozen=True, slots=True)
class Credential:
    """An API key and the EpidBot identity it belongs to."""

    api_key: str
    epidbot_username: str = ""
    plan: str = ""


class AccountLinkError(Exception):
    """A key was refused when linking; ``reason`` is an i18n key suffix."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(reason)
        self.reason = reason
        self.detail = detail


class AccountManager:
    def __init__(
        self,
        settings: Settings,
        repo: Repository,
        cipher: KeyCipher | None,
        client_factory,
    ) -> None:
        self._settings = settings
        self._repo = repo
        self._cipher = cipher
        self._client_factory = client_factory

    @property
    def linking_enabled(self) -> bool:
        return self._settings.linking_enabled

    async def credential_for(self, discord_user_id: int) -> Credential | None:
        """The credential this user acts with, or ``None`` if not linked."""
        if not self._settings.linking_enabled:
            return Credential(self._settings.epidbot_api_key)
        account = await self._repo.get_account(discord_user_id)
        if account is None or self._cipher is None:
            return None
        try:
            api_key = self._cipher.decrypt(account.key_ciphertext)
        except ValueError:
            logger.error(
                "Stored key for Discord user %s cannot be decrypted; unlinking", discord_user_id
            )
            await self._repo.delete_account(discord_user_id)
            return None
        return Credential(api_key, account.epidbot_username, account.plan)

    async def link(self, discord_user_id: int, api_key: str) -> tuple[Credential, str | None]:
        """Validate ``api_key`` with EpidBot and store it for this user.

        Returns the credential and a warning key (``"email_unverified"``) when
        the account is valid but cannot chat yet.
        """
        if self._cipher is None:
            raise RuntimeError("There is no account of one's own to link in shared-key mode")
        key = api_key.strip()
        client = self._client_factory(key)
        try:
            me = await client.me()
        except EpidBotError as e:
            raise AccountLinkError(e.kind, str(e)) from e
        if not me.get("is_api_enabled"):
            raise AccountLinkError("api_access")
        await self._repo.save_account(
            discord_user_id=discord_user_id,
            epidbot_user_id=int(me.get("id") or 0),
            epidbot_username=str(me.get("username") or ""),
            plan=str(me.get("plan") or ""),
            key_ciphertext=self._cipher.encrypt(key),
        )
        credential = Credential(key, str(me.get("username") or ""), str(me.get("plan") or ""))
        warning = None if me.get("email_verified") else "email_unverified"
        return credential, warning

    async def unlink(self, discord_user_id: int) -> bool:
        return await self._repo.delete_account(discord_user_id)


__all__ = ["AccountLinkError", "AccountManager", "Credential", "SHARED_ACCOUNT_ID"]
