"""SQLite-backed local state.

Four small tables, all keyed by Discord snowflakes:

``accounts``        linked EpidBot credentials (encrypted)
``conversations``   Discord conversation -> EpidBot session binding
``inflight``        turns that were queued or running when the bot stopped
``user_settings``   per-user preferences (answer locale)

Access goes through :class:`Database`, which serializes statements with a
lock: aiosqlite runs each call on its own thread, so multi-statement
operations would otherwise interleave.
"""

import asyncio
import sqlite3
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import aiosqlite

SCHEMA_VERSION = 1

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS accounts (
    discord_user_id INTEGER PRIMARY KEY,
    epidbot_user_id INTEGER NOT NULL,
    epidbot_username TEXT NOT NULL DEFAULT '',
    plan TEXT NOT NULL DEFAULT '',
    key_ciphertext BLOB NOT NULL,
    created_at REAL NOT NULL,
    last_used_at REAL
);
CREATE TABLE IF NOT EXISTS conversations (
    kind TEXT NOT NULL,
    scope_id INTEGER NOT NULL,
    owner_id INTEGER NOT NULL,
    session_id INTEGER NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    last_used_at REAL NOT NULL,
    PRIMARY KEY (kind, scope_id, owner_id)
);
CREATE TABLE IF NOT EXISTS inflight (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL,
    session_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    scope_id INTEGER NOT NULL,
    owner_id INTEGER NOT NULL,
    channel_id INTEGER NOT NULL,
    status_message_id INTEGER,
    prompt TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS user_settings (
    discord_user_id INTEGER PRIMARY KEY,
    locale TEXT
);
"""


class Database:
    """One connection to the state file, with a lock around every unit of work."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self._conn: aiosqlite.Connection | None = None
        self.lock = asyncio.Lock()

    @property
    def connection(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database is not open; call open() first")
        return self._conn

    async def open(self) -> None:
        """Create the file (and parent directory) if needed and apply the schema."""
        if self._conn is not None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = await aiosqlite.connect(self.path)
        await conn.execute("PRAGMA journal_mode=WAL")
        await conn.execute("PRAGMA foreign_keys=ON")
        await conn.executescript(_SCHEMA)
        await conn.execute(
            "INSERT OR IGNORE INTO meta (key, value) VALUES ('schema_version', ?)",
            (str(SCHEMA_VERSION),),
        )
        await conn.commit()
        self._conn = conn

    async def close(self) -> None:
        conn, self._conn = self._conn, None
        if conn is not None:
            await conn.close()

    @asynccontextmanager
    async def unit(self) -> AsyncGenerator[aiosqlite.Connection]:
        """Run statements atomically and in isolation, committing on success."""
        async with self.lock:
            conn = self.connection
            try:
                yield conn
            except BaseException:
                await conn.rollback()
                raise
            else:
                await conn.commit()

    async def fetch_one(self, sql: str, params: tuple[Any, ...] = ()) -> sqlite3.Row | None:
        """The first matching row (indexable by position and by column name)."""
        async with self.lock, self.connection.execute(sql, params) as cur:
            return await cur.fetchone()

    async def fetch_all(self, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        async with self.lock, self.connection.execute(sql, params) as cur:
            return list(await cur.fetchall())

    async def execute(self, sql: str, params: tuple[Any, ...] = ()) -> int:
        """Run one statement and commit; returns the affected rowcount."""
        async with self.lock:
            cur = await self.connection.execute(sql, params)
            await self.connection.commit()
            return cur.rowcount


__all__ = ["SCHEMA_VERSION", "Database"]
