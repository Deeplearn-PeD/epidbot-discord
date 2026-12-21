"""Discord-facing pieces that need no gateway: controls, posters, strings, tree."""

import asyncio
from datetime import timedelta
from types import SimpleNamespace

import discord
import pytest
from doubles import FakeInteraction

from epidbot_discord.cogs.commands import LOCALES, CommandsCog
from epidbot_discord.commands_locale import PT_BR, PtBrTranslator
from epidbot_discord.config import EPIDBOT_LOCALES
from epidbot_discord.core.turn_runner import ClarificationQuestion, ClarificationReply
from epidbot_discord.epidbot.errors import (
    EpidBotAccessError,
    EpidBotQuotaError,
    EpidBotTurnError,
)
from epidbot_discord.i18n import tr
from epidbot_discord.render.answer import FilePayload
from epidbot_discord.ui import answers_to_text, describe_error, masked
from epidbot_discord.ui.clarification_view import ClarificationModal, ClarificationView
from epidbot_discord.ui.link_modal import LinkModal, refused_text
from epidbot_discord.ui.messages import build_question_embed, build_transcript
from epidbot_discord.ui.poster import (
    TOKEN_LIFETIME,
    ChannelPoster,
    EphemeralPoster,
    FallbackPoster,
    to_discord_files,
)


class FakeResponse:
    def __init__(self) -> None:
        self.deferred = False
        self.sent: list[tuple[str, bool]] = []

    async def defer(self, **kwargs: object) -> None:
        self.deferred = True

    async def send_message(
        self, content: str, *, ephemeral: bool = False, **kwargs: object
    ) -> None:
        self.sent.append((content, ephemeral))


def interaction(user_id: int = 1, locale: str = "en-US") -> SimpleNamespace:
    return SimpleNamespace(
        user=SimpleNamespace(id=user_id),
        response=FakeResponse(),
        locale=SimpleNamespace(value=locale),
    )


def question(*items: dict) -> ClarificationQuestion:
    return ClarificationQuestion.from_event(
        {"batch_id": "b1", "question": "Which state?", "questions": list(items)}
    )


OPTIONS = [
    {"label": "RJ", "description": "Rio de Janeiro"},
    {"label": "SP", "description": "São Paulo"},
]


# -- clarification controls --------------------------------------------------


async def test_view_layout_selects_then_one_row_of_buttons():
    view = ClarificationView(
        question(
            {"header": "State", "question": "Which state?", "options": OPTIONS},
            {"header": "Year", "question": "Which year?", "options": OPTIONS},
        ),
        owner_id=1,
        locale="en",
    )
    assert [(type(c).__name__, c.row) for c in view.children] == [
        ("QuestionSelect", 0),
        ("QuestionSelect", 1),
        ("_Button", 2),
        ("_Button", 2),
    ]
    select = view.children[0]
    assert select.max_values == 1 and [option.value for option in select.options] == ["RJ", "SP"]
    assert select.options[1].description == "São Paulo"
    view.to_components()  # serializes within Discord's limits


async def test_view_multi_select_and_free_text_only():
    many = ClarificationView(
        question({"header": "H", "question": "q", "options": OPTIONS, "multiple": True}),
        owner_id=1,
        locale="en",
    )
    assert many.children[0].max_values == 2

    free = ClarificationView(
        question({"header": "H", "question": "q", "options": []}), owner_id=1, locale="pt-BR"
    )
    assert [type(c).__name__ for c in free.children] == ["_Button", "_Button"]
    assert free.children[0].label == "Digitar resposta" and free.children[1].row == 0


async def test_only_the_owner_may_answer():
    view = ClarificationView(question({"header": "H", "question": "q"}), owner_id=1, locale="en")
    outsider = interaction(user_id=2)
    assert not await view.interaction_check(outsider)
    assert outsider.response.sent == [("Only <@1> can answer this question.", True)]
    assert await view.interaction_check(interaction(user_id=1))


async def test_selecting_an_option_resolves_the_structured_answer():
    view = ClarificationView(
        question({"header": "State", "question": "Which?", "options": OPTIONS}),
        owner_id=1,
        locale="en",
    )
    select = view.children[0]
    select._values = ["RJ"]  # what Discord fills in on selection
    actor = interaction()
    await select.callback(actor)
    assert actor.response.deferred
    assert await asyncio.wait_for(view.future, 1) == ClarificationReply(
        answers=[{"header": "State", "values": ["RJ"], "custom": ""}]
    )


async def test_defaults_button_skips_and_a_second_answer_is_refused():
    view = ClarificationView(question({"header": "H", "question": "q"}), owner_id=1, locale="en")
    actor = interaction()
    await view.children[1].callback(actor)
    assert view.outcome == ClarificationReply.skip()

    again = interaction()
    await view.children[1].callback(again)
    assert again.response.sent == [("This question was already answered.", True)]


async def test_typed_modal_answer():
    view = ClarificationView(
        question({"header": "A", "question": "1?"}, {"header": "B", "question": "2?"}),
        owner_id=1,
        locale="en",
    )
    modal = ClarificationModal(view)
    labels = [child for child in modal.children if isinstance(child, discord.ui.Label)]
    assert [label.text for label in labels] == ["A", "B"]
    labels[0].component._value = "x = 1"  # what Discord fills in on submit
    await modal.on_submit(interaction())
    assert await asyncio.wait_for(view.future, 1) == ClarificationReply(
        answers=[
            {"header": "A", "values": [], "custom": "x = 1"},
            {"header": "B", "values": [], "custom": ""},
        ]
    )


async def test_empty_modal_does_not_answer():
    view = ClarificationView(question({"header": "A", "question": "1?"}), owner_id=1, locale="en")
    actor = interaction()
    await ClarificationModal(view).on_submit(actor)
    assert not view.future.done()
    assert actor.response.sent == [("Type an answer, or use one of the buttons.", True)]


async def test_disable_disables_every_control():
    view = ClarificationView(question({"header": "H", "question": "q"}), owner_id=1, locale="en")
    assert all(child.disabled for child in view.disable().children)


def test_answers_to_text():
    assert (
        answers_to_text(ClarificationReply.skip(), "pt-BR")
        == "Sem resposta — continuando com os padrões"
    )
    assert answers_to_text(ClarificationReply(text="RJ"), "en") == "RJ"
    structured = ClarificationReply(
        answers=[{"values": ["RJ"], "custom": ""}, {"values": [], "custom": "north"}]
    )
    assert answers_to_text(structured, "en") == "RJ · north"


# -- messages ---------------------------------------------------------------


def test_describe_error_by_kind():
    assert "Ask an EpidBot admin" in describe_error(EpidBotAccessError("x"), "en")
    quota = describe_error(EpidBotQuotaError("q", reset_date="2026-12-19"), "en")
    assert quota == "Your daily token quota is used up. It resets on 2026-12-19."
    turn = describe_error(EpidBotTurnError("tool `x` failed"), "pt-BR")
    assert "O EpidBot não conseguiu" in turn and "tool 'x' failed" in turn
    assert (
        describe_error(RuntimeError("x"), "en") == "Something went wrong while talking to EpidBot."
    )


def test_question_and_transcript_builders():
    embed = build_question_embed(question({"header": "State", "question": "Which state?"}), "en")
    assert embed.title == "EpidBot has a question" and "Which state?" in embed.description

    batch = build_question_embed(
        ClarificationQuestion.from_event(
            {
                "context": "ctx",
                "questions": [{"header": "A", "question": "1"}, {"header": "B", "question": "2"}],
            }
        ),
        "en",
    )
    assert batch.description == "ctx\n\n**1. A** — 1\n\n**2. B** — 2"

    transcript = build_transcript(
        [{"role": "user", "text_content": "hi"}, {"role": "assistant", "text_content": "hello"}],
        7,
        "en",
    )
    assert transcript.filename == "epidbot-session-7.md"
    assert b"**User:** hi" in transcript.data and b"**EpidBot:** hello" in transcript.data
    assert build_transcript([], 7, "en").data.endswith(b"No messages in this session yet.")


def test_link_helpers():
    assert masked("ek_1234567890abcd") == "ek_…abcd" and masked("x") == "…"
    assert "Ask an EpidBot admin" in refused_text("api_access", "en")
    assert "`auth`" in refused_text("auth", "en")
    assert refused_text("weird", "en") == "Something went wrong while talking to EpidBot."
    modal = LinkModal(None, 1, "en")
    assert modal.title == "Connect your EpidBot account"
    modal.to_components()


def test_to_discord_files():
    files = to_discord_files([FilePayload(b"data", "t.csv", "text/csv")])
    assert files[0].filename == "t.csv"
    assert files[0].fp.read() == b"data"  # type: ignore[union-attr]


class FakeMessage:
    def __init__(self) -> None:
        self.edits: list[dict] = []
        self.deletions = 0

    async def edit(self, **kwargs: object) -> None:
        self.edits.append(kwargs)

    async def delete(self) -> None:
        self.deletions += 1


_FAKE_CHANNEL_IDS = iter(range(500, 600))


class FakeChannel:
    """Minimal channel with an id, so ``mention`` and ``origin`` behave."""

    def __init__(self, channel_id: int | None = None) -> None:
        self.id = channel_id if channel_id is not None else next(_FAKE_CHANNEL_IDS)
        self.sent: list[dict] = []

    @property
    def mention(self) -> str:
        return f"<#{self.id}>"

    async def send(self, **kwargs: object) -> FakeMessage:
        message = FakeMessage()
        self.sent.append({**kwargs, "message": message})
        return message


async def test_channel_poster_posts_and_edits():
    channel = FakeChannel()
    poster = ChannelPoster(channel, "en")  # type: ignore[arg-type]
    embed = discord.Embed(title="t")
    ref = await poster.send_status(embed)
    assert channel.sent == [{"embed": embed, "message": ref}]
    await poster.edit_status(ref, embed)
    await poster.edit_message(ref, embed=embed, view=None)
    assert ref.edits == [{"embed": embed}, {"content": None, "embed": embed, "view": None}]
    await poster.clear_status(ref)
    assert ref.deletions == 1

    await poster.send("hello", files=[FilePayload(b"x", "a.txt")])
    assert channel.sent[-1]["content"] == "hello"
    assert channel.sent[-1]["files"][0].filename == "a.txt"


async def test_ephemeral_poster_switches_to_a_dm_once_the_token_is_too_old():
    fresh = FakeInteraction()
    poster = EphemeralPoster(fresh)  # type: ignore[arg-type]
    assert not poster.expired
    await poster.send_status(discord.Embed(title="Thinking…"))
    assert fresh.original["embed"].title == "Thinking…" and fresh.user.dm.sent == []

    aged = FakeInteraction()
    aged.created_at = discord.utils.utcnow() - TOKEN_LIFETIME - timedelta(seconds=1)
    late = EphemeralPoster(aged)  # type: ignore[arg-type]
    assert late.expired
    inbox = aged.user.dm

    status = await late.send_status(discord.Embed(title="Thinking…"))
    assert inbox.sent[0]["embed"].title == "Thinking…"
    assert aged.original["embed"] is None  # the dead interaction is left alone
    await late.edit_status(status, discord.Embed(title="Running download"))
    assert status.edits[-1]["embed"].title == "Running download"
    await late.clear_status(status)
    assert status.deletions == 1

    await late.send("the answer", files=[FilePayload(b"x", "a.txt")])
    assert inbox.sent[-1]["content"] == "the answer"
    assert inbox.sent[-1]["files"][0].filename == "a.txt"
    assert aged.followup.sent == []  # nothing goes through the expired token


async def test_fallback_poster_switches_to_the_dm_and_never_raises():
    class Refused(discord.HTTPException):
        def __init__(self) -> None:
            Exception.__init__(self, "Missing Access")

    def make_refuser():
        calls: list[int] = []
        channel = FakeChannel()

        async def refuse(*args: object, **kwargs: object) -> None:
            calls.append(1)
            raise Refused()

        channel.send = refuse
        return channel, calls

    muted = FakeChannel(7)
    attempts: list[int] = []

    async def refuse(*args: object, **kwargs: object) -> None:
        attempts.append(1)
        raise Refused()

    muted.send = refuse
    inbox = FakeChannel()
    poster = FallbackPoster(ChannelPoster(muted, "en"), ChannelPoster(inbox, "en"), origin=muted)
    poster._origin.guild = SimpleNamespace(id=1, me=SimpleNamespace(id=7))  # a server we joined

    ref = await poster.send_status(discord.Embed(title="Thinking…"))
    # The first DM says why the conversation moved...
    notice = inbox.sent[0]["content"] or ""
    assert "I can't post in <#7> (missing permissions there)" in notice
    # ...then the status itself arrives.
    assert inbox.sent[1]["embed"].title == "Thinking…" and len(attempts) == 1
    assert poster.switched

    await poster.send("the answer")
    assert inbox.sent[-1]["content"] == "the answer" and len(attempts) == 1  # the switch is sticky
    await poster.edit_status(ref, discord.Embed(title="x"))
    await poster.clear_status(ref)

    # A server whose member list has no bot member is a different reason.
    stranger_guild = SimpleNamespace(name="Mosqlimate", me=None)
    stranger = FakeChannel(8)
    stranger.guild = stranger_guild
    stranger.send = refuse
    stranger_inbox = FakeChannel()
    stranger_poster = FallbackPoster(
        ChannelPoster(stranger, "en"), ChannelPoster(stranger_inbox, "en"), origin=stranger
    )
    await stranger_poster.send_status(discord.Embed(title="Thinking…"))
    assert "**Mosqlimate**" in (stranger_inbox.sent[0]["content"] or "")
    assert "add me with the invite" in (stranger_inbox.sent[0]["content"] or "")

    # When even the fallback refuses, delivery is dropped instead of raised.
    muted_too, _ = make_refuser()
    also_muted, _ = make_refuser()
    dead = FallbackPoster(ChannelPoster(muted_too, "en"), ChannelPoster(also_muted, "en"))
    assert await dead.send("x") is None
    assert await dead.send_status(discord.Embed(title="y")) is None


async def test_the_switch_notice_failing_never_breaks_delivery():
    class Refused(discord.HTTPException):
        def __init__(self) -> None:
            Exception.__init__(self, "refused")

    def make_refuser() -> FakeChannel:
        channel = FakeChannel()

        async def refuse(*args: object, **kwargs: object) -> None:
            raise Refused()

        channel.send = refuse
        return channel

    dead_everywhere = FallbackPoster(
        ChannelPoster(make_refuser(), "en"),
        ChannelPoster(make_refuser(), "en"),
        origin=FakeChannel(9),
    )
    assert await dead_everywhere.send_status(discord.Embed(title="Thinking…")) is None


# -- strings and the command tree -------------------------------------------


def test_tr_is_bilingual_and_strict():
    assert tr("en", "status.thinking") == "Thinking…"
    assert tr("pt-BR", "status.thinking") == "Pensando…"
    with pytest.raises(KeyError):
        tr("en", "does.not.exist")
    with pytest.raises(KeyError):
        tr("en", "status.queued")  # missing placeholder


def test_locales_table_covers_epidbot_languages():
    assert set(EPIDBOT_LOCALES) <= set(LOCALES) and "auto" in LOCALES


async def test_every_command_text_is_translated_to_pt_br():
    group = CommandsCog.group
    texts = {str(group.name), str(group.description)}
    for command in group.commands:
        texts.update([str(command.name), str(command.description)])
        for parameter in command.parameters:
            if parameter.description:
                texts.add(str(parameter.description))
            assert parameter.description != "…", parameter.name
    missing = sorted(text for text in texts if text not in PT_BR)
    assert not missing, missing

    translator = PtBrTranslator()
    brazilian = discord.Locale.brazil_portuguese
    for text in sorted(texts):
        translated = await translator.translate(
            discord.app_commands.locale_str(text), brazilian, None
        )  # type: ignore[arg-type]
        assert translated == PT_BR[text]
    untranslated = await translator.translate(
        discord.app_commands.locale_str("ask"),
        discord.Locale.american_english,
        None,  # type: ignore[arg-type]
    )
    assert untranslated is None
