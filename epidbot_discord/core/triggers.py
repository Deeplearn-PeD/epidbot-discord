"""Deciding which Discord messages start (or continue) a turn.

A *trigger* is a message the bot should treat as a question:

* any message in a DM with the bot;
* any readable message inside a thread the bot opened for that user;
* a message that @mentions the bot, or replies to one of its messages.

DMs and mentions do not need the Message Content intent; thread replies do.
"""

import re
from dataclasses import dataclass
from typing import Any

import discord

from ..epidbot.client import IMAGE_EXTENSIONS, MAX_IMAGE_BYTES

DM = "dm"
THREAD = "thread"
MENTION = "mention"


@dataclass(frozen=True, slots=True)
class Trigger:
    kind: str
    prompt: str
    #: Image attachments EpidBot can look at.
    images: tuple[Any, ...]
    #: Attachments that were not images within the size limit.
    skipped: int


def classify_message(
    message: discord.Message, *, bot_user_id: int, thread_is_managed: bool
) -> Trigger | None:
    """Why this message is a trigger, or ``None`` if it is not one."""
    content = (message.content or "").strip()
    images, skipped = split_attachments(getattr(message, "attachments", ()))

    if message.guild is None:
        return Trigger(DM, content, images, skipped)

    channel = message.channel
    if isinstance(channel, discord.Thread) and thread_is_managed:
        if not content and not images:
            return None  # empty, or unreadable without the Message Content intent
        return Trigger(THREAD, content, images, skipped)

    if any(user.id == bot_user_id for user in message.mentions):
        return Trigger(MENTION, strip_bot_mentions(content, bot_user_id), images, skipped)

    reference = message.reference
    resolved = getattr(reference, "resolved", None)
    author = getattr(resolved, "author", None)  # absent for a deleted message
    if author is not None and author.id == bot_user_id:
        return Trigger(MENTION, content, images, skipped)
    return None


def split_attachments(attachments: Any) -> tuple[tuple[Any, ...], int]:
    """Separate usable image attachments from the ones that must be skipped."""
    images = []
    skipped = 0
    for attachment in attachments:
        content_type = (attachment.content_type or "").split(";")[0].strip().lower()
        if content_type in IMAGE_EXTENSIONS and attachment.size <= MAX_IMAGE_BYTES:
            images.append(attachment)
        else:
            skipped += 1
    return tuple(images), skipped


def strip_bot_mentions(content: str, bot_user_id: int) -> str:
    without = re.sub(rf"<@!?{bot_user_id}>", "", content)
    return re.sub(r"\s+", " ", without).strip()


__all__ = [
    "DM",
    "MENTION",
    "THREAD",
    "Trigger",
    "classify_message",
    "split_attachments",
    "strip_bot_mentions",
]
