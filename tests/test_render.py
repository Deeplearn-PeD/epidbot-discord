"""Turning EpidBot output into Discord-ready messages."""

import re

from epidbot_discord.epidbot import DownloadedFile
from epidbot_discord.i18n import UI_LOCALES, epidbot_locale, tr, ui_locale
from epidbot_discord.render.answer import OutboundMessage, render_answer, token_total
from epidbot_discord.render.markdown import DISCORD_MESSAGE_LIMIT
from epidbot_discord.render.progress import (
    ANSWERING,
    THINKING,
    WAITING,
    WORKING,
    ProgressState,
    build_status_embed,
    describe,
)

PLOT = "/api/v1/sessions/plots/a.png"
URL = "https://epidbot.example.org/chat/1"


def plots_for(*names: str) -> dict[str, DownloadedFile]:
    return {
        f"/api/v1/sessions/plots/{name}.png": DownloadedFile(b"png", f"{name}.png", "image/png")
        for name in names
    }


# -- i18n -------------------------------------------------------------------


def test_every_key_exists_in_every_locale_with_the_same_placeholders():
    from epidbot_discord.i18n import _STRINGS

    for key, variants in _STRINGS.items():
        assert set(variants) == set(UI_LOCALES), key
        placeholders = [set(re.findall(r"{(\w+)}", text)) for text in variants.values()]
        assert all(p == placeholders[0] for p in placeholders), key


def test_locale_helpers():
    assert ui_locale("pt-BR") == "pt-BR" and ui_locale("en-US") == "en" and ui_locale(None) == "en"
    assert epidbot_locale("pt-BR") == "pt-BR"
    assert epidbot_locale("es-419") == "es"
    assert epidbot_locale("zh-TW") == "zh-CN"
    assert epidbot_locale("en-GB") == "en"
    assert epidbot_locale("fr", default="pt-BR") == "pt-BR"


def test_tr_formats_placeholders():
    assert tr("en", "status.queued", position=2) == "Queued — position 2 behind an earlier question"
    assert tr("pt-BR", "status.queued", position=2).startswith("Na fila — posição 2")


# -- answers ----------------------------------------------------------------


def test_short_answer_is_one_message_with_plots_and_footer():
    messages = render_answer(
        content=f"Cases are **rising**.\n\n![plot]({PLOT})",
        images=[PLOT],
        plots=plots_for("a"),
        session_url=URL,
        locale="en",
        usage={"input_tokens": 900, "output_tokens": 100},
    )
    assert len(messages) == 1
    message = messages[0]
    assert message.content.startswith("Cases are **rising**.")
    assert PLOT not in message.content
    assert f"[Open in EpidBot]({URL})" in message.content
    assert "1,000 tokens" in message.content
    assert [(f.filename, f.content_type) for f in message.files] == [("a.png", "image/png")]


def test_long_answer_is_split_and_overflow_is_attached():
    content = "\n\n".join(f"Part {i} " + "x" * 300 for i in range(30))
    messages = render_answer(
        content=content,
        images=[],
        plots={},
        session_url=URL,
        locale="en",
        max_messages=4,
    )
    assert len(messages) == 4
    assert all(len(m.content) <= DISCORD_MESSAGE_LIMIT for m in messages)
    assert "Part 0" in messages[0].content
    assert re.search(r"\(\d+ more parts attached as a file\)", messages[3].content)
    assert "Part 29" not in messages[2].content  # hidden parts are only in the file
    overflow = messages[3].files[-1]
    assert overflow.filename == "answer.md"
    assert b"Part 29" in overflow.data
    assert f"[Open in EpidBot]({URL})" in messages[3].content


def test_wide_table_is_attached_as_csv():
    header = "| Region | State | City | Year | Cases | Deaths | Notes |"
    rows = [header, "|---|---|---|---|---|---|---|"] + [
        f"| SE | RJ | Rio | 202{d} | 12{d}0 | 1{d} | a note that is long enough "
        f"to widen the table |"
        for d in range(3)
    ]
    messages = render_answer(
        content="Summary\n\n" + "\n".join(rows),
        images=[],
        plots={},
        session_url=URL,
        locale="en",
    )
    assert "• **Region**: SE" in messages[0].content
    csv = messages[0].files[0]
    assert csv.filename == "table-1.csv"
    assert csv.data.startswith(b"Region,State,City,Year,Cases,Deaths,Notes")


def test_more_than_ten_files_go_into_extra_messages():
    names = [f"p{i}" for i in range(12)]
    messages = render_answer(
        content="Here you go:",
        images=list(plots_for(*names)),
        plots=plots_for(*names),
        session_url=URL,
        locale="en",
    )
    assert len(messages) == 2
    assert len(messages[0].files) == 10 and len(messages[1].files) == 2


def test_images_only_answer_still_links_the_session():
    messages = render_answer(
        content=f"![plot]({PLOT})",
        images=[PLOT],
        plots=plots_for("a"),
        session_url=URL,
        locale="pt-BR",
    )
    assert len(messages) == 1
    assert "[Abrir no EpidBot]" in messages[0].content


def test_token_total():
    assert token_total({"total_tokens": 12}) == 12
    assert token_total({"input_tokens": 3, "output_tokens": 4}) == 7
    assert token_total({}) is None and token_total(None) is None


# -- progress ---------------------------------------------------------------


def test_progress_state_follows_events():
    state = ProgressState()
    assert state.phase == THINKING
    state.apply("tool_start", {"tool_name": "download", "tool_display": "Download data"})
    assert (state.phase, state.tool, state.tool_count) == (WORKING, "Download data", 1)
    state.apply(
        "tool_progress",
        {"download_progress": {"bytes_downloaded": 5_000_000, "bytes_total": 10_000_000}},
    )
    assert state.download["bytes_total"] == 10_000_000
    state.apply("tool_complete", {"tool_name": "download"})
    assert state.phase == THINKING and state.download is None
    state.apply("todo_update", {"todos": [{"content": "Load", "status": "completed"}]})
    assert state.todos[0]["content"] == "Load"
    state.apply("chunk", {"content": "Hi"})
    assert state.phase == ANSWERING
    assert state.elapsed >= 0


def test_describe_by_phase():
    assert "position 3" in describe(ProgressState.queued(3), "en")
    assert describe(ProgressState(phase=WORKING, tool="X"), "en") == "Running X"
    assert describe(ProgressState(phase=WAITING), "pt-BR") == "Aguardando sua resposta"


def test_status_embed_contents():
    state = ProgressState(phase=WORKING, tool="Download")
    state.download = {"files_completed": 1, "files_total": 4, "bytes_downloaded": 2_000_000}
    state.todos = [{"content": "Load data", "status": "in_progress"}]
    state.preview = "partial text"
    embed = build_status_embed(state, "en")
    assert embed.title == "Running Download"
    assert "1/4 files" in embed.description
    assert "▶ Load data" in embed.description
    assert "partial text" not in embed.description  # only shown while answering
    assert "/epidbot cancel" in embed.footer.text

    state.phase = ANSWERING
    assert "partial text" in build_status_embed(state, "en").description


def test_outbound_message_is_plain_data():
    message = OutboundMessage("hi")
    assert message.files == []
