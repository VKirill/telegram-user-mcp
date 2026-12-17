# telegram-user-mcp

<p align="center"><img src="assets/preview.jpg" alt="One agent with many hands: search, history, send, schedule, protect, transcribe, export and Rich Messages" width="100%"></p>

An MCP server that lets AI agents work with **your own Telegram account** (not a bot): read and search chats, manage folders, topics, drafts, reactions, polls and Mini Apps, download attachments, and automate workflows via multi-level webhooks. Built on [Telethon](https://docs.telethon.dev/) (MTProto user API).

- **[BB Inbox](integrations/bb-plugin-telegram-inbox/README.md)** (optional) wakes a bound BB thread on signed Telegram events. The [agent recipes](skills/telegram-user/references/webhooks.md) cover matching, scheduling, callbacks and shutdown.
- **40 tools**: status, dialogs, chat folders, forum topics, global search, chat history (period/text filters + inline buttons), chat info, download, send text (`reply_to`), send files (albums, captions, thumbnails, voice messages, round **video notes**), **Rich Messages** (headings, tables, collapsible details, formulas, galleries), **scheduled and repeating messages**, **forward/delete/pin/mark-read**, **cloud drafts**, **reactions**, **polls/quizzes**, **Telegram Mini Apps** (`telegram_open_webapp`), **Telegram's own voice transcription**, **full chat export** to JSON with attachments, and **webhook CRUD/testing/history**.
- **Set up by your agent**: paste [one prompt](docs/agent-setup.md) into your coding agent and it installs, connects and checks everything; you only log in.
- **Dry-run by default**: mutating and credential-minting tools require `execute: true`; without it they only preview targets, parameters, or resolved buttons/options.
- **Works across any writable chat**: plain text, files, Rich Messages, scheduled actions, drafts, reactions and polls work in private chats, groups and channels the account can write to (protected by dry-run unless `execute: true`).
- **Built-in agent guide**: the server sends usage instructions when a client connects, and [`skills/`](skills/) has ready-made agent skills that refer only to the tools, not to any local path.
- HTTP transport with a **required bearer token**, a file-exchange endpoint (`/files`), and **multi-level webhooks** across 4 levels: realtime Telegram events, scheduled digests/exports, job completion callbacks (`webhook_url`), MCP rule management, and inbound HTTP hooks (`POST /hooks/<name>`).
- Small dependency list: Telethon plus `python-dotenv`, `cryptg` (fast encryption) and `hachoir` (media metadata).

> [!WARNING]
> This server acts as you. Anyone with the token can read your chats and write on your behalf. Bind it to `127.0.0.1` or a private network (VPN / WireGuard) only, keep the token secret, and review what your agents send. Automating a user account is subject to [Telegram's terms](https://core.telegram.org/api/terms); avoid bulk messaging.

## Quick Start

**With an AI agent.** Copy the prompt from [Set Up with an AI Agent](docs/agent-setup.md) into Claude Code, Codex or another agent that can run shell commands and connect MCP servers. It installs the server, connects the tools and skills and checks the result; you only create a Telegram app and run one login command in your own terminal.

**By hand** (Python 3.11+, Linux or macOS; on Windows use WSL):

```sh
git clone https://github.com/VKirill/telegram-user-mcp ~/telegram-user-mcp
cd ~/telegram-user-mcp
python3 -m venv venv && venv/bin/pip install -r requirements.txt
venv/bin/python client/tg.py login       # in your own terminal: api_id, api_hash, phone, code
claude mcp add --scope user telegram -- ~/telegram-user-mcp/venv/bin/python ~/telegram-user-mcp/tg_mcp.py
```

That is local mode (stdio, no token). Server mode over HTTP with a bearer token, services and other clients: [Getting Started](docs/getting-started.md).

## Example

Ask your agent "find the invoice Anna sent me", and it calls:

```json
{"name": "telegram_search", "arguments": {"query": "invoice", "only_private": true, "limit": 20}}
```

Then it reads the chat with `telegram_history`, downloads the file with `telegram_download`, and, after a dry run, replies with `telegram_post` and `execute: true`.

## How it works

```
MCP client ──HTTP + Bearer──▶ tg_mcp_http.py / tg_mcp.py ──▶ server_app ──runs──▶ client/tg.py (Telethon, one call = one process)
                                                                  │                     │
                                    POST /hooks/<name> ───────────┼── /files ◀──────▶ outbox/ (uploads, downloads, exports)
                                    (per-hook secret)             ▼
                                                        triggers/<account>.json (hot-reloaded)
                                                                  ▲
tg_triggers.py ── live updates & schedules ───────────────────────┴──▶ argv commands & allowlisted HTTPS webhooks (HMAC-SHA256)
```

Each tool call runs `client/tg.py` in a separate process that takes an exclusive lock on the session, so calls are serialized and the session file is never written concurrently. The trigger listener uses an in-memory copy of the same auth key and never writes the session file.

## Documentation

| Guide | Description |
|-------|-------------|
| [Set Up with an AI Agent](docs/agent-setup.md) | Copy-paste prompt that makes your agent install everything |
| [Getting Started](docs/getting-started.md) | Manual install, login, run, connect, uninstall |
| [Tools](docs/tools.md) | Every tool, targets, files, scheduling, transcription, skills |
| [Rich Messages](docs/rich-messages.md) | Native Rich Messages: syntax, limits, reading |
| [Exporting a Chat](docs/export.md) | Background full-chat export, `result.json` format, and callbacks |
| [Triggers](docs/triggers.md) | Incoming-event trigger rules and CLI simulation |
| [Webhooks](docs/webhooks.md) | Multi-level webhooks, scheduled digests, inbound HTTP hooks |
| [Configuration](docs/configuration.md) | Environment variables |
| [Development](docs/development.md) | Code layout and running the tests |

## License

[MIT](LICENSE)
