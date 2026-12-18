"""Typed access to the local state kept in SQLite."""

from dataclasses import dataclass
from time import time
from typing import Any

from .db import Database

#: Conversation kinds.
DM = "dm"
THREAD = "thread"
CHANNEL = "channel"
#: Slash-command answers only the asker can see; keyed per channel per user.
EPHEMERAL = "ephemeral"

_INFLIGHT_COLUMNS = frozenset(
    {"state", "status_message_id", "channel_id", "session_id", "account_id", "prompt"}
)


@dataclass(slots=True, frozen=True)
class Account:
    """A Discord user linked to an EpidBot account."""

    discord_user_id: int
    epidbot_user_id: int
    epidbot_username: str
    plan: str
    key_ciphertext: bytes


@dataclass(slots=True, frozen=True)
class ConversationKey:
    """Where a conversation lives; ``scope_id`` is the channel, thread or DM id."""

    kind: str
    scope_id: int
    owner_id: int


@dataclass(slots=True)
class Conversation:
    key: ConversationKey
    session_id: int
    title: str
    last_used_at: float


@dataclass(slots=True)
class InflightTurn:
    """A turn that was queued or running, kept so a restart can account for it."""

    id: int
    account_id: int
    session_id: int
    key: ConversationKey
    channel_id: int
    status_message_id: int | None
    prompt: str
    state: str
    created_at: float


class Repository:
    def __init__(self, db: Database) -> None:
        self._db = db

    # -- accounts -----------------------------------------------------------

    async def get_account(self, discord_user_id: int) -> Account | None:
        row = await self._db.fetch_one(
            """SELECT discord_user_id, epidbot_user_id, epidbot_username, plan, key_ciphertext
               FROM accounts WHERE discord_user_id = ?""",
            (discord_user_id,),
        )
        if row is None:
            return None
        return Account(*row)

    async def save_account(
        self,
        *,
        discord_user_id: int,
        epidbot_user_id: int,
        epidbot_username: str,
        plan: str,
        key_ciphertext: bytes,
    ) -> None:
        await self._db.execute(
            """INSERT INTO accounts
                   (discord_user_id, epidbot_user_id, epidbot_username, plan,
                    key_ciphertext, created_at, last_used_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(discord_user_id) DO UPDATE SET
                   epidbot_user_id = excluded.epidbot_user_id,
                   epidbot_username = excluded.epidbot_username,
                   plan = excluded.plan,
                   key_ciphertext = excluded.key_ciphertext,
                   last_used_at = excluded.last_used_at""",
            (
                discord_user_id,
                epidbot_user_id,
                epidbot_username,
                plan,
                key_ciphertext,
                time(),
                time(),
            ),
        )

    async def delete_account(self, discord_user_id: int) -> bool:
        return (
            await self._db.execute(
                "DELETE FROM accounts WHERE discord_user_id = ?", (discord_user_id,)
            )
            > 0
        )

    async def touch_account(self, discord_user_id: int) -> None:
        await self._db.execute(
            "UPDATE accounts SET last_used_at = ? WHERE discord_user_id = ?",
            (time(), discord_user_id),
        )

    # -- conversations ------------------------------------------------------

    async def get_conversation(self, key: ConversationKey) -> Conversation | None:
        row = await self._db.fetch_one(
            """SELECT session_id, title, last_used_at FROM conversations
               WHERE kind = ? AND scope_id = ? AND owner_id = ?""",
            (key.kind, key.scope_id, key.owner_id),
        )
        if row is None:
            return None
        return Conversation(key=key, session_id=row[0], title=row[1], last_used_at=row[2])

    async def bind_conversation(self, key: ConversationKey, session_id: int, title: str) -> None:
        now = time()
        await self._db.execute(
            """INSERT INTO conversations
                   (kind, scope_id, owner_id, session_id, title, created_at, last_used_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(kind, scope_id, owner_id) DO UPDATE SET
                   session_id = excluded.session_id,
                   title = excluded.title,
                   last_used_at = excluded.last_used_at""",
            (key.kind, key.scope_id, key.owner_id, session_id, title, now, now),
        )

    async def touch_conversation(self, key: ConversationKey) -> None:
        await self._db.execute(
            """UPDATE conversations SET last_used_at = ?
               WHERE kind = ? AND scope_id = ? AND owner_id = ?""",
            (time(), key.kind, key.scope_id, key.owner_id),
        )

    async def unbind_conversation(self, key: ConversationKey) -> bool:
        return (
            await self._db.execute(
                "DELETE FROM conversations WHERE kind = ? AND scope_id = ? AND owner_id = ?",
                (key.kind, key.scope_id, key.owner_id),
            )
            > 0
        )

    async def conversation_owners(self, kind: str, scope_id: int) -> set[int]:
        """Users with a conversation bound to this scope (e.g. a bot thread)."""
        rows = await self._db.fetch_all(
            "SELECT DISTINCT owner_id FROM conversations WHERE kind = ? AND scope_id = ?",
            (kind, scope_id),
        )
        return {int(row[0]) for row in rows}

    # -- inflight turns -----------------------------------------------------

    async def add_inflight(
        self,
        *,
        account_id: int,
        session_id: int,
        key: ConversationKey,
        channel_id: int,
        status_message_id: int | None,
        prompt: str,
        state: str = "queued",
    ) -> int:
        async with self._db.unit() as conn:
            cur = await conn.execute(
                """INSERT INTO inflight
                       (account_id, session_id, kind, scope_id, owner_id, channel_id,
                        status_message_id, prompt, state, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    account_id,
                    session_id,
                    key.kind,
                    key.scope_id,
                    key.owner_id,
                    channel_id,
                    status_message_id,
                    prompt,
                    state,
                    time(),
                ),
            )
            return int(cur.lastrowid or 0)

    async def update_inflight(self, inflight_id: int, **changes: Any) -> None:
        if not changes:
            return
        unknown = set(changes) - _INFLIGHT_COLUMNS
        if unknown:
            raise ValueError(f"Cannot update inflight columns: {sorted(unknown)}")
        assignments = ", ".join(f"{name} = ?" for name in changes)
        await self._db.execute(
            f"UPDATE inflight SET {assignments} WHERE id = ?",
            (*changes.values(), inflight_id),
        )

    async def clear_inflight(self, inflight_id: int) -> None:
        await self._db.execute("DELETE FROM inflight WHERE id = ?", (inflight_id,))

    async def list_inflight(self) -> list[InflightTurn]:
        rows = await self._db.fetch_all(
            """SELECT id, account_id, session_id, kind, scope_id, owner_id, channel_id,
                      status_message_id, prompt, state, created_at
               FROM inflight ORDER BY id"""
        )
        return [
            InflightTurn(
                id=row[0],
                account_id=row[1],
                session_id=row[2],
                key=ConversationKey(kind=row[3], scope_id=row[4], owner_id=row[5]),
                channel_id=row[6],
                status_message_id=row[7],
                prompt=row[8],
                state=row[9],
                created_at=row[10],
            )
            for row in rows
        ]

    # -- settings -----------------------------------------------------------

    async def get_locale(self, discord_user_id: int) -> str | None:
        row = await self._db.fetch_one(
            "SELECT locale FROM user_settings WHERE discord_user_id = ?",
            (discord_user_id,),
        )
        return row[0] if row is not None else None

    async def set_locale(self, discord_user_id: int, locale: str | None) -> None:
        await self._db.execute(
            """INSERT INTO user_settings (discord_user_id, locale) VALUES (?, ?)
               ON CONFLICT(discord_user_id) DO UPDATE SET locale = excluded.locale""",
            (discord_user_id, locale),
        )


__all__ = [
    "CHANNEL",
    "DM",
    "EPHEMERAL",
    "THREAD",
    "Account",
    "Conversation",
    "ConversationKey",
    "InflightTurn",
    "Repository",
]
