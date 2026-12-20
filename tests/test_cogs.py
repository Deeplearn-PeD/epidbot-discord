"""The chat listener and the slash commands, driven without a gateway."""

import asyncio
from types import SimpleNamespace

import discord
import pytest
from discord import app_commands
from doubles import (
    FakeAttachment,
    FakeDM,
    FakeInteraction,
    FakeTextChannel,
    FakeThread,
    until,
    user,
)
from fake_epidbot import asking_script

from epidbot_discord.cogs.chat import ChatCog
from epidbot_discord.cogs.commands import AskModal, CommandsCog
from epidbot_discord.cogs.events import EventsCog
from epidbot_discord.cogs.support import conversation_key, thread_name
from epidbot_discord.epidbot import SESSION_PREFIX
from epidbot_discord.store.repository import CHANNEL, DM, THREAD, ConversationKey
from epidbot_discord.ui import LinkModal

BOT = 99
NOT_LINKED_CONVERSATION = (
    "This conversation isn't connected to EpidBot yet. Use `/epidbot link` to connect your account."
)
API_ACCESS = (
    "API access is not enabled for your EpidBot account. Ask an EpidBot admin to enable it."
)
THREAD_OWNER_NOTICE = "This conversation belongs to <@1>. Use `/epidbot ask` to start your own."
NOT_LINKED = "This Discord account isn't connected to EpidBot yet."


@pytest.fixture
async def services(services):
    """The shared services, without the pause between turns of one user."""
    services.settings.user_cooldown_s = 0.0
    return services


def bot_for(services, *, allowed=lambda guild: True) -> SimpleNamespace:
    """Just enough of EpidBotBot for the cogs."""
    return SimpleNamespace(
        services=services,
        settings=services.settings,
        user=SimpleNamespace(id=BOT),
        guild_allowed=allowed,
    )


def guild() -> SimpleNamespace:
    return SimpleNamespace(id=1, me=SimpleNamespace(id=BOT), preferred_locale="en-US")


def interaction(
    channel=None, *, user_id: int = 1, locale: str = "en-US", guild=None
) -> FakeInteraction:
    return FakeInteraction(
        user_id=user_id, channel=channel or FakeDM(7), locale=locale, guild=guild
    )


class Incoming:
    """A message as the chat listener receives it."""

    def __init__(
        self,
        content: str,
        *,
        channel,
        user_id: int = 1,
        guild=None,
        mentions=(),
        attachments=(),
        author_bot: bool = False,
        webhook_id: int | None = None,
    ) -> None:
        self.id = 1000 + len(attachments)
        self.content = content
        self.channel = channel
        self.guild = guild
        self.mentions = [SimpleNamespace(id=who) for who in mentions]
        self.attachments = list(attachments)
        self.reference = None
        self.webhook_id = webhook_id
        self.author = user(user_id)
        self.author.bot = author_bot
        self.thread: FakeThread | None = None

    async def create_thread(self, *, name: str, auto_archive_duration: int) -> FakeThread:
        self.thread = FakeThread()
        self.thread.name = name
        return self.thread


async def run(command: app_commands.Command, actor: FakeInteraction, **params: object) -> None:
    """Invoke a slash command the way the command tree does."""
    await command._do_call(actor, params)  # type: ignore[arg-type]


def starts(fake) -> list[dict]:
    """The ``start`` frames sent to EpidBot."""
    return [frame["payload"] for frame in fake.ws_inbox if frame["type"] == "start"]


def text_posted(channel) -> str:
    """Everything visible posted in a channel, concatenated."""
    return "\n".join(sent["content"] or "" for sent in channel.sent)


def typed(modal: discord.ui.Modal, text: str) -> None:
    """Fill the modal's only text field as Discord does on submit."""
    label = modal.children[0]
    label.component._value = text  # type: ignore[union-attr]


# -- where a conversation lives -----------------------------------------------


def test_conversation_keys_follow_the_kind_of_channel():
    me = 7
    assert conversation_key(FakeDM(1), me) == ConversationKey(DM, 1, me)
    assert conversation_key(FakeThread(2), me) == ConversationKey(THREAD, 2, me)
    assert conversation_key(FakeTextChannel(3), me) == ConversationKey(CHANNEL, 3, me)


def test_thread_names_are_short_and_single_line():
    assert thread_name("dengue in RJ\nfor 2026") == "dengue in RJ"
    assert len(thread_name("x" * 300)) == 50


# -- the chat listener --------------------------------------------------------


async def test_dm_message_starts_a_turn_that_answers_in_the_dm(services, fake):
    await services.accounts.link(1, fake.key)
    dm = FakeDM(100)

    await ChatCog(bot_for(services)).on_message(Incoming("dengue in RJ", channel=dm))
    assert await until(lambda: any(dm.texts))

    assert "Dengue cases are **rising**." in text_posted(dm)
    assert starts(fake) == [{"message": "dengue in RJ", "session_id": 1, "locale": "en"}]
    assert fake.sessions[1]["name"] == f"{SESSION_PREFIX} dengue in RJ"
    assert await services.conversations.current_session(ConversationKey(DM, 100, 1)) == 1


async def test_unlinked_dm_is_told_how_to_link(services, fake):
    dm = FakeDM(100)
    await ChatCog(bot_for(services)).on_message(Incoming("hi", channel=dm))
    assert dm.texts == [NOT_LINKED_CONVERSATION]
    assert fake.ws_inbox == []


async def test_unlinked_mention_is_told_how_to_link(services, fake):
    channel = FakeTextChannel(5)
    channel.guild = guild()
    await ChatCog(bot_for(services)).on_message(
        Incoming(f"<@{BOT}> hi", channel=channel, guild=channel.guild, mentions=[BOT])
    )
    assert channel.texts == [f"<@1> {NOT_LINKED_CONVERSATION}"]


async def test_mention_in_a_server_opens_a_thread_for_the_question(services, fake):
    await services.accounts.link(1, fake.key)
    channel = FakeTextChannel(5)
    channel.guild = guild()
    message = Incoming(
        f"<@{BOT}> dengue in SP", channel=channel, guild=channel.guild, mentions=[BOT]
    )

    await ChatCog(bot_for(services)).on_message(message)
    thread = message.thread
    assert thread is not None and thread.name == "dengue in SP"
    assert await until(lambda: any(thread.texts))
    assert channel.sent == []  # the answer stays in the thread
    assert "Dengue cases are **rising**." in text_posted(thread)
    assert await services.conversations.current_session(ConversationKey(THREAD, thread.id, 1)) == 1
    assert starts(fake)[0]["message"] == "dengue in SP"


async def test_thread_owner_continues_by_typing_and_others_are_shown_how_to_ask(services, fake):
    await services.accounts.link(1, fake.key)
    cog = ChatCog(bot_for(services))
    channel = FakeTextChannel(5)
    channel.guild = guild()
    opener = Incoming(
        f"<@{BOT}> dengue in SP", channel=channel, guild=channel.guild, mentions=[BOT]
    )
    await cog.on_message(opener)
    thread = opener.thread
    assert thread is not None
    assert await until(lambda: any(thread.texts))

    await cog.on_message(Incoming("and in RJ?", channel=thread, guild=channel.guild))
    assert await until(
        lambda: len(starts(fake)) == 2 and len([text for text in thread.texts if text]) == 2
    )
    assert starts(fake)[1]["session_id"] == 1  # same EpidBot session: the context is kept

    sent = len(fake.ws_inbox)
    await cog.on_message(Incoming("what about me?", channel=thread, guild=channel.guild, user_id=2))
    assert thread.sent[-1]["content"] == THREAD_OWNER_NOTICE
    assert thread.sent[-1]["reference"].author.id == 2
    assert len(fake.ws_inbox) == sent  # no turn for somebody else's conversation


async def test_mention_without_a_question_is_prompted(services, fake):
    await services.accounts.link(1, fake.key)
    cog = ChatCog(bot_for(services))
    channel = FakeTextChannel(5)
    channel.guild = guild()
    empty = Incoming(f"<@{BOT}>", channel=channel, guild=channel.guild, mentions=[BOT])

    await cog.on_message(empty)
    assert channel.texts == ["Add a question after the mention — or attach an image."]
    assert channel.created_threads == [] and fake.ws_inbox == []

    await cog.on_message(
        Incoming(
            f"<@{BOT}>",
            channel=channel,
            guild=channel.guild,
            mentions=[BOT],
            attachments=[FakeAttachment()],
        )
    )
    assert await until(lambda: bool(starts(fake)))
    assert starts(fake)[0]["message"] == ""  # an image alone is a question
    assert starts(fake)[0]["images"] == ["/plots/attachments/att_1.png"]


async def test_answers_stay_inline_when_a_thread_cannot_be_opened(services, fake):
    await services.accounts.link(1, fake.key)
    cog = ChatCog(bot_for(services))

    no_permission = FakeTextChannel(5, can_create_threads=False)
    no_permission.guild = guild()
    await cog.on_message(
        Incoming(
            f"<@{BOT}> dengue in SP",
            channel=no_permission,
            guild=no_permission.guild,
            mentions=[BOT],
        )
    )
    assert await until(lambda: "Dengue cases are **rising**." in text_posted(no_permission))
    assert no_permission.created_threads == []
    assert await services.conversations.current_session(ConversationKey(CHANNEL, 5, 1)) == 1

    services.settings.thread_mode = "inline"
    inline = FakeTextChannel(6)
    inline.guild = guild()
    await cog.on_message(
        Incoming(f"<@{BOT}> dengue in RJ", channel=inline, guild=inline.guild, mentions=[BOT])
    )
    assert await until(lambda: "Dengue cases are **rising**." in text_posted(inline))
    assert inline.created_threads == []
    assert await services.conversations.current_session(ConversationKey(CHANNEL, 6, 1)) == 2


async def test_failed_thread_creation_falls_back_to_the_channel(services, fake):
    await services.accounts.link(1, fake.key)
    channel = FakeTextChannel(5)
    channel.guild = guild()
    message = Incoming(
        f"<@{BOT}> dengue in SP", channel=channel, guild=channel.guild, mentions=[BOT]
    )

    class Refused(discord.HTTPException):
        def __init__(self) -> None:
            Exception.__init__(self, "Thread creation failed")

    async def refused(**kwargs: object) -> FakeThread:
        raise Refused()

    message.create_thread = refused  # type: ignore[method-assign]
    await ChatCog(bot_for(services)).on_message(message)
    assert await until(lambda: "Dengue cases are **rising**." in text_posted(channel))


async def test_bots_webhooks_and_other_servers_are_ignored(services):
    cog = ChatCog(bot_for(services, allowed=lambda g: g is not None and g.id == 2))
    dm = FakeDM(100)
    await cog.on_message(Incoming("hi", channel=dm, author_bot=True))
    await cog.on_message(Incoming("hi", channel=dm, webhook_id=7))
    assert dm.sent == []

    channel = FakeTextChannel(5)
    channel.guild = guild()
    await cog.on_message(
        Incoming(f"<@{BOT}> hi", channel=channel, guild=channel.guild, mentions=[BOT])
    )
    assert channel.sent == [] and channel.created_threads == []


async def test_typed_reply_answers_a_pending_question(services, fake):
    await services.accounts.link(1, fake.key)
    seen: list = []
    fake.on_turn = asking_script(seen)
    cog = ChatCog(bot_for(services))
    dm = FakeDM(100)
    await cog.on_message(Incoming("cases please", channel=dm))
    assert await until(lambda: dm.with_view() is not None)

    await cog.on_message(Incoming("RJ", channel=dm))
    assert await until(lambda: bool(seen))
    assert seen == [{"session_id": 1, "response": "RJ"}]
    assert await until(lambda: "done" in text_posted(dm))
    assert len(starts(fake)) == 1  # the reply was the answer, not a new question


async def test_one_user_cannot_flood_epidbot(services, fake):
    services.settings.user_cooldown_s = 60.0
    await services.accounts.link(1, fake.key)
    cog = ChatCog(bot_for(services))
    dm = FakeDM(100)
    await cog.on_message(Incoming("first", channel=dm))
    await cog.on_message(Incoming("second", channel=dm))
    assert await until(lambda: bool(starts(fake)))
    await asyncio.sleep(0.05)  # time for a second turn to show up, if it were going to
    assert [start["message"] for start in starts(fake)] == ["first"]


async def test_attachments_are_uploaded_and_the_rest_reported(services, fake):
    await services.accounts.link(1, fake.key)
    dm = FakeDM(100)
    await ChatCog(bot_for(services)).on_message(
        Incoming(
            "look",
            channel=dm,
            attachments=[FakeAttachment(), FakeAttachment("x", "data.csv", "text/csv")],
        )
    )
    assert await until(lambda: "Dengue cases are **rising**." in text_posted(dm))
    assert starts(fake)[0]["images"] == ["/plots/attachments/att_1.png"]
    assert "Skipped 1 attachment(s)" in text_posted(dm)


async def test_messages_follow_the_language_seen_in_commands(services, fake):
    await services.accounts.link(1, fake.key)
    services.remember_locale(1, "pt-BR")
    channel = FakeTextChannel(5)
    channel.guild = guild()

    await ChatCog(bot_for(services)).on_message(
        Incoming(f"<@{BOT}>", channel=channel, guild=channel.guild, mentions=[BOT])
    )
    assert channel.texts == ["Escreva uma pergunta depois da menção — ou anexe uma imagem."]


# -- slash commands -----------------------------------------------------------


async def test_ask_without_a_prompt_opens_a_form_for_longer_questions(services, fake):
    await services.accounts.link(1, fake.key)
    cog = CommandsCog(bot_for(services))
    actor = interaction(FakeDM(7), locale="pt-BR")

    await run(cog.ask_command, actor)
    modal = actor.response.modal
    assert isinstance(modal, AskModal) and modal.title == "Perguntar ao EpidBot"

    typed(modal, "  How is dengue trending in RJ this year?  ")
    await modal.on_submit(actor)
    assert actor.response.messages == [("Já estou cuidando — respondo aqui.", True)]
    assert await until(lambda: bool(starts(fake)))
    assert starts(fake)[0]["message"] == "How is dengue trending in RJ this year?"


async def test_ask_in_a_server_opens_a_thread_and_points_to_it(services, fake):
    await services.accounts.link(1, fake.key)
    channel = FakeTextChannel(5)
    channel.guild = guild()
    actor = interaction(channel, guild=channel.guild)

    await run(CommandsCog(bot_for(services)).ask_command, actor, prompt="dengue in RJ")
    assert actor.response.messages == [("On it — answering here.", True)]
    echo = channel.sent[0]
    assert (
        echo["embed"].title == "<@1> asked EpidBot" and echo["embed"].description == "dengue in RJ"
    )
    thread = channel.created_threads[0]
    assert thread.name == "dengue in RJ"
    assert actor.original["content"] == f"On it — answering in {thread.mention}."
    assert await until(lambda: "Dengue cases are **rising**." in text_posted(thread))


async def test_ephemeral_ask_keeps_the_question_and_answer_private(services, fake):
    await services.accounts.link(1, fake.key)
    channel = FakeTextChannel(5)
    channel.guild = guild()
    actor = interaction(channel, guild=channel.guild)

    await run(
        CommandsCog(bot_for(services)).ask_command, actor, prompt="secret question", ephemeral=True
    )
    assert actor.response.deferred and actor.ephemeral
    assert await until(lambda: any(sent["content"] for sent in actor.followup.sent))
    assert actor.original["embed"].title == "Thinking…"  # the deferred reply became the status
    assert "Dengue cases are **rising**." in actor.followup.sent[-1]["content"]
    assert all(sent["ephemeral"] for sent in actor.followup.sent)
    assert actor.original_deleted  # the status message is not left behind
    assert channel.sent == [] and channel.created_threads == []


async def test_a_failed_ephemeral_ask_is_reported_privately(services, fake):
    await services.accounts.link(1, fake.key)
    fake.fail_once[("POST", "/api/v1/sessions")] = 503
    channel = FakeTextChannel(5)
    channel.guild = guild()
    actor = interaction(channel, guild=channel.guild)

    await run(CommandsCog(bot_for(services)).ask_command, actor, prompt="hi", ephemeral=True)
    assert await until(lambda: any(sent["content"] for sent in actor.followup.sent))
    assert "hit a server error" in actor.followup.sent[-1]["content"]
    assert channel.sent == []


async def test_new_forgets_the_session(services):
    await services.repo.bind_conversation(ConversationKey(DM, 7, 1), 5, "title")
    cog = CommandsCog(bot_for(services))
    actor = interaction()

    await run(cog.new_command, actor)
    assert actor.response.messages == [
        ("Started a new EpidBot session. Your next message starts fresh.", True)
    ]
    assert await services.conversations.current_session(ConversationKey(DM, 7, 1)) is None

    await run(cog.new_command, actor)
    assert actor.response.messages[-1] == (
        "There's no EpidBot session in this conversation yet.",
        True,
    )


async def test_cancel_says_what_it_did(services, fake):
    await services.accounts.link(1, fake.key)
    cog = CommandsCog(bot_for(services))
    dm = FakeDM(7)
    actor = interaction(dm)

    await run(cog.cancel_command, actor)
    assert actor.response.messages == [("There's nothing to cancel.", True)]

    async def slow(ctx) -> None:
        await ctx.cancelled.wait()
        await ctx.send("cancelled")

    fake.on_turn = slow
    await run(cog.ask_command, interaction(dm), prompt="stop me")
    assert await until(lambda: bool(dm.sent))

    await run(cog.cancel_command, actor)
    assert actor.response.messages[-1] == ("Stopping your question…", True)
    assert await until(
        lambda: [e["embed"].title for e in dm.sent[0]["message"].edits] == ["Stopped."]
    )


async def test_status_is_private(services, fake):
    cog = CommandsCog(bot_for(services))

    actor = interaction()
    await run(cog.status_command, actor)
    assert actor.response.deferred and actor.followup.sent[0]["ephemeral"] is True
    assert actor.followup.sent[0]["embed"].description == NOT_LINKED

    await services.accounts.link(1, fake.key)
    actor = interaction()
    await run(cog.status_command, actor)
    embed = actor.followup.sent[0]["embed"]
    assert {field.name for field in embed.fields} == {
        "Account",
        "Key",
        "Queue",
        "Answers in",
        "Quota",
    }
    assert fake.key not in str(embed.to_dict())


async def test_locale_picks_the_language_epidbot_answers_in(services, fake):
    await services.accounts.link(1, fake.key)
    cog = CommandsCog(bot_for(services))
    actor = interaction()

    await run(
        cog.locale_command,
        actor,
        language=app_commands.Choice(name="Português (Brasil)", value="pt-BR"),
    )
    assert actor.response.messages == [("EpidBot will answer in **pt-BR** from now on.", True)]
    await run(cog.ask_command, interaction(FakeDM(7)), prompt="olá")
    assert await until(lambda: bool(starts(fake)))
    assert starts(fake)[0]["locale"] == "pt-BR"

    await run(
        cog.locale_command,
        actor,
        language=app_commands.Choice(name="Discord language", value="auto"),
    )
    assert actor.response.messages[-1] == ("EpidBot will answer in **en** from now on.", True)
    assert await services.repo.get_locale(1) is None


async def test_history_attaches_the_conversation(services, fake):
    cog = CommandsCog(bot_for(services))
    actor = interaction()

    await run(cog.history_command, actor)
    assert (
        actor.followup.sent[-1]["content"] == "There's no EpidBot session in this conversation yet."
    )

    await services.repo.bind_conversation(ConversationKey(DM, 7, 1), 3, "title")
    await run(cog.history_command, actor)
    assert actor.followup.sent[-1]["content"] == NOT_LINKED

    await services.accounts.link(1, fake.key)
    fake.sessions[3] = {"id": 3, "name": "s", "messages": [{"role": "user", "text_content": "hi"}]}
    await run(cog.history_command, actor)
    sent = actor.followup.sent[-1]
    file = sent["file"]
    assert isinstance(file, discord.File) and file.filename == "epidbot-session-3.md"
    assert b"**User:** hi" in file.fp.read() and sent["ephemeral"] is True


async def test_link_validates_and_stores_the_key(services, fake):
    cog = CommandsCog(bot_for(services))
    assert await services.credential_for(1) is None

    actor = interaction()
    await run(cog.link_command, actor)
    bad = actor.response.modal
    assert isinstance(bad, LinkModal)
    typed(bad, "ek_wrong_key_0000000000")
    await bad.on_submit(actor)
    assert actor.response.messages == [
        ("That key wasn't accepted by EpidBot (`auth`). Check it and try again.", True)
    ]
    assert await services.credential_for(1) is None

    actor = interaction()
    await run(cog.link_command, actor)
    good = actor.response.modal
    assert isinstance(good, LinkModal)
    typed(good, f"  {fake.key}  ")
    await good.on_submit(actor)
    assert actor.response.messages == [
        ("Connected to EpidBot as **alice** (plan: pro). Key `ek_…cdef`.", True)
    ]
    credential = await services.credential_for(1)
    assert credential is not None and credential.api_key == fake.key

    fake.api_enabled = False
    actor = interaction()
    await run(cog.link_command, actor)
    refused = actor.response.modal
    assert isinstance(refused, LinkModal)
    typed(refused, fake.key)
    await refused.on_submit(actor)
    assert actor.response.messages == [(API_ACCESS, True)]


async def test_unverified_email_can_link_but_is_warned(services, fake):
    cog = CommandsCog(bot_for(services))
    fake.email_verified = False
    actor = interaction()
    await run(cog.link_command, actor)
    modal = actor.response.modal
    assert isinstance(modal, LinkModal)
    typed(modal, fake.key)
    await modal.on_submit(actor)
    text, ephemeral = actor.response.messages[0]
    assert ephemeral and text.startswith("Connected to EpidBot as **alice**")
    assert text.endswith("⚠️ Verify your e-mail address in EpidBot before using chat.")


async def test_unlink_disconnects_the_account(services, fake):
    await services.accounts.link(1, fake.key)
    cog = CommandsCog(bot_for(services))
    actor = interaction()

    await run(cog.unlink_command, actor)
    assert actor.response.messages == [("Your EpidBot account was disconnected.", True)]
    assert await services.credential_for(1) is None

    await run(cog.unlink_command, actor)
    assert actor.response.messages[-1] == (NOT_LINKED, True)


async def test_help_is_private_and_lists_the_commands(services):
    actor = interaction()
    await run(CommandsCog(bot_for(services)).help_command, actor)
    text, ephemeral = actor.response.messages[0]
    assert ephemeral
    assert all(
        name in text
        for name in ("ask", "new", "cancel", "status", "locale", "history", "link", "unlink")
    )


async def test_shared_key_mode_has_nothing_to_link(services, fake):
    services.settings.epidbot_api_key = fake.key
    actor = interaction()
    await run(CommandsCog(bot_for(services)).link_command, actor)
    assert actor.response.messages == [
        ("This bot uses one shared EpidBot account, so there is nothing to connect.", True)
    ]
    assert actor.response.modal is None


async def test_servers_off_the_allowlist_cannot_use_any_command(services):
    cog = CommandsCog(bot_for(services, allowed=lambda guild: False))
    runs = [
        (cog.ask_command, {"prompt": "hi"}),
        (cog.ask_command, {}),
        (cog.new_command, {}),
        (cog.cancel_command, {}),
        (cog.status_command, {}),
        (cog.history_command, {}),
        (cog.link_command, {}),
        (cog.unlink_command, {}),
        (cog.help_command, {}),
    ]
    assert len(runs) == len(cog.group.commands)  # every command is guarded
    for command, params in runs:
        actor = interaction(FakeTextChannel(5), guild=SimpleNamespace(id=9))
        await run(command, actor, **params)
        assert actor.response.messages == [("This server isn't allowed to use this bot.", True)], (
            command.name
        )
        assert actor.response.modal is None and not actor.response.deferred


# -- joining a server ---------------------------------------------------------


def joined(*, can_send: bool = True, locale: discord.Locale = discord.Locale.american_english):
    return SimpleNamespace(
        id=1,
        name="Lab",
        system_channel=FakeTextChannel(10, can_send=can_send),
        me=SimpleNamespace(id=BOT),
        preferred_locale=locale,
    )


async def test_joining_a_server_posts_a_short_guide_in_its_language(services):
    server = joined(locale=discord.Locale.brazil_portuguese)  # Discord hands over an enum
    await EventsCog(bot_for(services)).on_guild_join(server)
    guide = server.system_channel.texts[0]
    assert guide.startswith("Obrigado por me adicionar!") and "/epidbot link" in guide


async def test_no_guide_where_the_bot_may_not_speak_or_serve(services):
    muted = joined(can_send=False)
    await EventsCog(bot_for(services)).on_guild_join(muted)
    assert muted.system_channel.sent == []

    stranger = joined()
    await EventsCog(bot_for(services, allowed=lambda guild: False)).on_guild_join(stranger)
    assert stranger.system_channel.sent == []


async def test_a_channel_the_bot_cannot_post_in_is_not_a_dead_end(services, fake):
    """Slash commands reach the bot even where it may not post; the notice follows by DM."""
    channel = FakeTextChannel(5)
    channel.guild = guild()

    class Refused(discord.HTTPException):
        def __init__(self) -> None:
            Exception.__init__(self, "Missing Access")

    async def refuse(*args: object, **kwargs: object) -> None:
        raise Refused()

    channel.send = refuse  # type: ignore[method-assign]
    asker = user(1)
    asker.dm = FakeDM()

    async def create_dm() -> FakeDM:
        return asker.dm

    asker.create_dm = create_dm

    # A plain mention in a muted channel …
    message = Incoming(f"<@{BOT}> hi", channel=channel, guild=channel.guild, mentions=[BOT])
    message.author = asker
    await ChatCog(bot_for(services)).on_message(message)
    assert channel.sent == []
    assert asker.dm.texts == [f"<@1> {NOT_LINKED_CONVERSATION}"]
    assert fake.ws_inbox == []

    # … and the slash command: the thread cannot be opened either, the ack still worked.
    actor = interaction(channel, guild=channel.guild)
    await run(CommandsCog(bot_for(services)).ask_command, actor, prompt="hi")
    assert actor.response.messages == [("On it — answering here.", True)]
    assert channel.sent == []
    assert asker.dm.texts[-1] == f"<@1> {NOT_LINKED_CONVERSATION}"


async def test_rest_mode_cannot_carry_images_and_says_so(services, fake):
    """In rest mode the attachments are declined up front, not lost mid-turn."""
    services.settings.epidbot_chat_transport = "rest"
    await services.accounts.link(1, fake.key)
    dm = FakeDM(100)

    await ChatCog(bot_for(services)).on_message(
        Incoming("look", channel=dm, attachments=[FakeAttachment(), FakeAttachment("b", "b.png")])
    )
    assert await until(lambda: "Done." in text_posted(dm))
    assert fake.uploads == []  # never uploaded: EpidBot was not asked for nothing
    assert (
        "Skipped 2 attachment(s): the current transport (rest) can't carry images."
        in text_posted(dm)
    )
