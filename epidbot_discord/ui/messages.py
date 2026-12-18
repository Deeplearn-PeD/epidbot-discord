"""Small Discord-facing message builders shared by the sink and the cogs."""

import discord

from ..core.turn_runner import ClarificationQuestion
from ..i18n import tr
from ..render.answer import FilePayload
from ..render.markdown import split_message

ERROR_COLOR = discord.Colour.red()
NOTICE_COLOR = discord.Colour.orange()
QUESTION_COLOR = discord.Colour.gold()


def describe_error(error: Exception, locale: str | None) -> str:
    """Localized, user-facing text for any failure, keyed by the error's kind."""
    kind = getattr(error, "kind", "unknown")
    if kind == "quota":
        return tr(locale, "error.quota", reset_date=getattr(error, "reset_date", None) or "—")
    try:
        text = tr(locale, f"error.{kind}")
    except KeyError:
        text = tr(locale, "error.unknown")
    if kind == "turn_error":
        detail = str(error)[:300].replace("`", "'")
        text += f"\n`{detail}`"
    return text


def build_question_embed(question: ClarificationQuestion, locale: str | None) -> discord.Embed:
    embed = discord.Embed(title=tr(locale, "question.title"), color=QUESTION_COLOR)
    parts = []
    if question.context:
        parts.append(str(question.context))
    for index, item in enumerate(question.questions, start=1):
        text = str(item.get("question") or item.get("header") or "")
        if len(question.questions) > 1:
            text = f"**{index}. {item.get('header', '')}** — {text}"
        parts.append(text)
    embed.description = (
        "\n\n".join(part for part in parts if part)[:4096] or question.question[:4096]
    )
    return embed


def build_notice_embed(text: str, locale: str | None, *, partial: str = "") -> discord.Embed:
    """Outcome of a turn that did not produce an answer."""
    embed = discord.Embed(title=text[:256], color=NOTICE_COLOR)
    if partial.strip():
        embed.add_field(
            name=tr(locale, "turn.partial"),
            value=split_message(partial.strip(), 1000)[0][:1024],
            inline=False,
        )
    return embed


def add_answered_field(embed: discord.Embed, summary: str, locale: str | None) -> discord.Embed:
    embed.colour = discord.Colour.green()
    embed.add_field(name=tr(locale, "question.answered"), value=summary[:1024] or "—", inline=False)
    return embed


def build_transcript(
    messages: list[dict[str, object]], session_id: int, locale: str | None
) -> FilePayload:
    """A session's messages as a Markdown file."""
    lines = [f"# {tr(locale, 'history.title')} (session {session_id})", ""]
    for message in messages:
        role = "EpidBot" if message.get("role") == "assistant" else "User"
        text = str(message.get("text_content") or "").strip()
        if text:
            lines.append(f"**{role}:** {text}")
            lines.append("")
    if len(lines) == 2:
        lines.append(tr(locale, "history.empty"))
    name = f"epidbot-session-{session_id}.md"
    return FilePayload("\n".join(lines).encode(), name, "text/markdown; charset=utf-8")


__all__ = [
    "ERROR_COLOR",
    "build_transcript",
    "NOTICE_COLOR",
    "QUESTION_COLOR",
    "add_answered_field",
    "build_notice_embed",
    "build_question_embed",
    "describe_error",
]
