"""Local state (SQLite) and key encryption."""

import asyncio

import pytest
from cryptography.fernet import Fernet

from epidbot_discord.crypto import KeyCipher
from epidbot_discord.store import Database, Repository
from epidbot_discord.store.repository import CHANNEL, DM, THREAD, Account, ConversationKey


@pytest.fixture
async def repo(tmp_path):
    db = Database(tmp_path / "state.db")
    await db.open()
    try:
        yield Repository(db)
    finally:
        await db.close()


@pytest.fixture
def cipher() -> KeyCipher:
    return KeyCipher(Fernet.generate_key().decode())


# -- crypto -----------------------------------------------------------------


def test_cipher_round_trip_and_fresh_iv(cipher):
    token = cipher.encrypt("ek_secret")
    assert cipher.decrypt(token) == "ek_secret"
    assert cipher.encrypt("ek_secret") != token  # fresh IV every time
    assert b"ek_secret" not in token


def test_cipher_rejects_tampered_tokens(cipher):
    token = bytearray(cipher.encrypt("ek_secret"))
    token[10] ^= 0xFF
    with pytest.raises(ValueError, match="SECRET_KEY"):
        cipher.decrypt(bytes(token))


def test_cipher_rejects_wrong_key():
    token = KeyCipher(Fernet.generate_key().decode()).encrypt("ek_secret")
    with pytest.raises(ValueError):
        KeyCipher(Fernet.generate_key().decode()).decrypt(token)


# -- schema -----------------------------------------------------------------


async def test_open_creates_file_and_schema(tmp_path):
    db = Database(tmp_path / "nested" / "state.db")
    await db.open()
    rows = await db.fetch_all(
        "SELECT name FROM sqlite_master WHERE type = 'table' "
        "AND name NOT LIKE 'sqlite_%' ORDER BY name"
    )
    await db.close()
    assert [row[0] for row in rows] == [
        "accounts",
        "conversations",
        "inflight",
        "meta",
        "user_settings",
    ]
    assert (tmp_path / "nested" / "state.db").exists()


async def test_data_survives_reopen(tmp_path, repo):
    await repo.set_locale(1, "pt-BR")
    path = repo._db.path
    await repo._db.close()
    db = Database(path)
    await db.open()
    assert await Repository(db).get_locale(1) == "pt-BR"
    await db.close()


# -- accounts ---------------------------------------------------------------


async def test_account_round_trip(repo, cipher):
    token = cipher.encrypt("ek_abc")
    await repo.save_account(
        discord_user_id=10,
        epidbot_user_id=7,
        epidbot_username="alice",
        plan="pro",
        key_ciphertext=token,
    )
    account = await repo.get_account(10)
    assert isinstance(account, Account)
    assert account == Account(10, 7, "alice", "pro", token)
    assert cipher.decrypt(account.key_ciphertext) == "ek_abc"
    assert await repo.get_account(11) is None


async def test_relink_replaces_credentials(repo, cipher):
    await repo.save_account(
        discord_user_id=10,
        epidbot_user_id=7,
        epidbot_username="alice",
        plan="free",
        key_ciphertext=b"a",
    )
    await repo.save_account(
        discord_user_id=10,
        epidbot_user_id=9,
        epidbot_username="bob",
        plan="pro",
        key_ciphertext=b"b",
    )
    account = await repo.get_account(10)
    assert account is not None
    assert (account.epidbot_user_id, account.epidbot_username, account.plan) == (9, "bob", "pro")


async def test_delete_account(repo):
    assert not await repo.delete_account(10)
    await repo.save_account(
        discord_user_id=10, epidbot_user_id=7, epidbot_username="a", plan="", key_ciphertext=b"x"
    )
    assert await repo.delete_account(10)
    assert await repo.get_account(10) is None


# -- conversations ----------------------------------------------------------


async def test_conversation_binding_lifecycle(repo):
    key = ConversationKey(DM, scope_id=10, owner_id=10)
    assert await repo.get_conversation(key) is None
    await repo.bind_conversation(key, session_id=100, title="dengue RJ")
    conversation = await repo.get_conversation(key)
    assert conversation is not None
    assert (conversation.session_id, conversation.title) == (100, "dengue RJ")

    first = conversation.last_used_at
    await asyncio.sleep(0.01)
    await repo.touch_conversation(key)
    refreshed = await repo.get_conversation(key)
    assert refreshed is not None and refreshed.last_used_at > first

    await repo.bind_conversation(key, session_id=101, title="new")
    rebound = await repo.get_conversation(key)
    assert rebound is not None and rebound.session_id == 101

    assert await repo.unbind_conversation(key)
    assert not await repo.unbind_conversation(key)


async def test_conversations_are_scoped_per_owner(repo):
    await repo.bind_conversation(ConversationKey(CHANNEL, 5, owner_id=1), 1, "a")
    await repo.bind_conversation(ConversationKey(CHANNEL, 5, owner_id=2), 2, "b")
    one = await repo.get_conversation(ConversationKey(CHANNEL, 5, owner_id=1))
    two = await repo.get_conversation(ConversationKey(CHANNEL, 5, owner_id=2))
    assert (one.session_id, two.session_id) == (1, 2)  # type: ignore[union-attr]
    assert await repo.conversation_owners(THREAD, 5) == set()
    await repo.bind_conversation(ConversationKey(THREAD, 5, owner_id=1), 3, "t")
    assert await repo.conversation_owners(THREAD, 5) == {1}


# -- inflight ---------------------------------------------------------------


async def test_inflight_lifecycle(repo):
    key = ConversationKey(THREAD, 77, owner_id=3)
    inflight_id = await repo.add_inflight(
        account_id=3, session_id=55, key=key, channel_id=77, status_message_id=900, prompt="hi"
    )
    await repo.update_inflight(inflight_id, state="running", status_message_id=901)
    rows = await repo.list_inflight()
    assert len(rows) == 1
    row = rows[0]
    assert (row.id, row.account_id, row.session_id) == (inflight_id, 3, 55)
    assert (row.key, row.channel_id, row.status_message_id) == (key, 77, 901)
    assert (row.state, row.prompt) == ("running", "hi")

    await repo.clear_inflight(inflight_id)
    assert await repo.list_inflight() == []


async def test_update_inflight_rejects_unknown_columns(repo):
    with pytest.raises(ValueError):
        await repo.update_inflight(1, nonsense=1)
    with pytest.raises(ValueError):
        await repo.update_inflight(1, id=2)


# -- settings ---------------------------------------------------------------


async def test_locale_setting(repo):
    assert await repo.get_locale(5) is None
    await repo.set_locale(5, "pt-BR")
    assert await repo.get_locale(5) == "pt-BR"
    await repo.set_locale(5, "en")
    assert await repo.get_locale(5) == "en"


async def test_concurrent_writes_are_serialized(repo):
    await asyncio.gather(*(repo.set_locale(i, "en") for i in range(50)))
    rows = await repo._db.fetch_all("SELECT discord_user_id FROM user_settings")
    assert len(rows) == 50
