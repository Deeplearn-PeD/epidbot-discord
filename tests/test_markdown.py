"""Markdown conversion: images, tables, HTML cleanup and message splitting."""

import pytest

from epidbot_discord.render.markdown import (
    convert_tables,
    extract_images,
    split_fences,
    split_message,
    to_discord_markdown,
)

PLOT = "/api/v1/sessions/plots/abc.png"


# -- images -----------------------------------------------------------------


def test_extract_images_removes_plot_refs_and_keeps_external_links():
    text = f'Result:\n\n![plot]({PLOT})\n\n![map](https://example.org/map.png)\n<img src="/x"> tail'
    cleaned, refs = extract_images(text)
    assert refs == [PLOT]
    assert PLOT not in cleaned
    assert "<img" not in cleaned
    assert "https://example.org/map.png" in cleaned
    assert cleaned.startswith("Result:") and cleaned.endswith("tail")


def test_extract_images_handles_plot_id_urls_and_dedups_nothing():
    text = "![plot](/api/v1/plots/12/file) ![plot](/api/v1/plots/12/file)"
    cleaned, refs = extract_images(text)
    assert refs == ["/api/v1/plots/12/file"] * 2
    assert cleaned == ""


def test_extract_images_ignores_images_inside_code():
    text = f"```md\n![plot]({PLOT})\n```"
    cleaned, refs = extract_images(text)
    assert refs == []
    assert PLOT in cleaned


# -- tables -----------------------------------------------------------------


def test_narrow_table_becomes_a_code_block():
    text = "Before\n\n| UF | Cases |\n|---|---:|\n| RJ | 120 |\n| SP | 3,400 |\n\nAfter"
    out, files = convert_tables(text)
    assert files == []
    assert "```\nUF  Cases\n---+------\nRJ  120\nSP  3,400\n```" in out
    assert out.startswith("Before") and out.endswith("After")


def test_wide_table_becomes_a_list_plus_csv():
    header = "| Region | State | City | Year | Cases | Deaths | Notes |"
    rows = [header, "|---|---|---|---|---|---|---|"] + [
        f"| SE | RJ | Rio | 202{d} | 1,2{d}0 | 1{d} | a note that is long enough "
        f"to widen the table |"
        for d in range(10)
    ]
    out, files = convert_tables("\n".join(rows))
    assert len(files) == 1 and files[0].filename == "table-1.csv"
    assert files[0].content.splitlines()[0] == "Region,State,City,Year,Cases,Deaths,Notes"
    assert out.count("\n• ") + out.startswith("• ") == 8
    assert "(+2 rows; full table attached as CSV)" in out


def test_tables_inside_code_fences_are_left_alone():
    text = "```\n| a | b |\n|---|---|\n| 1 | 2 |\n```"
    out, files = convert_tables(text)
    assert files == [] and out == text


def test_pipe_in_code_cell_does_not_split_the_row():
    out, _ = convert_tables("| expr | value |\n|---|---|\n| `a\\|b` | 1 |")
    assert "a|b" in out


# -- HTML cleanup -----------------------------------------------------------


def test_to_discord_markdown_strips_html_but_not_code():
    text = (
        '<div class="status">Running<br>now &amp; then &lt;5 s</div>\n\n'
        "```html\n<div>keep me</div>\n```\n\nUse `<b>bold</b>` tags."
    )
    out = to_discord_markdown(text)
    assert "Running\nnow & then <5 s" in out
    assert "<div>keep me</div>" in out
    assert "Use `<b>bold</b>` tags." in out


def test_to_discord_markdown_collapses_blank_lines():
    assert to_discord_markdown("a\n\n\n\n\nb") == "a\n\nb"


# -- splitting --------------------------------------------------------------


def test_split_message_packs_paragraphs_under_the_limit():
    paragraphs = [f"Paragraph {i} " + "x" * 90 for i in range(40)]
    chunks = split_message("\n\n".join(paragraphs), limit=500)
    assert len(chunks) > 1
    assert all(len(chunk) <= 500 for chunk in chunks)
    assert all("Paragraph" in chunk for chunk in chunks)
    assert [p for chunk in chunks for p in chunk.split("\n\n")] == paragraphs


def test_split_message_never_cuts_a_code_fence():
    code = "```python\n" + "\n".join(f"value_{i} = {i}" for i in range(120)) + "\n```"
    chunks = split_message("Intro\n\n" + code + "\n\nOutro", limit=600)
    assert all(len(chunk) <= 600 for chunk in chunks)
    fenced = [chunk for chunk in chunks if "```" in chunk]
    assert len(fenced) > 1
    for chunk in fenced:
        lines = chunk.split("\n")
        assert lines[0].startswith("```python") or lines[0] == "Intro"
        assert chunk.count("```") % 2 == 0, chunk
    joined = "\n".join(chunks)
    for i in range(120):
        assert f"value_{i} = {i}" in joined
    assert chunks[-1].endswith("Outro")


def test_split_message_breaks_an_unbreakable_line():
    chunks = split_message("y" * 5000, limit=2000)
    assert chunks == ["y" * 2000, "y" * 2000, "y" * 1000]


def test_split_message_prefers_spaces_for_long_lines():
    words = " ".join(["word"] * 700)
    chunks = split_message(words, limit=1000)
    assert all(len(chunk) <= 1000 for chunk in chunks)
    assert all(chunk.startswith("word") for chunk in chunks)


def test_split_message_with_short_text():
    assert split_message("hello") == ["hello"]
    assert split_message("") == []


def test_split_message_rejects_tiny_limits():
    with pytest.raises(ValueError):
        split_message("text", limit=10)


def test_unterminated_fence_is_treated_as_code():
    segments = split_fences("a\n```py\nx = 1\ny = 2")
    assert [(segment.splitlines()[0], is_code) for segment, is_code in segments] == [
        ("a", False),
        ("```py", True),
    ]


def test_file_download_links_keep_labels_and_extract_refs():
    text = (
        "📥 [Download do gráfico (PNG)](/api/v1/files/3/download?token=tok123) · "
        "[Série mensal (CSV)](/api/v1/files/2/download?token=tok456)"
    )
    cleaned, refs = extract_images(text)
    assert refs == [
        "/api/v1/files/3/download?token=tok123",
        "/api/v1/files/2/download?token=tok456",
    ]
    assert cleaned == "📥 Download do gráfico (PNG) · Série mensal (CSV)"
    assert "tok123" not in cleaned and "tok456" not in cleaned


def test_plain_links_are_left_alone():
    text = "[fonte](https://example.org/data) e [notas](notes.md)"
    cleaned, refs = extract_images(text)
    assert refs == [] and cleaned == text
