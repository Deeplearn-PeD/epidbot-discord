# AGENTS.md — epidbot-discord agent instructions

## What this is

A Discord front-end for **EpidBot** (the AI agent for epidemiological data
analysis, repo `epidbot`). People ask EpidBot from Discord — in DMs, with
`/epidbot ask`, or by @mentioning the bot in a server — under their own EpidBot
account, quota and history.

The app talks to EpidBot **only through its public API**. Nothing here changes
EpidBot, and nothing here imports EpidBot.

## Commands

Package manager is [uv](https://docs.astral.sh/uv/); `uv.lock` is committed and
Python is 3.12.

```bash
uv sync --frozen                          # install exactly what CI installs
uv run python -m epidbot_discord genkey   # a SECRET_KEY, for encrypting linked API keys
uv run python -m epidbot_discord check    # settings, Discord token, EpidBot reachability
uv run python -m epidbot_discord          # run the bot (reads .env)

uv run pytest -q                          # the whole suite: no network, no Discord
uv run pytest tests/test_coordinator.py   # end to end: launch -> queue -> runner -> sink
uv run pytest -k clarification            # anything by name
uv run ruff check . && uv run ruff format --check .
uv run ty check epidbot_discord
```

CI (`.github/workflows/ci.yml`) runs lint, type check, tests and a
`docker build`. All four must pass locally before you call something done.

## Layout

```
epidbot_discord/
├── __main__.py          CLI: run / check / genkey, graceful stop on SIGTERM
├── config.py            Settings (environment + .env) and validate_runtime()
├── bot.py               EpidBotBot: intents, setup_hook, command sync, errors, heartbeat
├── commands_locale.py   pt-BR names and descriptions of the slash commands
├── i18n.py              every other user-facing string, en + pt-BR
├── services.py          Services (wiring) and TurnCoordinator (queue a turn, run it)
├── crypto.py            Fernet wrapper for API keys at rest
├── epidbot/             EpidBot API client: errors, REST, WebSocket transport, REST-chat fallback
├── store/               SQLite schema and Repository (accounts, conversations, inflight, settings)
├── core/                no Discord here: triggers, conversations, account queue, TurnRunner
├── render/              Markdown -> Discord, status embeds, the final answer
├── ui/                  posters, the turn sink, clarification controls, the link form
└── cogs/                chat (messages), commands (/epidbot ...), events (guild join)
tests/
├── fake_epidbot.py      an in-process EpidBot: REST routes and a scriptable WebSocket
└── doubles.py           stand-ins for Discord objects (no gateway needed)
```

Dependencies point one way: `cogs` → `services` → `core` / `ui` / `epidbot` /
`store`. `core/turn_runner.py`, `core/account_queue.py`, `epidbot/`,
`render/` and `store/` are tested without any Discord object.

## Facts the design rests on

Verified in EpidBot's source; if one changes, the consequence changes too.

| EpidBot | Consequence here |
|---|---|
| One in-flight turn per account; a new `start` cancels the previous one. | Turns go through `AccountQueues` (FIFO per account). Never call `client.turn()` from anywhere else. |
| Clarifying questions exist only on the WebSocket; the server drops them after 300 s. | `ws` is the default transport and `CLARIFICATION_TIMEOUT_S` is 280; `rest` mode gets no questions, progress or cancel. |
| Chat needs an API key whose account has API access enabled and a verified e-mail. | Linking validates with `GET /auth/me`; every refusal is a typed error in `epidbot/errors.py` with a message in `i18n.py`. |
| The socket also carries other sessions' events and the leftovers of a superseded turn. | `epidbot/ws_transport.py` filters them; the fake reproduces that chatter. |
| The production nginx forwards the WebSocket upgrade for `/api/v1/chat/stream` (location added 2026-12-22); EpidBot ≥ 2.11 reads `?api_key=` once the socket opens. Proxies that strip upgrades fail the handshake with an HTTP 404/401 before the app sees it. | `ws` is the default and works against production; `rest` is the fallback for deployments without upgrade forwarding — the client sends the key as headers *and* query either way. |
| Sessions belong to the user and show up in the web app at `/chat/<id>`. | A conversation binds to one session named `[Discord] <title>`; answers link to it. |
| Agent-generated files arrive as token-signed links (`/api/v1/files/<id>/download?token=…`) — API keys are not accepted on that endpoint, and links expire. | The renderer keeps the label, downloads with the link's own token and attaches the file; the token is dropped from the normalized ref and never logged. |

Discord's rules that shape the code:

- An interaction must be answered within 3 s, and its token works for 15
  minutes: acknowledge first, then post to a channel. A private (ephemeral)
  answer can only use the token, so `EphemeralPoster` switches to a DM after
  `TOKEN_LIFETIME`.
- At most 2000 characters per message, 10 attachments, 5 component rows, 4096
  characters per embed description.
- The Message Content intent is needed only to read plain replies inside the
  bot's own threads.

## How a turn runs

```
trigger → launch_turn() → TurnCoordinator.start()      session, queue place, inflight row
        → account worker → TurnRunner.run()            streams one turn
                           → DiscordTurnSink           status message, question controls, answer
```

- `TurnRunner` knows nothing about Discord. It reports to a `TurnSink`
  (`progress`, `ask`, then exactly one of `completed`, `stopped`, `failed`).
- The status message is posted the moment a turn starts and becomes the
  outcome; the `inflight` row is removed only when the turn ended normally, so
  the next start can announce turns cut off by a stop (`recover_after_restart`,
  once, at the first READY — READY repeats on reconnects).
- Stopping: `AccountQueues.aclose()` cancels the workers, and the runner sends
  `cancel` to EpidBot *before* the stream closes.

## Rules

1. **API keys never appear in logs, exceptions or messages.** Use `masked()`;
   errors carry a `kind` and a user-facing sentence, never the key.
2. **Every user-facing string goes through `tr()`** with both `en` and `pt-BR`
   (tests enforce identical keys and placeholders). Slash-command names and
   descriptions go through `L()` and `PT_BR` (also enforced).
3. **Tests use the fake EpidBot and the Discord stand-ins.** The fake mirrors
   the real server's behaviour; do not bend it to make the code pass.
4. **Nothing waits on the event loop's thread**: storage is aiosqlite, HTTP is
   aiohttp, and Discord's rate limits are left to discord.py.
5. Keep `ty` clean without new ignores; the existing ones each say why.

## Testing recipes

```python
# A turn EpidBot scripts itself
async def slow(ctx):
    await ctx.send("tool_start", {"tool_name": "download"})
    await ctx.cancelled.wait()  # until the bot sends `cancel`
    await ctx.send("cancelled")


fake.on_turn = slow  # knobs: fake.fail_once, fake.rate_limit_once,
# fake.ws_close_code, fake.stale_chatter, fake.add_plot

# A message or a slash command
await cog.on_message(Incoming("dengue in RJ", channel=dm))
await run(cog.ask_command, actor, prompt="dengue in RJ", ephemeral=True)
await until(lambda: said(channel, "Dengue cases"))  # eventually, within 5 s
```

## Style

- Python 3.12: `X | None`, f-strings, dataclasses for small records,
  `Protocol` at the seams, `from __future__ import annotations` where a class
  refers to itself.
- ruff selects `E, F, I, UP, B, SIM`; lines are at most 100 characters. The
  translation tables keep one sentence per line.
- A docstring says what a unit does in one line and then the constraints it
  honours; comments say *why*, especially next to a Discord or EpidBot limit.
- The README is for people running and using the bot; this file is for whoever
  changes it.

## graphify

This project has a knowledge graph at `graphify-out/` (gitignored; rebuilt with
`graphify extract .`).

- When `graphify-out/graph.json` exists, run `graphify query "<question>"` before
  the first grep, search or source-file read for a codebase question, and put this
  rule in every subagent prompt that explores code. Read raw files only for lines
  the graph or an earlier read already located. `graphify path "<A>" "<B>"` for
  relationships, `graphify explain "<concept>"` for focused concepts, and
  `graphify def|callers|callees NAME` for file:line lookups.
- After modifying code, run `graphify update .` to keep the graph current
  (AST-only, no API cost). A full semantic re-extract is
  `graphify extract . --backend deepseek` (the auto-detected gemini backend
  returns 400 on this repo's docs).
- Read `graphify-out/GRAPH_REPORT.md` only for broad architecture review, or when
  query/path/explain do not surface enough context.
