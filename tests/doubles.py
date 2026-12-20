"""Lightweight stand-ins for Discord objects used by the tests.

They implement just what the code under test calls, so no gateway
connection is ever needed.
"""

import asyncio
import inspect
from types import SimpleNamespace

import discord

_NEXT_ID = iter(range(1000, 10**9))


async def until(predicate, timeout: float = 5.0) -> bool:
    """Poll ``predicate`` (sync or async) until it is true or time runs out."""

    async def check() -> bool:
        value = predicate()
        return await value if inspect.isawaitable(value) else bool(value)

    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if await check():
            return True
        await asyncio.sleep(0.01)
    return await check()


class FakeMessage(discord.Message):
    """A message the bot posted: real enough for ``isinstance`` checks."""

    def __init__(self, channel: "FakeChannel | None" = None) -> None:
        self.id = next(_NEXT_ID)
        self.channel = channel
        self.edits: list[dict] = []
        self.deletions = 0

    def __repr__(self) -> str:
        return f"<FakeMessage id={self.id}>"  # Message's repr needs state we do not have

    @property
    def embed(self):
        return (
            self.edits[-1].get("embed")
            if self.edits
            else (self._sent_embed if hasattr(self, "_sent_embed") else None)
        )

    async def edit(self, **kwargs: object) -> None:
        self.edits.append(kwargs)

    async def delete(self) -> None:
        self.deletions += 1


class FakeChannel(discord.abc.Messageable):
    """A channel: records everything sent to it.

    It is a real ``Messageable`` so ``isinstance`` checks in the app hold; see
    the subclasses below for threads, text channels and DMs.
    """

    def __init__(self, channel_id: int | None = None) -> None:
        self.id = channel_id if channel_id is not None else next(_NEXT_ID)
        self.sent: list[dict] = []
        self.fetched: list[int] = []

    @property
    def mention(self) -> str:
        return f"<#{self.id}>"

    async def send(self, content=None, **kwargs: object) -> FakeMessage:
        message = FakeMessage(self)
        self.sent.append({"content": content, **kwargs, "message": message})
        return message

    async def fetch_message(self, message_id: int) -> FakeMessage:
        self.fetched.append(message_id)
        for sent in self.sent:
            if sent["message"].id == message_id:
                return sent["message"]
        raise LookupError(message_id)

    @property
    def texts(self) -> list[str | None]:
        return [sent["content"] for sent in self.sent]

    def find(self, **wanted: object) -> dict | None:
        """The first message sent with exactly these attributes."""
        for sent in self.sent:
            if all(sent.get(key) == value for key, value in wanted.items()):
                return sent
        return None

    def with_view(self) -> dict | None:
        """The first message sent with a component view."""
        return next((sent for sent in self.sent if sent.get("view") is not None), None)


class FakeThread(FakeChannel, discord.Thread):
    """A thread the bot opened; ``create_thread`` on a text channel makes these."""


class FakeTextChannel(FakeChannel, discord.TextChannel):
    """A server channel that can hold threads."""

    def __init__(
        self,
        channel_id: int | None = None,
        *,
        can_create_threads: bool = True,
        can_send: bool = True,
    ) -> None:
        super().__init__(channel_id)
        self.guild = SimpleNamespace(id=1, me=SimpleNamespace(id=99), preferred_locale="en-US")
        # - Not ``threads``: that is a read-only property of ``discord.TextChannel``.
        self.created_threads: list[FakeThread] = []
        self._can_create_threads = can_create_threads
        self._can_send = can_send

    def permissions_for(self, member) -> SimpleNamespace:
        return SimpleNamespace(
            create_public_threads=self._can_create_threads, send_messages=self._can_send
        )

    async def create_thread(self, *, name: str, message=None, **kwargs: object) -> FakeThread:
        thread = FakeThread()
        thread.name = name
        self.created_threads.append(thread)
        return thread


class FakeDM(FakeChannel, discord.DMChannel):
    """A direct message channel."""


class FakeUser(SimpleNamespace):
    """The person behind an interaction: reachable by direct message."""

    def __init__(self, user_id: int) -> None:
        super().__init__(id=user_id, mention=f"<@{user_id}>", bot=False)
        self.dm = FakeDM()

    async def create_dm(self) -> FakeDM:
        return self.dm


class FakeResponse:
    def __init__(self, owner: "FakeInteraction") -> None:
        self._owner = owner
        self.deferred = False
        self.done = False
        self.messages: list[tuple[str, bool]] = []
        self.modal: object | None = None

    def is_done(self) -> bool:
        return self.done

    async def send_message(
        self, content: str, *, ephemeral: bool = False, **kwargs: object
    ) -> None:
        self.done = True
        self.messages.append((content, ephemeral))

    async def defer(
        self, *, ephemeral: bool = False, thinking: bool = False, **kwargs: object
    ) -> None:
        self.done = True
        self.deferred = True
        self._owner.ephemeral = ephemeral

    async def send_modal(self, modal: object) -> None:
        self.done = True
        self.modal = modal


class FakeFollowup:
    def __init__(self, owner: "FakeInteraction") -> None:
        self._owner = owner
        self.sent: list[dict] = []

    async def send(
        self, content=None, *, ephemeral: bool = True, wait: bool = True, **kwargs: object
    ) -> FakeMessage:
        message = FakeMessage()
        self.sent.append({"content": content, "ephemeral": ephemeral, "message": message, **kwargs})
        return message


class FakeInteraction:
    def __init__(
        self,
        user_id: int = 1,
        *,
        channel: FakeChannel | None = None,
        locale: str = "en-US",
        guild=None,
    ) -> None:
        self.id = next(_NEXT_ID)
        self.user = FakeUser(user_id)
        self.created_at = discord.utils.utcnow()
        self.channel = channel or FakeChannel()
        self.guild = guild
        self.locale = SimpleNamespace(value=locale)
        self.response = FakeResponse(self)
        self.followup = FakeFollowup(self)
        self.ephemeral = False
        self.command = None
        self.original: dict = {"content": None, "embed": None}
        self.original_deleted = False

    async def edit_original_response(
        self, content=None, *, embed=None, view=None, **kwargs: object
    ) -> FakeMessage:
        if content is not None:
            self.original["content"] = content
        if embed is not None:
            self.original["embed"] = embed
        message = FakeMessage()
        message.edit = self.edit_original_response  # type: ignore[method-assign]
        return message

    async def delete_original_response(self) -> None:
        self.original_deleted = True


class FakeAttachment:
    def __init__(
        self,
        data: bytes = b"\x89PNG data",
        filename: str = "chart.png",
        content_type: str = "image/png",
    ) -> None:
        self._data = data
        self.filename = filename
        self.content_type = content_type
        self.size = len(data)

    async def read(self) -> bytes:
        return self._data


def user(user_id: int) -> FakeUser:
    """A user with an inbox, the way ``say()`` and ``launch_turn()`` expect."""
    return FakeUser(user_id)
