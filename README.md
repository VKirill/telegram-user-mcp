# telegram-user-mcp

<p align="center"><img src="assets/preview.jpg" alt="One agent with many hands: search, history, send, schedule, protect, transcribe, export and Rich Messages" width="100%"></p>

An MCP server that lets AI agents work with **your own Telegram account** (not a bot): read and search chats, download attachments, and send text and files to private chats. Built on [Telethon](https://docs.telethon.dev/) (MTProto user API).

- 18 tools: status, dialogs, global search, chat history (period and text filters), chat info, download, send text, send files (albums, captions, thumbnails, voice messages), **Rich Messages** (headings, tables, collapsible details, formulas, galleries), **scheduled and repeating messages**, **protection from forwarding**, **Telegram's own voice transcription**, and **full chat export** to JSON with all attachments, like Telegram Desktop's "Export chat history".
- **Set up by your agent**: paste [one prompt](docs/agent-setup.md) into your coding agent and it installs, connects and checks everything; you only log in.
- Sending is **dry-run by default**: without `execute: true` a tool only shows the resolved recipient and files.
- Plain text and files go only to **private chats** (a user, or `me` for Saved Messages). Rich Messages go to any chat the account can write to, including groups and channels it manages.
- **Built-in agent guide**: the server sends usage instructions when a client connects, and [`skills/`](skills/) has ready-made agent skills that refer only to the tools, not to any local path.
- HTTP transport with a **required bearer token**, plus a small file-exchange endpoint so agents on other machines can upload files to send and fetch downloaded ones.
- Optional **incoming-message triggers**: run a command when a matching private message arrives.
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
MCP client ──HTTP + Bearer──▶ tg_mcp_http.py / tg_mcp.py ──▶ src/telegram_user_mcp/server_app ──runs──▶ client/tg.py ──▶ src/telegram_user_mcp/client_main (Telethon, one call = one process)
                                                                    │                                        │
                                                                    └── /files ◀──▶ outbox/ ◀────────────────┘ (uploads to send, downloads to fetch)

tg_triggers.py ── live updates ──▶ rules in triggers/<account>.json ──▶ your command
```

Each tool call runs `client/tg.py` in a separate process that takes an exclusive lock on the session, so calls are serialized and the session file is never written concurrently. The trigger listener uses an in-memory copy of the same auth key and never writes the session file.

## Documentation

| Guide | Description |
|-------|-------------|
| [Set Up with an AI Agent](docs/agent-setup.md) | Copy-paste prompt that makes your agent install everything |
| [Getting Started](docs/getting-started.md) | Manual install, login, run, connect, uninstall |
| [Tools](docs/tools.md) | Every tool, targets, files, scheduling, transcription, skills |
| [Rich Messages](docs/rich-messages.md) | Native Rich Messages: syntax, limits, reading |
| [Exporting a Chat](docs/export.md) | Background full-chat export and `result.json` format |
| [Triggers](docs/triggers.md) | Run commands on matching incoming messages |
| [Configuration](docs/configuration.md) | Environment variables |
| [Development](docs/development.md) | Code layout and running the tests |

## License

[MIT](LICENSE)
