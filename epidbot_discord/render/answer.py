"""Turn a finished turn into the Discord messages that show it.

Text is cleaned and split to fit Discord's limits; plots, wide tables and
overflow are attached as files. The result is plain data so it can be
rendered to a regular channel, a thread, or an ephemeral response.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from ..epidbot import DownloadedFile
from ..i18n import tr
from .markdown import (
    DISCORD_MESSAGE_LIMIT,
    TextFile,
    convert_tables,
    extract_images,
    split_message,
    to_discord_markdown,
)

#: Discord accepts at most this many files per message.
MAX_FILES_PER_MESSAGE = 10


@dataclass(frozen=True, slots=True)
class FilePayload:
    data: bytes
    filename: str
    content_type: str = "application/octet-stream"


@dataclass(frozen=True, slots=True)
class OutboundMessage:
    content: str
    files: list[FilePayload] = field(default_factory=list)


def text_file(payload: TextFile) -> FilePayload:
    return FilePayload(payload.content.encode(), payload.filename, "text/plain; charset=utf-8")


def token_total(usage: Mapping[str, Any] | None) -> int | None:
    if not usage:
        return None
    total = usage.get("total_tokens")
    if isinstance(total, int | float):
        return int(total)
    parts = [usage.get(key) for key in ("input_tokens", "output_tokens")]
    if all(isinstance(part, int | float) for part in parts):
        return int(sum(float(part) for part in parts if isinstance(part, int | float)))
    return None


def render_answer(
    *,
    content: str,
    images: list[str],
    plots: Mapping[str, DownloadedFile],
    session_url: str,
    locale: str | None,
    usage: Mapping[str, Any] | None = None,
    max_messages: int = 6,
    limit: int = DISCORD_MESSAGE_LIMIT,
) -> list[OutboundMessage]:
    """Build the messages for one answer.

    ``plots`` maps each image reference (as found in the answer) to the file
    downloaded with it; references missing from it are skipped.
    """
    body, refs_in_text = extract_images(content)
    body, table_files = convert_tables(body)
    body = to_discord_markdown(body)

    footer = f"—\n[{tr(locale, 'answer.open')}]({session_url})"
    tokens = token_total(usage)
    if tokens is not None:
        footer += f" · {tr(locale, 'answer.tokens', total=f'{tokens:,}')}"

    chunks = split_message(body, limit - len(footer) - 2) if body else []
    files: list[FilePayload] = []

    max_messages = max(2, max_messages)
    if len(chunks) > max_messages:
        hidden = len(chunks) - (max_messages - 1)
        chunks = chunks[: max_messages - 1]
        chunks.append(tr(locale, "answer.more_attached", count=hidden))
        files.append(
            FilePayload(_full_answer(content).encode(), "answer.md", "text/markdown; charset=utf-8")
        )

    seen: set[str] = set()
    for ref in [*images, *refs_in_text]:
        plot = plots.get(ref)
        if plot is not None and ref not in seen:
            seen.add(ref)
            files.append(FilePayload(plot.data, plot.filename, plot.content_type))
    files.extend(text_file(table_file) for table_file in table_files)

    # Always end with the footer, even when the answer was only plots.
    if not chunks:
        chunks = [""]
    chunks[-1] = f"{chunks[-1]}\n{footer}" if chunks[-1] else footer

    messages = [OutboundMessage(chunk) for chunk in chunks]
    for index in range(0, len(files), MAX_FILES_PER_MESSAGE):
        batch = files[index : index + MAX_FILES_PER_MESSAGE]
        if index == 0 and messages:
            messages[-1] = OutboundMessage(messages[-1].content, batch)
        else:
            messages.append(OutboundMessage("", batch))
    return messages


def _full_answer(content: str) -> str:
    body, _ = extract_images(content)
    return body.strip() + "\n"


__all__ = [
    "MAX_FILES_PER_MESSAGE",
    "FilePayload",
    "OutboundMessage",
    "render_answer",
    "text_file",
    "token_total",
]
