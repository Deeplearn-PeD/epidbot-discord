"""Controls for answering an EpidBot clarifying question.

One message holds a select menu per question that has options, then a row
with two buttons: "Type an answer" (a form with one field per question) and
"Use defaults". Only the person who asked may use them. The view resolves a
future with the reply; how long to wait is decided by whoever awaits it.
"""

from __future__ import annotations

import asyncio
from typing import Any, Self

import discord

from ..core.turn_runner import ClarificationQuestion, ClarificationReply
from ..i18n import tr

#: Discord allows five rows of components per message and as many modal fields.
MAX_ROWS = 5


def answers_to_text(reply: ClarificationReply, locale: str | None) -> str:
    """One-line summary of a reply, shown under the answered question."""
    if reply.skipped:
        return tr(locale, "question.skipped")
    if reply.text is not None:
        return reply.text
    parts: list[str] = []
    for answer in reply.answers or []:
        values = [str(value) for value in answer.get("values") or []]
        custom = str(answer.get("custom") or "").strip()
        parts.append(" / ".join(part for part in [*values, custom] if part))
    return " · ".join(part for part in parts if part)


class ClarificationView(discord.ui.View):
    def __init__(
        self, question: ClarificationQuestion, *, owner_id: int, locale: str | None
    ) -> None:
        super().__init__(timeout=None)  # the sink decides when waiting is over
        self.question = question
        self.outcome: ClarificationReply | None = None
        self._owner_id = owner_id
        self._locale = locale
        self.future: asyncio.Future[ClarificationReply] = asyncio.get_running_loop().create_future()

        with_options = [item for item in question.questions if item.get("options")]
        for row, item in enumerate(with_options[: MAX_ROWS - 1]):
            self.add_item(QuestionSelect(item, row=row))
        if question.questions:
            row = min(len(with_options), MAX_ROWS - 1)
            if question.allow_free_text:
                self.add_item(_Button("type", tr(locale, "question.type_answer"), "📝", row=row))
            self.add_item(_Button("defaults", tr(locale, "question.use_defaults"), "⏭️", row=row))

    @property
    def locale(self) -> str | None:
        return self._locale

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self._owner_id:
            await interaction.response.send_message(
                tr(self._locale, "question.only_owner", owner=f"<@{self._owner_id}>"),
                ephemeral=True,
            )
            return False
        return True

    def resolve(self, reply: ClarificationReply) -> bool:
        """Record the reply; False if the question was already answered."""
        if self.future.done():
            return False
        self.outcome = reply
        self.future.set_result(reply)
        return True

    def disable(self) -> Self:
        for child in self.children:
            if isinstance(child, discord.ui.Select | discord.ui.Button):
                child.disabled = True
        return self


async def _accept(
    interaction: discord.Interaction, view: ClarificationView, reply: ClarificationReply
) -> None:
    """Record the reply and acknowledge it; the sink then updates the message."""
    if view.resolve(reply):
        await interaction.response.defer()
    else:
        await interaction.response.send_message(
            tr(view.locale, "question.already_answered"), ephemeral=True
        )


class QuestionSelect(discord.ui.Select["ClarificationView"]):
    def __init__(self, question: dict[str, Any], *, row: int) -> None:
        options = [
            discord.SelectOption(
                label=str(option.get("label") or "")[:100],
                description=(str(option.get("description") or "")[:100]) or None,
                value=str(option.get("label") or "")[:100],
            )
            for option in question.get("options") or []
        ][:25]
        multiple = bool(question.get("multiple"))
        super().__init__(
            placeholder=str(question.get("question") or question.get("header") or "…")[:100],
            min_values=1,
            max_values=len(options) if multiple else 1,
            options=options,
            row=row,
        )
        self.header = str(question.get("header") or "")

    async def callback(self, interaction: discord.Interaction) -> None:
        view = self.view
        if view is None:
            return
        await _accept(
            interaction,
            view,
            ClarificationReply(
                answers=[{"header": self.header, "values": list(self.values), "custom": ""}]
            ),
        )


class _Button(discord.ui.Button["ClarificationView"]):
    def __init__(self, action: str, label: str, emoji: str, *, row: int) -> None:
        super().__init__(
            label=label[:80], emoji=emoji, style=discord.ButtonStyle.secondary, row=row
        )
        self.action = action

    async def callback(self, interaction: discord.Interaction) -> None:
        view = self.view
        if view is None:
            return
        if self.action == "type":
            await interaction.response.send_modal(ClarificationModal(view))
        else:
            await _accept(interaction, view, ClarificationReply.skip())


class ClarificationModal(discord.ui.Modal):
    """A free-text answer with one field per question."""

    def __init__(self, view: ClarificationView) -> None:
        super().__init__(title=tr(view.locale, "question.modal_title"))
        self._view = view
        for item in view.question.questions[:MAX_ROWS]:
            self.add_item(
                discord.ui.Label(
                    text=str(item.get("header") or "…")[:45],
                    component=discord.ui.TextInput(
                        placeholder=str(item.get("question") or "")[:100],
                        style=discord.TextStyle.paragraph,
                        max_length=1000,
                        required=False,
                    ),
                )
            )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        fields = [
            label.component
            for label in self.children
            if isinstance(label, discord.ui.Label)
            and isinstance(label.component, discord.ui.TextInput)
        ]
        questions = self._view.question.questions[: len(fields)]
        answers: list[dict[str, Any]] = [
            {"header": str(item.get("header") or ""), "values": [], "custom": field.value}
            for item, field in zip(questions, fields, strict=True)
        ]
        if not any(str(answer["custom"]).strip() for answer in answers):
            await interaction.response.send_message(
                tr(self._view.locale, "question.empty"), ephemeral=True
            )
            return
        await _accept(interaction, self._view, ClarificationReply(answers=answers))


__all__ = ["ClarificationModal", "ClarificationView", "answers_to_text"]
