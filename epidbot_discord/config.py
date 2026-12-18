"""Application settings.

Values come from environment variables and, when present, a ``.env`` file in
the working directory (environment variables win). Everything is lowercase
and prefixed by area: ``DISCORD_*``, ``EPIDBOT_*``, plus behaviour tuning.
"""

from pathlib import Path
from typing import Annotated, Literal

from cryptography.fernet import Fernet
from pydantic import field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

#: ``auto`` opens a public thread per question asked in a server channel;
#: ``inline`` answers in the channel with one session per channel per user.
ThreadMode = Literal["auto", "inline"]

#: Locales EpidBot accepts for answers (``epidbot/services/chat.py``).
EPIDBOT_LOCALES: tuple[str, ...] = ("en", "pt-BR", "es", "ar", "zh-CN")


def parse_id_set(value: object) -> set[int]:
    """Parse ``"1, 2,3"`` (or an iterable) into a set of ints; empty -> empty set."""
    if value is None or value == "":
        return set()
    items = value if isinstance(value, set | frozenset | list | tuple) else str(value).split(",")
    parsed: set[int] = set()
    for item in items:
        text = str(item).strip()
        if text:
            parsed.add(int(text))
    return parsed


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # --- Discord -----------------------------------------------------------
    discord_token: str = ""
    discord_application_id: int = 0
    #: Discord's REST API; only ``check`` talks to it directly.
    discord_api_url: str = "https://discord.com/api/v10"
    discord_guild_ids: Annotated[set[int], NoDecode] = set()
    discord_dev_guild_ids: Annotated[set[int], NoDecode] = set()

    # --- EpidBot -----------------------------------------------------------
    epidbot_api_url: str = "https://api.epidbot.kwar-ai.com.br"
    epidbot_web_url: str = "https://epidbot.kwar-ai.com.br"
    #: One shared API key for all users. Empty = users link their own account.
    epidbot_api_key: str = ""
    epidbot_request_timeout_s: float = 30.0
    #: ``ws`` streams progress and carries questions; ``rest`` only polls.
    epidbot_chat_transport: Literal["ws", "rest"] = "ws"

    # --- Secrets -----------------------------------------------------------
    #: Fernet key protecting linked users' API keys at rest.
    secret_key: str = ""

    # --- Behaviour ---------------------------------------------------------
    thread_mode: ThreadMode = "auto"
    epidbot_default_locale: str = "en"
    session_idle_hours: float = 168.0
    status_edit_interval_s: float = 5.0
    turn_timeout_s: float = 900.0
    #: The server drops unanswered questions after 300 s; give up a little
    #: earlier so the agent proceeds instead of stalling.
    clarification_timeout_s: float = 280.0
    max_answer_messages: int = 6
    live_preview: bool = True
    user_cooldown_s: float = 5.0

    # --- Storage / logging -------------------------------------------------
    state_db_path: Path = Path("data/state.db")
    log_level: str = "INFO"
    #: Touched periodically while the bot is logged in, so a supervisor
    #: (Docker healthcheck, systemd, a watchdog) can tell it is alive.
    heartbeat_path: Path | None = None
    heartbeat_interval_s: float = 30.0

    @field_validator("discord_guild_ids", "discord_dev_guild_ids", mode="before")
    @classmethod
    def _split_id_sets(cls, value: object) -> set[int]:
        return parse_id_set(value)

    @property
    def linking_enabled(self) -> bool:
        """True when each Discord user links their own EpidBot account."""
        return not self.epidbot_api_key

    @property
    def api_base(self) -> str:
        return self.epidbot_api_url.rstrip("/")

    @property
    def web_base(self) -> str:
        return self.epidbot_web_url.rstrip("/")

    def session_url(self, session_id: int) -> str:
        """Deep link to a chat session in the EpidBot web app."""
        return f"{self.web_base}/chat/{session_id}"

    def validate_runtime(self) -> None:
        """Raise ``ValueError`` listing everything missing for the bot to run."""
        problems: list[str] = []
        if not self.discord_token:
            problems.append("DISCORD_TOKEN is required")
        if not self.discord_application_id:
            problems.append("DISCORD_APPLICATION_ID is required")
        if self.linking_enabled and not self.secret_key:
            problems.append(
                "SECRET_KEY is required when users link their own accounts "
                "(generate one with `python -m epidbot_discord genkey`)"
            )
        if self.secret_key:
            try:
                Fernet(self.secret_key.encode())
            except (ValueError, TypeError) as e:
                problems.append(f"SECRET_KEY is not a valid Fernet key ({e})")
        if self.epidbot_default_locale not in EPIDBOT_LOCALES:
            problems.append("EPIDBOT_DEFAULT_LOCALE must be one of: " + ", ".join(EPIDBOT_LOCALES))
        if problems:
            raise ValueError("Invalid configuration:\n- " + "\n- ".join(problems))


__all__ = ["EPIDBOT_LOCALES", "Settings", "ThreadMode", "parse_id_set"]
