"""Application services shared by every cog, and the turn coordinator.

The coordinator is the seam between Discord and the EpidBot client: it
resolves who is asking and with which account, binds the conversation to an
EpidBot session, queues the turn for that account and starts the runner with
a Discord-facing sink.
"""

import asyncio
import contextlib
import logging
from dataclasses import dataclass, replace
from functools import partial
from typing import Literal

import aiohttp
import discord

from .config import Settings
from .core import (
    SHARED_ACCOUNT_ID,
    AccountManager,
    AccountQueues,
    ConversationManager,
    Credential,
    PendingQuestions,
    TurnJob,
    TurnRunner,
)
from .crypto import KeyCipher
from .epidbot import EpidBotClient, EpidBotError, TurnRequest
from .i18n import epidbot_locale, tr
from .render.answer import FilePayload
from .render.progress import ProgressState, build_status_embed
from .store import Database, Repository
from .store.repository import ConversationKey, InflightTurn
from .ui import DiscordTurnSink, Poster, StatusRef, describe_error, status_message_id
from .ui.messages import build_notice_embed, build_transcript

logger = logging.getLogger(__name__)


def conversation_id(key: ConversationKey) -> str:
    """Stable id of a conversation, used to find a queued or running turn."""
    return f"{key.kind}:{key.scope_id}:{key.owner_id}"


class ClientCache:
    """One EpidBot client per API key, sharing one HTTP session."""

    def __init__(self, http: aiohttp.ClientSession, settings: Settings) -> None:
        self._http = http
        self._settings = settings
        self._clients: dict[str, EpidBotClient] = {}

    def for_key(self, api_key: str) -> EpidBotClient:
        client = self._clients.get(api_key)
        if client is None:
            client = EpidBotClient(
                self._http,
                self._settings.epidbot_api_url,
                api_key,
                request_timeout_s=self._settings.epidbot_request_timeout_s,
                transport=self._settings.epidbot_chat_transport,
            )
            self._clients[api_key] = client
        return client


@dataclass(frozen=True, slots=True)
class TurnDraft:
    """Everything needed to run one turn for one Discord user."""

    user_id: int
    key: ConversationKey
    prompt: str
    poster: Poster
    #: Language of the bot's own messages.
    ui_locale: str | None
    #: Language EpidBot answers in.
    answer_locale: str
    #: Server-side paths of attached images (``POST /chat/images``).
    images: tuple[str, ...] = ()
    #: True when only the asking user may see the answer (a private slash reply).
    ephemeral: bool = False
    #: A "queued" notice already on screen that the turn should take over.
    adopt_status: StatusRef | None = None


@dataclass(frozen=True, slots=True)
class StartOutcome:
    state: Literal["started", "queued", "not_linked", "rejected"]
    position: int = 0
    message: str = ""
    job: TurnJob | None = None


@dataclass(frozen=True, slots=True)
class CancelOutcome:
    state: Literal["running", "queued", "nothing"]


@dataclass(slots=True)
class _Queued:
    """What a submitted turn needs once the account is free."""

    draft: TurnDraft
    client: EpidBotClient
    session_id: int
    inflight_id: int


class TurnCoordinator:
    def __init__(self, services: "Services") -> None:
        self._services = services
        self._queued: dict[TurnJob, _Queued] = {}
        self._runners: dict[TurnJob, TurnRunner] = {}

    def account_id_for(self, discord_user_id: int) -> int:
        """Turns of one EpidBot account never run in parallel."""
        if self._services.settings.linking_enabled:
            return discord_user_id
        return SHARED_ACCOUNT_ID

    async def start(self, draft: TurnDraft) -> StartOutcome:
        """Queue a turn. Returns quickly; the answer is posted asynchronously."""
        services = self._services
        credential = await services.accounts.credential_for(draft.user_id)
        if credential is None:
            return StartOutcome("not_linked")
        account_id = self.account_id_for(draft.user_id)
        client = services.clients.for_key(credential.api_key)
        try:
            session_id = await services.conversations.session_for(draft.key, client, draft.prompt)
        except EpidBotError as error:
            logger.warning(
                "Turn for %s rejected: %s (%s)",
                conversation_id(draft.key),
                error,
                type(error).__name__,
            )
            return StartOutcome("rejected", message=describe_error(error, draft.ui_locale))

        draft = await self._announce_if_busy(draft, account_id)
        inflight_id = await services.repo.add_inflight(
            account_id=account_id,
            session_id=session_id,
            key=draft.key,
            channel_id=draft.key.scope_id,
            status_message_id=getattr(draft.adopt_status, "id", None),
            prompt=draft.prompt[:500],
        )
        entry = _Queued(draft=draft, client=client, session_id=session_id, inflight_id=inflight_id)
        job = TurnJob(
            account_id=account_id,
            conversation_id=conversation_id(draft.key),
            run=partial(self._execute, entry),
        )
        self._queued[job] = entry
        position = await services.queues.submit(job)
        return StartOutcome("queued" if position else "started", position=position, job=job)

    async def _announce_if_busy(self, draft: TurnDraft, account_id: int) -> TurnDraft:
        """When the account is busy, post "queued" before submitting.

        The turn may start the instant it is submitted (if the one ahead
        finishes meanwhile), so the notice must already exist for it to adopt.
        """
        queues = self._services.queues
        # Same numbering as ``AccountQueues.position``: turns that will run first.
        ahead = len(queues.pending(account_id)) + (queues.running(account_id) is not None)
        if not ahead:
            return replace(draft, adopt_status=None)
        position = ahead
        try:
            ref = await draft.poster.send_status(
                build_status_embed(ProgressState.queued(position), draft.ui_locale)
            )
        except discord.HTTPException as error:
            logger.warning("Could not post the queued notice: %s", error)
            return replace(draft, adopt_status=None)
        return replace(draft, adopt_status=ref)

    async def _execute(self, entry: _Queued) -> None:
        services = self._services
        job = self._forget(entry)
        if job is None:  # withdrawn while it waited
            await services.repo.clear_inflight(entry.inflight_id)
            return
        if job.cancelled.is_set():
            await services.repo.clear_inflight(entry.inflight_id)
            return
        await services.repo.update_inflight(entry.inflight_id, state="running")

        draft = entry.draft
        if await services.accounts.credential_for(draft.user_id) is None:
            # Unlinked while the turn waited in the queue.
            await services.repo.clear_inflight(entry.inflight_id)
            return
        sink = DiscordTurnSink(
            poster=draft.poster,
            client=entry.client,
            settings=services.settings,
            owner_id=draft.user_id,
            key=draft.key,
            # Typed replies are read from the channel, and a restart finds the status
            # message there; neither applies to an answer only one person sees.
            pending=None if draft.ephemeral else services.pending,
            adopt_status=draft.adopt_status,
            on_status=None
            if draft.ephemeral
            else partial(self._remember_status, entry.inflight_id),
        )
        runner = TurnRunner(
            entry.client,
            TurnRequest(
                message=draft.prompt,
                session_id=entry.session_id,
                locale=draft.answer_locale,
                images=draft.images,
            ),
            sink,
            timeout_s=services.settings.turn_timeout_s,
            clarification_timeout_s=services.settings.clarification_timeout_s,
            live_preview=services.settings.live_preview,
        )
        self._runners[job] = runner
        try:
            await runner.run()
            await services.repo.clear_inflight(entry.inflight_id)
        except asyncio.CancelledError:
            # Stopping mid-turn: keep the row, so the next start can tell the user.
            raise
        finally:
            self._runners.pop(job, None)

    def _forget(self, entry: _Queued) -> TurnJob | None:
        """The entry stops waiting; returns its job, or ``None`` if it was withdrawn."""
        for job, queued in self._queued.items():
            if queued is entry:
                del self._queued[job]
                return job
        return None

    async def _remember_status(self, inflight_id: int, ref: StatusRef) -> None:
        """Note where the status message is, so a restart can turn it into a notice."""
        message_id = status_message_id(ref)
        if message_id is not None:
            await self._services.repo.update_inflight(inflight_id, status_message_id=message_id)

    async def cancel(self, key: ConversationKey, discord_user_id: int) -> CancelOutcome:
        """Cancel the queued or running turn of a conversation."""
        services = self._services
        job = services.queues.find(conversation_id(key), self.account_id_for(discord_user_id))
        if job is None:
            return CancelOutcome("nothing")
        if services.queues.cancel_pending(lambda other: other is job):
            await self._withdraw(job)
            return CancelOutcome("queued")
        runner = self._runners.get(job)
        if runner is None:
            return CancelOutcome("nothing")
        await runner.cancel()
        return CancelOutcome("running")

    async def _withdraw(self, job: TurnJob) -> None:
        """Clean up a turn cancelled before it started."""
        services = self._services
        entry = self._queued.pop(job, None)
        if entry is None:
            return
        await services.repo.clear_inflight(entry.inflight_id)
        draft = entry.draft
        if draft.adopt_status is not None:
            notice = build_notice_embed(
                tr(draft.ui_locale, "turn.queued_cancelled"), draft.ui_locale
            )
            with contextlib.suppress(discord.HTTPException):
                await draft.poster.edit_message(draft.adopt_status, embed=notice)

    async def _mark_interrupted(self, bot: discord.Client, row: InflightTurn) -> None:
        """Best effort: say in the conversation that its turn was cut off."""
        notice = build_notice_embed(tr(None, "turn.restarted"), None, partial=row.prompt)
        try:
            channel = bot.get_channel(row.channel_id)
            if channel is None:
                channel = await bot.fetch_channel(row.channel_id)
            if isinstance(channel, discord.abc.Messageable):
                if row.status_message_id is not None:
                    message = await channel.fetch_message(row.status_message_id)
                    await message.edit(embed=notice)
                else:
                    await channel.send(embed=notice)
        except Exception as error:  # noqa: BLE001 - housekeeping must not stop startup
            logger.warning(
                "Could not mark interrupted turn in channel %s: %r", row.channel_id, error
            )

    async def recover_after_restart(self, bot: discord.Client) -> int:
        """Account for turns that were in flight when the bot stopped."""
        rows = await self._services.repo.list_inflight()
        for row in rows:
            # The turn is gone whatever we manage to tell the user.
            await self._mark_interrupted(bot, row)
            await self._services.repo.clear_inflight(row.id)
        if rows:
            logger.info("Marked %d interrupted turn(s) after restart", len(rows))
        return len(rows)


class Services:
    """Every long-lived object the bot needs."""

    def __init__(self, settings: Settings, http: aiohttp.ClientSession, db: Database) -> None:
        self.settings = settings
        self.http = http
        self.db = db
        self.repo = Repository(db)
        self.cipher = KeyCipher(settings.secret_key) if settings.secret_key else None
        self.clients = ClientCache(http, settings)
        self.accounts = AccountManager(settings, self.repo, self.cipher, self.clients.for_key)
        self.conversations = ConversationManager(self.repo, settings)
        self.queues = AccountQueues()
        self.pending = PendingQuestions()
        self.coordinator = TurnCoordinator(self)
        self._locales: dict[int, str] = {}

    @classmethod
    async def create(cls, settings: Settings) -> "Services":
        db = Database(settings.state_db_path)
        await db.open()
        return cls(settings, aiohttp.ClientSession(), db)

    async def aclose(self) -> None:
        await self.queues.aclose()
        await self.http.close()
        await self.db.close()

    # -- languages ----------------------------------------------------------

    def remember_locale(self, user_id: int, locale: str | None) -> None:
        """Remember a user's Discord locale from an interaction for later messages."""
        if locale:
            self._locales[user_id] = locale

    def ui_locale_for(self, user_id: int, locale: str | None = None) -> str | None:
        return locale or self._locales.get(user_id)

    async def answer_locale_for(self, user_id: int, discord_locale: str | None) -> str:
        """The language EpidBot answers in for this user."""
        saved = await self.repo.get_locale(user_id)
        if saved:
            return saved
        return epidbot_locale(discord_locale, self.settings.epidbot_default_locale)

    # -- accounts -----------------------------------------------------------

    async def credential_for(self, user_id: int) -> Credential | None:
        return await self.accounts.credential_for(user_id)

    def client_for(self, api_key: str) -> EpidBotClient:
        return self.clients.for_key(api_key)

    async def transcript_for(
        self, user_id: int, session_id: int, locale: str | None
    ) -> FilePayload | None:
        """The session's messages as a Markdown file, or ``None`` if unavailable."""
        credential = await self.accounts.credential_for(user_id)
        if credential is None:
            return None
        try:
            messages = await self.clients.for_key(credential.api_key).session_messages(session_id)
        except EpidBotError as error:
            logger.info("Could not fetch session %s: %s", session_id, error)
            return None
        return build_transcript(messages, session_id, locale)


__all__ = [
    "CancelOutcome",
    "ClientCache",
    "Credential",
    "Services",
    "StartOutcome",
    "TurnCoordinator",
    "TurnDraft",
    "conversation_id",
]
