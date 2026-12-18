# Runtime image for the EpidBot Discord app.
#
# The bot only makes outbound connections (the Discord gateway and the EpidBot
# API), so there is no port to publish. Its state lives in /data.
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /usr/local/bin/

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /app

# Dependencies first (cached layer), then the application code.
COPY pyproject.toml uv.lock README.md LICENSE ./
RUN uv sync --frozen --no-dev --no-install-project

COPY epidbot_discord ./epidbot_discord
RUN uv sync --frozen --no-dev

ENV PATH="/app/.venv/bin:$PATH" \
    STATE_DB_PATH=/data/state.db \
    HEARTBEAT_PATH=/data/heartbeat

# Unprivileged, with a fixed id so the data volume can be chowned to it:
# `mkdir -p data && chown 10001:10001 data`.
RUN useradd --create-home --uid 10001 epidbot \
    && mkdir -p /data \
    && chown -R epidbot:epidbot /app /data
USER epidbot

# Alive means: the event loop is running and the bot is logged in, which is
# what touching the heartbeat file proves (see HEARTBEAT_PATH).
HEALTHCHECK --interval=60s --timeout=5s --start-period=90s --retries=3 \
    CMD ["python", "-c", "import os, sys, time; sys.exit(0 if os.path.exists('/data/heartbeat') and time.time() - os.path.getmtime('/data/heartbeat') < 180 else 1)"]

# SIGTERM stops the bot gracefully: running questions are cancelled on the
# EpidBot side before the process exits.
CMD ["python", "-m", "epidbot_discord"]
