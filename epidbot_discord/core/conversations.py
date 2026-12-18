"""Binding Discord conversations to EpidBot sessions.

A *conversation* is a DM with one user, a bot-opened thread, a channel for
one user, or one user's ephemeral command responses. Each maps to exactly one
EpidBot session, so follow-up messages keep their context. Sessions created
here are named ``[Discord] <title>`` so they are recognisable in the web UI.
"""

import logging
import re
from time import time

from ..config import Settings
from ..epidbot import SESSION_PREFIX, EpidBotClient
from ..store import Repository
from ..store.repository import ConversationKey

logger = logging.getLogger(__name__)

#: Characters of the first prompt kept as the session title.
TITLE_CHARS = 50


def session_title(prompt: str) -> str:
    """First line of a prompt, on one line, cut to :data:`TITLE_CHARS`."""
    line = re.sub(r"\s+", " ", prompt.strip().split("\n", 1)[0]).strip()
    if len(line) > TITLE_CHARS:
        line = line[: TITLE_CHARS - 1].rstrip() + "…"
    return line or "New conversation"


class ConversationManager:
    def __init__(self, repo: Repository, settings: Settings) -> None:
        self._repo = repo
        self._idle_s = settings.session_idle_hours * 3600

    async def session_for(
        self, key: ConversationKey, client: EpidBotClient, first_prompt: str
    ) -> int:
        """The session bound to ``key``, creating one if there is none (or it went idle)."""
        conversation = await self._repo.get_conversation(key)
        now = time()
        fresh = conversation is not None and (
            self._idle_s <= 0 or now - conversation.last_used_at <= self._idle_s
        )
        if fresh:
            await self._repo.touch_conversation(key)
            return conversation.session_id  # type: ignore[union-attr]

        title = session_title(first_prompt)
        session_id = await client.create_session(f"{SESSION_PREFIX} {title}")
        await self._repo.bind_conversation(key, session_id, title)
        logger.info(
            "Conversation %s/%s/%s -> new EpidBot session %s",
            key.kind,
            key.scope_id,
            key.owner_id,
            session_id,
        )
        return session_id

    async def current_session(self, key: ConversationKey) -> int | None:
        conversation = await self._repo.get_conversation(key)
        return conversation.session_id if conversation is not None else None

    async def reset(self, key: ConversationKey) -> bool:
        """Forget the binding; the next message starts a fresh session."""
        return await self._repo.unbind_conversation(key)


__all__ = ["TITLE_CHARS", "ConversationManager", "session_title"]
