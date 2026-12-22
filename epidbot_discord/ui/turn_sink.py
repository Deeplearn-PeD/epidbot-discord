"""Shows one turn in Discord: status message, question controls, final answer.

This is the Discord implementation of the runner's :class:`TurnSink`. It
knows nothing about the EpidBot protocol — it only reacts to what the runner
reports.
"""

import logging
from collections.abc import Awaitable, Callable

import discord

from ..config import Settings
from ..core.pending import PendingQuestions
from ..core.turn_runner import (
    ClarificationQuestion,
    ClarificationReply,
    StopReason,
    TurnResult,
    TurnSink,
)
from ..epidbot import EpidBotClient, EpidBotError, plot_path
from ..i18n import tr
from ..render.answer import render_answer
from ..render.markdown import extract_images
from ..render.progress import ProgressState, StatusPublisher
from ..store.repository import ConversationKey
from .clarification_view import ClarificationView, answers_to_text
from .messages import add_answered_field, build_notice_embed, build_question_embed, describe_error
from .poster import Poster, StatusRef

logger = logging.getLogger(__name__)

#: Told where the turn's status message ended up (see ``status_message_id``).
StatusListener = Callable[[StatusRef], Awaitable[None]]


class DiscordTurnSink(TurnSink):
    def __init__(
        self,
        *,
        poster: Poster,
        client: EpidBotClient,
        settings: Settings,
        owner_id: int,
        key: ConversationKey | None = None,
        pending: PendingQuestions | None = None,
        adopt_status: StatusRef | None = None,
        on_status: StatusListener | None = None,
    ) -> None:
        self._poster = poster
        self._client = client
        self._settings = settings
        self._owner_id = owner_id
        self._key = key
        self._pending = pending
        self._adopt_status: StatusRef | None = adopt_status
        self._on_status = on_status
        self._publisher: StatusPublisher | None = None
        self._question_message: StatusRef | None = None

    @property
    def locale(self) -> str | None:
        return self._poster.locale

    async def progress(self, state: ProgressState) -> None:
        if self._publisher is None:
            self._publisher = StatusPublisher(
                self._poster, state, self._settings.status_edit_interval_s
            )
            adopted = self._adopt_status is not None
            await self._publisher.start(self._adopt_status)
            self._adopt_status = None
            if not adopted and self._on_status is not None:
                await self._on_status(self._publisher.ref)
        else:
            self._publisher.state = state
            await self._publisher.refresh()

    async def ask(self, question: ClarificationQuestion) -> ClarificationReply:
        view = ClarificationView(question, owner_id=self._owner_id, locale=self.locale)
        self._question_message = await self._poster.send(
            embed=build_question_embed(question, self.locale), view=view
        )
        # A typed reply in the conversation also answers a single question.
        typed_key = (
            self._key
            if self._key is not None and self._pending is not None and question.typed_ok
            else None
        )
        if typed_key is not None:
            assert self._pending is not None
            self._pending.open(typed_key, lambda text: view.resolve(ClarificationReply(text=text)))
        try:
            return await view.future
        finally:
            if typed_key is not None:
                assert self._pending is not None
                self._pending.close(typed_key)
            await self._settle_question(view)

    async def completed(self, result: TurnResult) -> None:
        plots = {}
        for ref in dict.fromkeys([*result.images, *extract_images(result.content)[1]]):
            try:
                plot = await self._client.fetch_plot(ref)
            except EpidBotError as error:
                logger.warning("Could not download plot %s: %s", plot_path(ref) or "plot", error)
                continue
            if plot is not None:
                plots[ref] = plot

        messages = render_answer(
            content=result.content,
            images=result.images,
            plots=plots,
            session_url=self._settings.session_url(result.session_id or 0),
            locale=self.locale,
            usage=result.usage,
            max_messages=self._settings.max_answer_messages,
        )
        publisher, self._publisher = self._publisher, None
        if publisher is not None:
            await publisher.stop()
        for message in messages:
            await self._poster.send(message.content, files=message.files)

    async def stopped(self, reason: StopReason, partial: str) -> None:
        await self._conclude(tr(self.locale, f"turn.{reason}"), partial)

    async def failed(self, error: Exception) -> None:
        logger.info("Turn failed: %s", error)
        await self._conclude(describe_error(error, self.locale))

    async def _conclude(self, text: str, partial: str = "") -> None:
        """Turn the status message into the outcome (or post it if there is none)."""
        embed = build_notice_embed(text, self.locale, partial=partial)
        publisher, self._publisher = self._publisher, None
        if publisher is not None:
            await publisher.finish(embed)
        else:
            await self._poster.send("", embed=embed)

    async def _settle_question(self, view: ClarificationView) -> None:
        """Show under the question how it was answered, with the controls disabled."""
        reply = view.outcome or ClarificationReply.skip()
        message, self._question_message = self._question_message, None
        if message is None:
            return
        embed = build_question_embed(view.question, self.locale)
        add_answered_field(embed, answers_to_text(reply, self.locale), self.locale)
        try:
            await self._poster.edit_message(message, embed=embed, view=view.disable())
        except discord.HTTPException as error:
            logger.debug("Could not settle the question message: %s", error)


__all__ = ["DiscordTurnSink"]
