# epidbot-discord

A Discord app for [EpidBot](https://github.com/Deeplearn-PeD/epidbot), the AI agent for
public-health data analysis. Ask EpidBot from Discord — in a direct message, with a slash
command, or by @mentioning the bot in a server — and follow the analysis as it runs: which
tool is working, what is left to do, download progress, and the answer as it is written.

It talks to EpidBot only through EpidBot's public API. Nothing in EpidBot changes.

- **Your own account.** Each Discord user connects their EpidBot account with an API key
  (`/epidbot link`). Questions use that account's quota, and the conversations show up in
  the EpidBot web app. A single shared account is available for personal use.
- **Conversations with context.** Follow-up messages continue the same EpidBot session.
- **Clarifying questions, answered in Discord.** Menus, a short form, or just typing the
  answer.
- **Plots as attachments**, tables rendered readably, long answers split to fit Discord.
- **Two languages for the bot** (English, Português do Brasil); EpidBot answers in English,
  Português do Brasil, Español, العربية or 中文.

## What it looks like

| Where you are | What starts a question | Where the answer goes |
|---|---|---|
| A direct message to the bot | Every message | The DM |
| Anywhere | `/epidbot ask` | A new public thread (servers) or the DM |
| A server channel | **@EpidBot** mention, or a reply to one of its messages | A new public thread |
| A thread the bot opened | Your plain messages (thread owner only) | That thread, same session |

If the bot is not allowed to create threads (or `THREAD_MODE=inline` is set), answers go to
the channel itself, with one EpidBot session per channel per user.

```
/epidbot ask    Ask a question (add ephemeral to keep the answer private)
/epidbot new    Start a fresh conversation here
/epidbot cancel Stop the current question
/epidbot status Your EpidBot account, this conversation's session and your quota
/epidbot locale The language EpidBot answers you in (default: your Discord language)
/epidbot history This conversation so far, as a Markdown file
/epidbot link   Connect your EpidBot account (paste an API key)
/epidbot unlink Disconnect your EpidBot account
/epidbot help   The short guide
```

Attach images (PNG, JPEG, WebP or GIF, up to 10 MB each, four per question) for EpidBot to
look at.

## How it works

```
 Discord message or slash command
        │
        ▼
 cogs ──▶ TurnCoordinator ──▶ one FIFO queue per EpidBot account
                                   │
                                   ▼
                             TurnRunner ──── WebSocket ───▶ EpidBot
                                   │
                                   ▼
                           status message ─▶ answer in Discord
```

EpidBot runs **one question at a time per account** — starting another cancels the first —
so the app queues questions per account instead of racing on the server. Extra questions
wait behind the running one ("Queued — position 1"), and the person who asked is told.

Each *conversation* — a DM, a bot-opened thread, or a channel for one user — is bound to one
EpidBot session, named `[Discord] <first question>`. Follow-ups keep the context. `/epidbot
new`, or seven days without a message, starts another session.

A question's life in Discord:

1. A **status message** appears at once ("Thinking…"). It shows the running tool, the
   to-do list, download progress and a preview of the answer, refreshed every few seconds.
2. If EpidBot asks a **clarifying question**, a message with one menu per question appears,
   plus *Type an answer* (a short form) and *Use defaults*. For a single question, typing
   your answer in the same conversation works too. Unanswered after about 4½ minutes,
   EpidBot proceeds with its defaults.
3. The status message is replaced by the **answer**: text (split where needed), plots as
   files, and a footer with the tokens used and a link to the session in the EpidBot web
   app.
4. `/epidbot cancel` stops a running or queued question.

The app keeps only a little local state in SQLite (see
[What is stored](#what-is-stored)); the conversation itself lives in EpidBot.

## Requirements

- An **EpidBot** account with a verified e-mail and **API access enabled** (an EpidBot
  admin does that), and an API key from EpidBot's *Settings → API Keys*.
- A **Discord application** with a bot — created in a few minutes, see below.
- Python 3.12+ with [uv](https://docs.astral.sh/uv/), or Docker.

## Setup

### 1. Create the Discord application

1. Open <https://discord.com/developers/applications> and choose **New Application**. On
   **General Information**, copy the **Application ID**.
2. Open **Bot** → **Reset Token** and copy the token. Treat it like a password.
3. On the same page, under **Privileged Gateway Intents**, switch on **Message Content
   Intent**. It is only needed to read plain replies inside the threads the bot opens.
4. Open **OAuth2 → URL Generator**. Tick the scopes `bot` and `applications.commands`, and
   the permissions *View Channels*, *Send Messages*, *Embed Links*, *Attach Files*, *Read
   Message History*, *Create Public Threads* and *Send Messages in Threads*. Then open the
   generated URL and pick your server.

   The same URL, filled in: `https://discord.com/oauth2/authorize?client_id=YOUR_APPLICATION_ID&scope=bot%20applications.commands&permissions=309237763072`

Without *Create Public Threads* the bot still works, answering in the channel.

### 2. Configure

```bash
cp .env.example .env
uv sync --frozen
uv run python -m epidbot_discord genkey     # prints a value for SECRET_KEY
```

Edit `.env`:

| Variable | Value |
|---|---|
| `DISCORD_TOKEN` | the bot token from step 2 |
| `DISCORD_APPLICATION_ID` | the application ID from step 1 |
| `SECRET_KEY` | the output of `genkey`; it encrypts the API keys users entrust to the bot |
| `DISCORD_DEV_GUILD_IDS` | your server's ID (right-click the server → *Copy Server ID*), so the slash commands appear there at once |

If you point the bot at a different EpidBot, set `EPIDBOT_API_URL` and `EPIDBOT_WEB_URL`
too. Every setting is listed under [Configuration](#configuration).

### 3. Check, then run

```bash
uv run python -m epidbot_discord check
uv run python -m epidbot_discord
```

`check` reports everything that is missing at once: configuration problems, whether Discord
accepts the token (and which bot it belongs to), and whether EpidBot answers.

Then, in Discord:

1. Send the bot a **direct message** with `/epidbot link` and paste your EpidBot API key.
   It is validated and stored encrypted. Linking from a server works too, but the reply —
   and anything you type into a form — travels through Discord either way.
2. Ask something: `/epidbot ask`, a DM, or **@mention** the bot in a channel.

Slash commands can take up to an hour to appear everywhere; in the servers listed in
`DISCORD_DEV_GUILD_IDS` they appear as soon as the bot has started (the log says
`Synced 1 command(s) and 9 sub-command(s) to guild …`).

### With Docker

```bash
cp .env.example .env        # then fill it in as above
mkdir -p data && sudo chown -R 10001:10001 data   # the container runs as this user
docker compose up -d --build
docker compose logs -f
```

The container publishes no port: the bot only makes outgoing connections. It is *healthy*
while it is logged in and its event loop is running, which it reports by touching
`data/heartbeat`. To run `check` inside the image:

```bash
docker compose run --rm epidbot-discord python -m epidbot_discord check
```

Stopping the container (`docker compose down`, a restart, a new deploy) is graceful: a
question in progress is cancelled on the EpidBot side before the process exits, and its
status message in Discord says so. If the process is killed outright instead, that message
is updated the next time the bot starts.

## Configuration

All settings come from the environment or a `.env` file (the environment wins). See
`.env.example` for the full annotated list.

| Variable | Default | Purpose |
|---|---|---|
| `DISCORD_TOKEN` | — | required |
| `DISCORD_APPLICATION_ID` | — | required |
| `DISCORD_GUILD_IDS` | empty: all servers | Comma-separated IDs of the servers allowed to use the bot. DMs always work. |
| `DISCORD_DEV_GUILD_IDS` | empty | Servers where slash commands are synced immediately (see above) |
| `EPIDBOT_API_URL` | `https://api.epidbot.kwar-ai.com.br` | The EpidBot API |
| `EPIDBOT_WEB_URL` | `https://epidbot.kwar-ai.com.br` | Where sessions open in a browser (`…/chat/<id>`); used for links |
| `EPIDBOT_API_KEY` | empty | One shared EpidBot account for everybody. Empty means each user links their own. |
| `EPIDBOT_CHAT_TRANSPORT` | `ws` | `rest` polls instead of streaming: no progress, questions or cancel; for networks that block WebSockets |
| `EPIDBOT_REQUEST_TIMEOUT_S` | `30` | Wait for one EpidBot HTTP request |
| `SECRET_KEY` | — | Fernet key (`genkey`); required unless `EPIDBOT_API_KEY` is set |
| `THREAD_MODE` | `auto` | `auto`: a public thread per question in servers. `inline`: answer in the channel. |
| `EPIDBOT_DEFAULT_LOCALE` | `en` | Answer language for people who have not picked one (`en`, `pt-BR`, `es`, `ar`, `zh-CN`) |
| `SESSION_IDLE_HOURS` | `168` | A conversation idle for this long starts a new session |
| `STATUS_EDIT_INTERVAL_S` | `5` | How often the status message is refreshed |
| `TURN_TIMEOUT_S` | `900` | Give up waiting for an answer after this long |
| `CLARIFICATION_TIMEOUT_S` | `280` | Give up waiting for the user's answer; EpidBot drops the question at 300 |
| `MAX_ANSWER_MESSAGES` | `6` | Beyond this many messages, the rest of an answer is attached as a file |
| `LIVE_PREVIEW` | `true` | Show the answer being written in the status message |
| `USER_COOLDOWN_S` | `5` | Minimum time between two questions started by one user |
| `STATE_DB_PATH` | `data/state.db` | Local state (mount a volume here) |
| `LOG_LEVEL` | `INFO` | `DEBUG` for more detail; `DISCORD_DEBUG=1` keeps discord.py at DEBUG |
| `HEARTBEAT_PATH` | empty: off | A file touched every `HEARTBEAT_INTERVAL_S` (default `30`) seconds while logged in |
| `DISCORD_API_URL` | `https://discord.com/api/v10` | Only `check` talks to Discord directly |

## What is stored

`STATE_DB_PATH` is one SQLite file with four small tables:

| Table | Contents |
|---|---|
| `accounts` | Per Discord user: the EpidBot username and plan, and the API key **encrypted with `SECRET_KEY`** |
| `conversations` | Which EpidBot session each Discord conversation uses |
| `inflight` | Questions currently queued or running, so a restart can account for them |
| `user_settings` | The answer language each user picked |

- The bot never shows an API key again: `/epidbot status` shows `ek_…` with the last four
  characters, and keys appear in no log or error message.
- Losing or changing `SECRET_KEY` makes the stored keys unreadable. The bot then unlinks
  everyone (with a log line), and they link again.
- Deleting the file forgets the links and the session bindings. Nothing is lost in
  EpidBot: users link again and their sessions are still in the web app.
- The Discord token is only ever read from the environment.

## Limits worth knowing

- **One question at a time per EpidBot account.** Using the same account elsewhere while a
  Discord question runs — in the web app, for instance — interrupts it here, and the bot
  says so.
- **Private answers.** `/epidbot ask` with `ephemeral` answers through the command itself,
  which Discord accepts for about 15 minutes. If the question took longer (typically after
  waiting in the queue), the answer continues in a direct message instead — which needs the
  user to accept DMs from members of that server.
- **Threads.** Only the person who opened a bot thread continues it by typing; others are
  pointed to `/epidbot ask`.
- **Shared-account mode** (`EPIDBOT_API_KEY`) puts everybody in one queue and on one quota.

## Troubleshooting

| Symptom | Look at |
|---|---|
| `Problems: …` from `check` | It lists everything at once: missing settings, a token Discord rejects, an unreachable EpidBot |
| The bot is online but slash commands are missing | Global sync takes up to an hour; add the server to `DISCORD_DEV_GUILD_IDS` and restart, and look for `Synced 1 command(s) and 9 sub-command(s)` in the log |
| The bot ignores plain messages inside a thread | *Message Content Intent* is off in the Developer Portal |
| The bot answers in your DMs; the log shows `Missing Access` | It cannot view or post in that channel: give its role the permissions from setup step 1, or check the channel's permission overwrites. Until then the conversation continues in your DMs; `/epidbot link` and `/epidbot status` work anywhere — their replies are private |
| "API access is not enabled for your EpidBot account" | An EpidBot admin has to enable API access for the account |
| "API key is no longer valid" right after linking worked | The deployment's auth layer doesn't accept API keys on the streaming endpoint yet — set `EPIDBOT_CHAT_TRANSPORT=rest`, which authenticates like any REST call and names the exact reason for every gate. Switch back to `ws` once the deployment accepts API keys on the stream |
| "Verify your e-mail address in EpidBot" | Chat needs a verified e-mail |
| "Your EpidBot API key is no longer valid" | `/epidbot link` again with a new key |
| "Interrupted — another message was sent from your EpidBot account" | The same EpidBot account was used elsewhere mid-question |
| "The bot is stopping, so this question was cancelled" | The bot was stopped or redeployed mid-question; ask again |
| "The bot restarted while this question was running" | The process died mid-question; the answer may still be in the session |
| The container is unhealthy | `docker compose logs`: is the token right, is there network access? |

Set `LOG_LEVEL=DEBUG` for details of every turn.

## Development

```bash
uv sync --frozen
uv run pytest -q                                   # no network: an in-process fake EpidBot
uv run ruff check . && uv run ruff format --check .
uv run ty check epidbot_discord
docker build -t epidbot-discord .                  # what CI also does
```

The tests cover the EpidBot client against a fake server, the queue and turn state machine,
rendering, every slash command and the chat listener, end to end from a Discord message to
the posted answer, the published command tree, settings and the command line.

[AGENTS.md](AGENTS.md) describes the layout, the design decisions and the conventions.

## Not yet built

Kept out of this first version, on purpose: scheduled report digests, uploading data files
as datasets, continuing a question in the background from Discord, thumbs-up/down feedback
(EpidBot's `complete` event carries no message id to attach it to), and an embedded
Discord Activity.

## License

MIT — see [LICENSE](LICENSE).
