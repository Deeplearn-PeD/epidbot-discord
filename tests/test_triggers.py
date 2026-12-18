"""Deciding which Discord messages are questions for EpidBot."""

from types import SimpleNamespace

import discord

from epidbot_discord.core.triggers import DM, MENTION, THREAD, classify_message, strip_bot_mentions

BOT = 99


def attachment(content_type="image/png", size=100, filename="a.png"):
    return SimpleNamespace(content_type=content_type, size=size, filename=filename)


def message(
    *,
    content,
    guild=None,
    channel=None,
    mentions=(),
    reference=None,
    attachments=(),
    author_bot=False,
):
    return SimpleNamespace(
        content=content,
        guild=guild,
        channel=channel or SimpleNamespace(id=5),
        mentions=list(mentions),
        reference=reference,
        attachments=list(attachments),
        author=SimpleNamespace(bot=author_bot, id=1),
        webhook_id=None,
    )


def test_every_dm_message_is_a_trigger():
    trigger = classify_message(
        message(content=" dengue in RJ "), bot_user_id=BOT, thread_is_managed=False
    )
    assert trigger.kind == DM and trigger.prompt == "dengue in RJ"
    assert trigger.images == () and trigger.skipped == 0


def test_plain_guild_message_is_not_a_trigger():
    guild = SimpleNamespace(id=1)
    assert (
        classify_message(
            message(content="hello", guild=guild), bot_user_id=BOT, thread_is_managed=False
        )
        is None
    )


def test_mention_strips_the_bot_from_the_prompt():
    trigger = classify_message(
        message(
            content=f"<@{BOT}>  how many   cases? ",
            guild=SimpleNamespace(id=1),
            mentions=[SimpleNamespace(id=BOT)],
        ),
        bot_user_id=BOT,
        thread_is_managed=False,
    )
    assert trigger.kind == MENTION and trigger.prompt == "how many cases?"


def test_reply_to_the_bot_is_a_trigger():
    reference = SimpleNamespace(
        resolved=SimpleNamespace(author=SimpleNamespace(id=BOT)), message_id=None
    )
    trigger = classify_message(
        message(content="and in SP?", guild=SimpleNamespace(id=1), reference=reference),
        bot_user_id=BOT,
        thread_is_managed=False,
    )
    assert trigger.kind == MENTION and trigger.prompt == "and in SP?"


def test_reply_to_someone_else_is_not_a_trigger():
    reference = SimpleNamespace(
        resolved=SimpleNamespace(author=SimpleNamespace(id=2)), message_id=None
    )
    assert (
        classify_message(
            message(content="hi", guild=SimpleNamespace(id=1), reference=reference),
            bot_user_id=BOT,
            thread_is_managed=False,
        )
        is None
    )


def test_empty_mention_is_a_trigger_with_an_empty_prompt():
    trigger = classify_message(
        message(
            content=f"<@{BOT}>", guild=SimpleNamespace(id=1), mentions=[SimpleNamespace(id=BOT)]
        ),
        bot_user_id=BOT,
        thread_is_managed=False,
    )
    assert trigger is not None and trigger.prompt == "" and trigger.images == ()


def test_thread_replies_continue_only_a_bot_thread(monkeypatch):
    class FakeThread:
        pass

    monkeypatch.setattr(discord, "Thread", FakeThread)
    thread = FakeThread()
    guild = SimpleNamespace(id=1)

    managed = classify_message(
        message(content="next step", guild=guild, channel=thread),
        bot_user_id=BOT,
        thread_is_managed=True,
    )
    assert managed is not None and managed.kind == THREAD

    unmanaged = classify_message(
        message(content="next step", guild=guild, channel=thread),
        bot_user_id=BOT,
        thread_is_managed=False,
    )
    assert unmanaged is None  # other people's threads need a mention

    unreadable = classify_message(
        message(content="", guild=guild, channel=thread), bot_user_id=BOT, thread_is_managed=True
    )
    assert unreadable is None  # no Message Content intent


def test_attachments_are_split_into_images_and_skipped():
    good = attachment()
    too_big = attachment(size=11 * 1024 * 1024)
    csv = attachment("text/csv")
    trigger = classify_message(
        message(content="x", attachments=[good, too_big, csv]),
        bot_user_id=BOT,
        thread_is_managed=False,
    )
    assert trigger.images == (good,) and trigger.skipped == 2


def test_strip_bot_mentions():
    assert strip_bot_mentions(f"<@!{BOT}> a  <@{BOT}> b", BOT) == "a b"
    assert strip_bot_mentions(f"<@{BOT}>", BOT) == ""
