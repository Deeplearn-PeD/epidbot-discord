"""End to end without Discord: launch -> coordinator -> queue -> runner -> sink."""

import asyncio
from datetime import timedelta

import discord
from doubles import FakeAttachment, FakeChannel, FakeInteraction, until, user
from fake_epidbot import asking_script

from epidbot_discord.cogs.commands import build_status_embed
from epidbot_discord.cogs.support import Launch, launch_turn
from epidbot_discord.epidbot import SESSION_PREFIX
from epidbot_discord.i18n import tr
from epidbot_discord.store.repository import CHANNEL, DM, EPHEMERAL, THREAD, ConversationKey

PLOT = "/api/v1/sessions/plots/p1.png"


async def linked(services, fake, user_id: int = 1) -> None:
    await services.accounts.link(user_id, fake.key)


def launch(
    services, channel: FakeChannel, prompt: str, *, user_id: int = 1, key=None, **extra
) -> Launch:
    return Launch(
        user=user(user_id),
        prompt=prompt,
        target=channel,
        key=key or ConversationKey(DM, channel.id, user_id),
        ui_locale="en",
        answer_locale="en",
        **extra,
    )


async def start(services, channel: FakeChannel, prompt: str, **kwargs):
    return await launch_turn(
        type("Bot", (), {"services": services})(), launch(services, channel, prompt, **kwargs)
    )


def answer_text(channel: FakeChannel) -> str:
    return next(sent["content"] for sent in channel.sent if sent["content"])


def said(channel: FakeChannel, needle: str) -> bool:
    """Whether a message containing ``needle`` was posted in the channel."""
    return any(needle in (sent["content"] or "") for sent in channel.sent)


# -- the happy path ----------------------------------------------------------


async def test_turn_runs_and_posts_the_answer(services, fake):
    await linked(services, fake)
    channel = FakeChannel(100)
    result = await start(services, channel, "dengue in RJ")
    assert result.state == "started" and result.skipped_attachments == 0

    assert await until(lambda: any(sent["content"] for sent in channel.sent))
    status = channel.sent[0]
    assert status["embed"].title == "Thinking…" and status["message"].deletions == 1
    assert "Dengue cases are **rising**." in answer_text(channel)
    assert f"[Open in EpidBot]({services.settings.session_url(1)})" in answer_text(channel)

    start_frame = fake.ws_inbox[0]
    assert start_frame["payload"]["message"] == "dengue in RJ"
    assert fake.sessions[1]["name"] == f"{SESSION_PREFIX} dengue in RJ"
    assert await services.repo.list_inflight() == []


async def test_follow_up_keeps_the_session(services, fake):
    await linked(services, fake)
    channel = FakeChannel(100)
    await start(services, channel, "first")
    assert await until(lambda: any(sent["content"] for sent in channel.sent))
    await start(services, channel, "second")
    assert await until(lambda: len([s for s in channel.sent if s["content"]]) == 2)
    sessions = [
        frame["payload"]["session_id"] for frame in fake.ws_inbox if frame["type"] == "start"
    ]
    assert sessions == [1, 1] and len(fake.sessions) == 1


async def test_plots_are_downloaded_and_attached(services, fake):
    fake.add_plot("p1.png", b"\x89PNG-data", "image/png")
    fake.on_turn = lambda ctx: ctx.send(
        "complete",
        {"content": f"Here:\n\n![plot]({PLOT})", "images": [PLOT], "usage": {"total_tokens": 42}},
    )
    await linked(services, fake)
    channel = FakeChannel(100)
    await start(services, channel, "plot it")
    assert await until(lambda: any(sent.get("files") for sent in channel.sent))
    sent = next(s for s in channel.sent if s.get("files"))
    assert sent["files"][0].filename == "p1.png"
    assert "42 tokens" in sent["content"] and PLOT not in sent["content"]


# -- who may ask -------------------------------------------------------------


async def test_unlinked_user_is_told_to_link(services):
    channel = FakeChannel(100)
    result = await start(services, channel, "hi")
    assert result.state == "not_linked"
    # A DM needs no ping; the server-side variants are covered with the cogs.
    assert channel.texts == [
        "This conversation isn't connected to EpidBot yet. "
        "Use `/epidbot link` to connect your account."
    ]


async def test_shared_key_mode_queues_everyone_together(fake, services):
    services.settings.epidbot_api_key = fake.key
    services.accounts._settings = services.settings
    one, two = FakeChannel(1), FakeChannel(2)

    async def slow(ctx):
        await ctx.send("tool_start", {"tool_name": "long"})
        await ctx.cancelled.wait()

    fake.on_turn = slow
    first = await start(services, one, "from one", user_id=1)
    second = await start(services, two, "from two", user_id=2)
    assert (first.state, second.state) == ("started", "queued")
    assert "position 1" in two.sent[0]["embed"].title  # one turn of the shared account is ahead

    assert (await services.coordinator.cancel(ConversationKey(DM, 2, 2), 2)).state == "queued"
    assert "Cancelled while queued." in two.sent[0]["message"].edits[-1]["embed"].title
    assert (await services.coordinator.cancel(ConversationKey(DM, 1, 1), 1)).state == "running"


async def test_account_busy_queues_with_a_notice(services, fake):
    await linked(services, fake)
    gate = asyncio.Event()

    async def slow(ctx):
        await ctx.send("tool_start", {"tool_name": "long"})
        await gate.wait()
        await ctx.send("complete", {"content": "first done", "images": []})

    fake.on_turn = slow
    first_channel, second_channel = FakeChannel(1), FakeChannel(2)
    await start(services, first_channel, "first")
    await asyncio.sleep(0.05)
    second = await start(services, second_channel, "second")
    assert second.state == "queued" and second.position == 1
    assert "Queued — position 1" in second_channel.sent[0]["embed"].title

    gate.set()
    assert await until(lambda: any(s["content"] for s in second_channel.sent))
    # the queued notice was adopted as the status and then removed
    assert second_channel.sent[0]["message"].deletions == 1
    assert [frame["payload"]["message"] for frame in fake.ws_inbox if frame["type"] == "start"] == [
        "first",
        "second",
    ]


async def test_a_turn_is_visible_before_epidbot_says_anything(services, fake):
    await linked(services, fake)

    async def silent(ctx):
        await ctx.cancelled.wait()

    fake.on_turn = silent
    channel = FakeChannel(100)
    await start(services, channel, "quiet")
    assert await until(lambda: bool(channel.sent))
    assert channel.sent[0]["embed"].title == "Thinking…"


async def test_the_status_message_is_remembered_for_a_restart(services, fake):
    await linked(services, fake)

    async def silent(ctx):
        await ctx.cancelled.wait()

    fake.on_turn = silent
    channel = FakeChannel(100)
    await start(services, channel, "long one")
    assert await until(lambda: bool(channel.sent))
    rows = await services.repo.list_inflight()
    assert rows[0].status_message_id == channel.sent[0]["message"].id


# -- cancelling --------------------------------------------------------------


async def test_cancelling_a_running_turn_says_so(services, fake):
    await linked(services, fake)

    async def slow(ctx):
        await ctx.send("tool_start", {"tool_name": "long"})
        await ctx.cancelled.wait()
        await ctx.send("cancelled")

    fake.on_turn = slow
    channel = FakeChannel(100)
    await start(services, channel, "stop me")
    assert await until(lambda: bool(channel.sent))
    assert (await services.coordinator.cancel(ConversationKey(DM, 100, 1), 1)).state == "running"
    assert await until(lambda: channel.sent[0]["message"].edits)
    status = channel.sent[0]["message"]
    assert "Stopped." in status.edits[-1]["embed"].title
    assert await services.repo.list_inflight() == []
    assert (await services.coordinator.cancel(ConversationKey(DM, 100, 1), 1)).state == "nothing"


# -- clarifying questions ----------------------------------------------------


async def test_typed_reply_answers_the_question(services, fake):
    await linked(services, fake)
    seen: list = []
    fake.on_turn = asking_script(seen)
    channel = FakeChannel(100)
    await start(services, channel, "cases please")
    assert await until(lambda: channel.with_view() is not None)
    question = channel.with_view()
    assert question is not None

    assert services.pending.is_pending(ConversationKey(DM, 100, 1))
    assert services.pending.submit_text(ConversationKey(DM, 100, 1), "RJ") is True
    assert not services.pending.is_pending(ConversationKey(DM, 100, 1))

    assert await until(lambda: said(channel, "done"))
    assert seen == [{"session_id": 1, "response": "RJ"}]
    settled = question["message"].edits[-1]
    assert settled["view"].children[0].disabled is True
    assert settled["embed"].colour == discord.Colour.green()
    assert settled["embed"].fields[0].value == "RJ"


async def test_unanswered_question_is_skipped(services, fake):
    await linked(services, fake)
    seen: list = []
    fake.on_turn = asking_script(seen)
    services.settings.clarification_timeout_s = 0.2
    channel = FakeChannel(100)
    await start(services, channel, "cases please")
    assert await until(lambda: said(channel, "done"))
    assert seen == [{"session_id": 1, "response": ""}]
    settled = channel.with_view()["message"].edits[-1]
    assert "No answer" in settled["embed"].fields[0].value


# -- failures ----------------------------------------------------------------


async def test_quota_error_replaces_the_status(services, fake):
    fake.on_turn = lambda ctx: ctx.send(
        "error", {"error": "quota_exceeded", "quota": {"reset_date": "2026-12-19"}}
    )
    await linked(services, fake)
    channel = FakeChannel(100)
    await start(services, channel, "hi")
    # The status message becomes the outcome; nothing else is posted.
    assert await until(lambda: channel.sent and channel.sent[0]["message"].edits)
    outcome = channel.sent[0]["message"].edits[-1]["embed"]
    assert outcome.title == "Your daily token quota is used up. It resets on 2026-12-19."
    assert len(channel.sent) == 1


async def test_session_creation_failure_is_reported(services, fake):
    await linked(services, fake)
    fake.fail_once[("POST", "/api/v1/sessions")] = 503
    channel = FakeChannel(100)
    result = await start(services, channel, "hi")
    assert result.state == "rejected"
    assert "hit a server error" in channel.texts[0]


# -- attachments and ephemeral answers ---------------------------------------


async def test_attachments_are_uploaded_and_referenced(services, fake):
    await linked(services, fake)
    channel = FakeChannel(100)
    await start(
        services,
        channel,
        "look",
        attachments=(FakeAttachment(), FakeAttachment("x", "data.csv", "text/csv")),
    )
    assert await until(lambda: "Dengue" in " ".join(c or "" for c in channel.texts))
    assert "Skipped 1 attachment(s)" in " ".join(c or "" for c in channel.texts)
    assert fake.uploads == [{"filename": "chart.png", "size": 9}]
    images = next(frame for frame in fake.ws_inbox if frame["type"] == "start")["payload"]["images"]
    assert images == ["/plots/attachments/att_1.png"]


async def test_ephemeral_answers_use_the_interaction(services, fake):
    await linked(services, fake)
    interaction = FakeInteraction(user_id=1, channel=FakeChannel(7))
    poster_channel = FakeChannel(7)
    result = await launch_turn(
        type("Bot", (), {"services": services})(),
        Launch(
            user=user(1),
            prompt="secret question",
            target=poster_channel,
            key=ConversationKey(EPHEMERAL, 7, 1),
            ui_locale="en",
            answer_locale="en",
            ephemeral_interaction=interaction,
        ),
    )
    assert result.state == "started"
    assert await until(lambda: any(sent["content"] for sent in interaction.followup.sent))
    assert interaction.original["embed"].title == "Thinking…"
    assert interaction.original_deleted
    assert "Dengue cases are **rising**." in interaction.followup.sent[-1]["content"]
    assert all(sent["ephemeral"] for sent in interaction.followup.sent)
    assert poster_channel.sent == []  # nothing visible to the channel


async def test_a_private_answer_that_waited_too_long_arrives_by_dm(services, fake):
    """Discord drops private replies 15 minutes after the command; a DM survives."""
    await linked(services, fake)
    interaction = FakeInteraction(user_id=1, channel=FakeChannel(7))
    interaction.created_at = discord.utils.utcnow() - timedelta(minutes=20)
    channel = FakeChannel(7)

    result = await launch_turn(
        type("Bot", (), {"services": services})(),
        Launch(
            user=user(1),
            prompt="secret question",
            target=channel,
            key=ConversationKey(EPHEMERAL, 7, 1),
            ui_locale="en",
            answer_locale="en",
            ephemeral_interaction=interaction,
        ),
    )
    assert result.state == "started"
    assert await until(lambda: any(sent["content"] for sent in interaction.user.dm.sent))
    assert "Dengue cases are **rising**." in interaction.user.dm.sent[-1]["content"]
    assert interaction.followup.sent == [] and channel.sent == []  # still nobody else's business


async def test_a_muted_channel_degrades_to_the_user_s_dm(services, fake):
    """When Discord refuses every post, the turn still reaches whoever asked."""
    await linked(services, fake)
    channel = FakeChannel(100)

    class Refused(discord.HTTPException):
        def __init__(self) -> None:
            Exception.__init__(self, "Missing Access")

    async def refuse(*args: object, **kwargs: object) -> None:
        raise Refused()

    channel.send = refuse  # type: ignore[method-assign]
    asker = user(1)

    result = await launch_turn(
        type("Bot", (), {"services": services})(),
        Launch(
            user=asker,
            prompt="hello",
            target=channel,
            key=ConversationKey(CHANNEL, 100, 1),
            ui_locale="en",
            answer_locale="en",
        ),
    )
    assert result.state == "started"
    assert await until(lambda: said(asker.dm, "Dengue cases are **rising**."))
    assert channel.sent == []  # nothing was posted where it cannot go
    assert await services.repo.list_inflight() == []


# -- status, history and restarts --------------------------------------------


async def test_status_embed(services, fake):
    assert (await build_status_embed(services, 1, ConversationKey(DM, 1, 1), "en")).description
    await linked(services, fake)
    await services.conversations.session_for(
        ConversationKey(DM, 1, 1), services.client_for(fake.key), "q"
    )
    embed = await build_status_embed(services, 1, ConversationKey(DM, 1, 1), "en")
    values = {field.name: field.value for field in embed.fields}
    assert values["Account"] == "**alice** · pro"
    assert values["Key"] == "ek_…cdef" and fake.key not in str(values)
    assert values["Session"].startswith("#1")
    assert values["Queue"] == "idle" and values["Answers in"] == "en"
    assert values["Quota"] == "250 / 1,000 tokens · resets 2026-12-19"


async def test_status_embed_reports_quota_errors(services, fake):
    await linked(services, fake)
    fake.api_enabled = False
    embed = await build_status_embed(services, 1, ConversationKey(DM, 1, 1), "en")
    assert "Ask an EpidBot admin" in embed.fields[-1].value


async def test_transcript_for(services, fake):
    assert await services.transcript_for(1, 1, "en") is None  # not linked
    await linked(services, fake)
    fake.sessions[3] = {
        "id": 3,
        "name": "s",
        "messages": [
            {"role": "user", "text_content": "hi"},
            {"role": "assistant", "text_content": "hello"},
        ],
    }
    transcript = await services.transcript_for(1, 3, "en")
    assert transcript is not None and b"**EpidBot:** hello" in transcript.data


async def test_restart_recovery_marks_interrupted_turns(services, fake):
    channel = FakeChannel(55)
    status = await channel.send("status")
    await services.repo.add_inflight(
        account_id=1,
        session_id=9,
        key=ConversationKey(THREAD, 55, 1),
        channel_id=55,
        status_message_id=status.id,
        prompt="long question",
    )
    await services.repo.add_inflight(
        account_id=1,
        session_id=10,
        key=ConversationKey(DM, 999, 2),
        channel_id=999,
        status_message_id=None,
        prompt="x",
    )

    async def fetch_channel(self, channel_id: int):
        return None  # the DM channel is gone

    bot = type(
        "Bot",
        (),
        {
            "get_channel": lambda self, cid: channel if cid == 55 else None,
            "fetch_channel": fetch_channel,
        },
    )()
    # The unreachable DM is skipped, but its turn is still accounted for.
    assert await services.coordinator.recover_after_restart(bot) == 2  # type: ignore[arg-type]
    assert "The bot restarted" in status.edits[0]["embed"].title
    assert "long question" in status.edits[0]["embed"].fields[0].value
    assert await services.repo.list_inflight() == []


async def test_restart_recovery_survives_channels_it_cannot_reach(services):
    await services.repo.add_inflight(
        account_id=1,
        session_id=1,
        key=ConversationKey(DM, 999, 2),
        channel_id=999,
        status_message_id=None,
        prompt="x",
    )

    async def fetch_channel(self, channel_id: int):
        raise RuntimeError("gateway not ready")

    bot = type("Bot", (), {"get_channel": lambda self, cid: None, "fetch_channel": fetch_channel})()
    assert await services.coordinator.recover_after_restart(bot) == 1  # type: ignore[arg-type]
    assert await services.repo.list_inflight() == []  # accounted for even if nobody was told


async def test_stopping_the_bot_mid_turn_leaves_a_trace_for_the_next_start(services, fake):
    await linked(services, fake)

    async def silent(ctx):
        await ctx.cancelled.wait()

    fake.on_turn = silent
    channel = FakeChannel(100)
    await start(services, channel, "long one")
    assert await until(lambda: [frame["type"] for frame in fake.ws_inbox] == ["start"])
    await asyncio.sleep(0.05)  # the handshake is over and the runner is listening for events

    await services.queues.aclose()  # what Services.aclose() does at shutdown
    assert await until(lambda: [frame["type"] for frame in fake.ws_inbox] == ["start", "cancel"])
    # Whoever was waiting is told at once …
    status = channel.sent[0]["message"].edits[-1]["embed"]
    assert status.title == tr(None, "turn.shutdown")
    # … and the row stays, so a start can still mark it if that message never got out.
    assert await services.repo.list_inflight() != []


async def test_lost_link_while_queued_drops_the_turn(services, fake):
    await linked(services, fake)

    async def slow(ctx):
        await ctx.cancelled.wait()
        await ctx.send("cancelled")

    fake.on_turn = slow
    one, two = FakeChannel(1), FakeChannel(2)
    await start(services, one, "first")
    await asyncio.sleep(0.05)
    await start(services, two, "second")
    await services.accounts.unlink(1)
    assert (await services.coordinator.cancel(ConversationKey(DM, 1, 1), 1)).state == "running"

    async def drained() -> bool:
        return await services.repo.list_inflight() == []

    assert await until(drained)
    assert len(two.sent) == 1  # only the queued notice; EpidBot was never asked
    assert [f["payload"]["message"] for f in fake.ws_inbox if f["type"] == "start"] == ["first"]


async def test_refused_handshake_is_reported_in_the_channel(services, fake):
    """API access revoked after linking: the stream is refused, the user is told."""
    await linked(services, fake)
    fake.ws_close_code = 4003
    channel = FakeChannel(100)
    assert (await start(services, channel, "hi")).state == "started"
    assert await until(lambda: channel.sent and channel.sent[0]["message"].edits)
    assert "Ask an EpidBot admin" in channel.sent[0]["message"].edits[-1]["embed"].title
    assert len(channel.sent) == 1
    assert all(fake.key not in str(sent) for sent in channel.sent)
    assert await services.repo.list_inflight() == []
