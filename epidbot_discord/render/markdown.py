"""Convert EpidBot's markdown into what Discord can show.

Discord caps a message at 2000 characters, renders a subset of markdown (no
tables, no images inside text) and a code fence must not be cut across
messages. This module is pure text processing, so it is tested without
Discord: :func:`extract_images`, :func:`convert_tables`,
:func:`to_discord_markdown` and :func:`split_message`.
"""

import csv
import html
import io
import re
from dataclasses import dataclass

from ..epidbot import plot_path

DISCORD_MESSAGE_LIMIT = 2000

#: Widest table rendered inline, in characters; anything wider becomes a list.
MAX_TABLE_WIDTH = 72
MAX_TABLE_COLUMNS = 4
#: Longest cell shown in list form, and rows listed before pointing at the CSV.
MAX_LISTED_CELL = 160
MAX_LISTED_ROWS = 8

_IMAGE = re.compile(r"!\[[^\]]*\]\(\s*(<[^>]+>|[^)\s]+)(?:\s+\"[^\"]*\")?\s*\)")
_LINK = re.compile(r"\[([^\]]+)\]\(\s*(<[^>]+>|[^)\s]+)(?:\s+\"[^\"]*\")?\s*\)")
_IMG_TAG = re.compile(r"<img\b[^>]*>", re.IGNORECASE)
_FENCE = re.compile(r"^\s*(`{3,}|~{3,})")
_INLINE_CODE = re.compile(r"`[^`\n]+`")
_TABLE_SEPARATOR = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$")
_HTML_TAG = re.compile(r"</?[a-zA-Z][a-zA-Z0-9-]*(?:\s[^<>]*)?/?>")
_BR = re.compile(r"<br\s*/?>", re.IGNORECASE)
_BLANK_LINES = re.compile(r"\n{3,}")
_PARAGRAPH = re.compile(r"\n\s*\n")


@dataclass(frozen=True, slots=True)
class TextFile:
    """A text attachment produced while rendering (CSV of a table, overflow)."""

    filename: str
    content: str


# -- code-aware helpers -------------------------------------------------------


def split_fences(text: str) -> list[tuple[str, bool]]:
    """Split into ``(segment, is_code)``; a fenced block is one segment."""
    segments: list[tuple[str, bool]] = []
    prose: list[str] = []
    code: list[str] = []
    fence_char: str | None = None
    for line in text.split("\n"):
        marker = _FENCE.match(line)
        if fence_char is None:
            if marker:
                if prose:
                    segments.append(("\n".join(prose), False))
                prose = []
                fence_char = marker.group(1)[0]
                code = [line]
            else:
                prose.append(line)
        else:
            code.append(line)
            stripped = line.strip()
            if marker and stripped == marker.group(1) and marker.group(1)[0] == fence_char:
                segments.append(("\n".join(code), True))
                code = []
                fence_char = None
    if code:  # unterminated fence: treat what we have as code
        segments.append(("\n".join(code), True))
    if prose:
        segments.append(("\n".join(prose), False))
    return segments


def map_prose(text: str, transform) -> str:
    """Apply ``transform`` to everything outside fenced code blocks."""
    return "".join(
        segment if is_code else transform(segment) for segment, is_code in split_fences(text)
    )


def map_outside_code(text: str, transform) -> str:
    """Like :func:`map_prose`, but inline code spans are left alone too."""
    return map_prose(text, lambda prose: _mask_inline(prose, transform))


def _mask_inline(prose: str, transform) -> str:
    out: list[str] = []
    pos = 0
    for match in _INLINE_CODE.finditer(prose):
        out.append(transform(prose[pos : match.start()]))
        out.append(match.group(0))
        pos = match.end()
    out.append(transform(prose[pos:]))
    return "".join(out)


# -- images -------------------------------------------------------------------


def extract_images(text: str) -> tuple[str, list[str]]:
    """Remove EpidBot plot references from ``text``; return it and the refs.

    Image markdown pointing at an EpidBot plot is removed (the plots are
    attached as files instead); other images collapse to their URL.
    Download links for agent-generated files (``[label](/api/v1/files/…)``)
    keep their label as plain text and hand the reference to the caller,
    which attaches the file. Images inside code are left alone.
    """
    refs: list[str] = []

    def replace_image(match: re.Match[str]) -> str:
        url = match.group(1).strip("<>")
        if plot_path(url) is not None:
            refs.append(url)
            return ""
        return url

    def replace_link(match: re.Match[str]) -> str:
        url = match.group(2).strip("<>")
        if plot_path(url) is not None:
            refs.append(url)
            return match.group(1)  # the human-readable label stays
        return match.group(0)

    cleaned = map_prose(
        text,
        lambda prose: _IMG_TAG.sub("", _LINK.sub(replace_link, _IMAGE.sub(replace_image, prose))),
    )
    return _BLANK_LINES.sub("\n\n", cleaned).strip(), refs


# -- tables -------------------------------------------------------------------


def convert_tables(text: str) -> tuple[str, list[TextFile]]:
    """Turn GFM tables into something Discord shows.

    A narrow table becomes a monospaced block. A wide one becomes a short
    list plus a CSV attachment with the whole table.
    """
    files: list[TextFile] = []

    def transform(prose: str) -> str:
        lines = prose.split("\n")
        out: list[str] = []
        index = 0
        while index < len(lines):
            if _starts_table(lines, index):
                block, index = _take_table(lines, index)
                out.append(_render_table(block, files))
            else:
                out.append(lines[index])
                index += 1
        return "\n".join(out)

    return map_prose(text, transform), files


def _starts_table(lines: list[str], index: int) -> bool:
    return (
        index + 1 < len(lines)
        and "|" in lines[index]
        and bool(_TABLE_SEPARATOR.match(lines[index + 1]))
    )


def _take_table(lines: list[str], index: int) -> tuple[list[str], int]:
    end = index + 2
    while end < len(lines) and "|" in lines[end] and lines[end].strip():
        end += 1
    return lines[index:end], end


def _parse_table(block: list[str]) -> list[list[str]]:
    rows = []
    for line in block:
        stripped = line.strip()
        if stripped.startswith("|"):
            stripped = stripped[1:]
        if stripped.endswith("|") and not stripped.endswith("\\|"):
            stripped = stripped[:-1]
        rows.append([cell.strip().replace("\\|", "|") for cell in re.split(r"(?<!\\)\|", stripped)])
    return [rows[0], *rows[2:]]


def _render_table(block: list[str], files: list[TextFile]) -> str:
    rows = _parse_table(block)
    columns = max(len(row) for row in rows)
    for row in rows:
        row.extend([""] * (columns - len(row)))
    widths = [max(len(row[i]) for row in rows) for i in range(columns)]
    total = sum(widths) + 3 * (columns - 1)
    narrow = columns <= MAX_TABLE_COLUMNS and total <= MAX_TABLE_WIDTH
    if narrow:
        rule = "-+-".join("-" * width for width in widths)
        lines = [
            "  ".join(_pad(row[i], widths[i]) for i in range(columns)).rstrip() for row in rows
        ]
        lines.insert(1, rule)
        return "```\n" + "\n".join(lines) + "\n```"

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerows(rows)
    files.append(TextFile(filename=f"table-{len(files) + 1}.csv", content=buffer.getvalue()))

    header = rows[0]
    shown = rows[1 : MAX_LISTED_ROWS + 1]
    out = []
    for row in shown:
        pairs = [
            f"**{header[i]}**: {_clip(cell)}"
            for i, cell in enumerate(row)
            if i < len(header) and cell
        ]
        out.append("• " + " · ".join(pairs))
    hidden = len(rows) - 1 - len(shown)
    if hidden > 0:
        out.append(f"… (+{hidden} rows; full table attached as CSV)")
    return "\n".join(out)


def _clip(text: str, limit: int = MAX_LISTED_CELL) -> str:
    if len(text) <= limit:
        return text
    cut = text.rfind(" ", limit // 2, limit)
    return text[: cut if cut > 0 else limit].rstrip() + "…"


def _pad(text: str, width: int) -> str:
    return text + " " * (width - len(text))


# -- general cleanup ----------------------------------------------------------


def to_discord_markdown(text: str) -> str:
    """Drop HTML the web UI understands but Discord would show as source."""
    return map_outside_code(text, _clean_prose).strip()


def _clean_prose(prose: str) -> str:
    prose = _BR.sub("\n", prose)
    prose = _HTML_TAG.sub("", prose)
    prose = html.unescape(prose)
    return _BLANK_LINES.sub("\n\n", prose)


# -- splitting ----------------------------------------------------------------


def split_message(text: str, limit: int = DISCORD_MESSAGE_LIMIT) -> list[str]:
    """Cut ``text`` into pieces of at most ``limit`` characters.

    Cuts fall on paragraph breaks where possible, then on line breaks, and
    never inside a code fence: an oversized block is re-fenced per piece.
    """
    if limit < 64:
        raise ValueError("limit is too small to split sensibly")
    chunks: list[str] = []
    current = ""
    for block in _blocks(text):
        for part in _shrink(block, limit):
            candidate = f"{current}\n\n{part}" if current else part
            if len(candidate) <= limit:
                current = candidate
            else:
                if current:
                    chunks.append(current)
                current = part
    if current:
        chunks.append(current)
    return chunks


def _blocks(text: str) -> list[str]:
    blocks = []
    for segment, is_code in split_fences(text):
        if is_code:
            blocks.append(segment)
        else:
            blocks.extend(part for part in _PARAGRAPH.split(segment) if part.strip())
    return blocks


def _shrink(block: str, limit: int) -> list[str]:
    if len(block) <= limit:
        return [block]
    marker = _FENCE.match(block)
    if marker:
        return _shrink_fence(block, marker.group(1), limit)
    parts: list[str] = []
    current = ""
    for line in block.split("\n"):
        for piece in _hard_split(line, limit):
            if current and len(current) + 1 + len(piece) > limit:
                parts.append(current)
                current = ""
            current = f"{current}\n{piece}" if current else piece
    if current:
        parts.append(current)
    return parts


def _shrink_fence(block: str, marker: str, limit: int) -> list[str]:
    lines = block.split("\n")
    opening = lines[0]
    closing = marker[0] * 3
    budget = limit - len(opening) - len(closing) - 2
    parts: list[str] = []
    chunk: list[str] = []
    size = 0
    body = lines[1:]
    if body and body[-1].strip() == marker:
        body = body[:-1]
    for line in body:
        if chunk and size + len(line) + 1 > budget:
            parts.append("\n".join([opening, *chunk, closing]))
            chunk, size = [], 0
        for piece in _hard_split(line, budget):
            chunk.append(piece)
            size += len(piece) + 1
    if chunk:
        parts.append("\n".join([opening, *chunk, closing]))
    return parts


def _hard_split(line: str, limit: int) -> list[str]:
    if len(line) <= limit:
        return [line]
    pieces: list[str] = []
    while len(line) > limit:
        cut = line.rfind(" ", max(0, limit // 2), limit)
        if cut <= 0:
            cut = limit
        pieces.append(line[:cut])
        line = line[cut:].lstrip()
    if line:
        pieces.append(line)
    return pieces


__all__ = [
    "DISCORD_MESSAGE_LIMIT",
    "TextFile",
    "convert_tables",
    "extract_images",
    "map_outside_code",
    "map_prose",
    "split_fences",
    "split_message",
    "to_discord_markdown",
]
