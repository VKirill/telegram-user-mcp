# AGENTS.md

> Project map for AI agents. Keep it up to date when the project structure changes significantly.

## Project Overview

An MCP server that lets AI agents work with the owner's own Telegram account (a user account over MTProto, not a bot): read, search, export, download and send as the user. Details: [.ai-factory/DESCRIPTION.md](.ai-factory/DESCRIPTION.md).

## Tech Stack

- **Programming language:** Python 3.11+
- **Framework:** none (standard library + Telethon for MTProto)
- **Database:** none (Telethon SQLite session file per account)
- **ORM:** none

## Project Structure

```
telegram-user-mcp/
├── tg_mcp.py              # MCP server: tool registry, JSON-RPC dispatch, stdio entry point
├── tg_mcp_http.py         # HTTP transport with bearer auth + /files outbox endpoint
├── tg_triggers.py         # Optional listener: runs commands on matching incoming messages
├── client/
│   ├── tg.py              # Telethon CLI; the only module that talks to Telegram
│   └── tests/             # Client unit tests (unittest)
├── tests/                 # Server and HTTP unit tests (unittest)
├── skills/                # Agent skills shipped to users (telegram-user, telegram-rich-messages)
├── examples/              # launchd/systemd units, MCP client config, triggers example
├── docs/                  # User documentation pages (linked from README)
├── assets/                # README images
├── .github/workflows/     # CI: tests on Python 3.11–3.14
├── Makefile               # install, test, ci, login, status, token, run, health, clean
├── requirements.txt       # Pinned runtime dependencies
└── README.md              # Landing page: features, quick start, docs index
```

Runtime folders created at install time and ignored by git: `accounts/<name>/private/` (session and credentials), `outbox/` (file exchange, downloads, exports), `triggers/*.json` (trigger rules), `venv/`.

## Key Entry Points

| File | Purpose |
|------|---------|
| `tg_mcp.py` | stdio MCP server (local mode); `TOOLS` list defines every MCP tool |
| `tg_mcp_http.py` | HTTP MCP server (server mode); requires `TG_MCP_TOKEN` |
| `client/tg.py` | argparse CLI run as a subprocess per tool call; also `login` in the owner's terminal |
| `tg_triggers.py` | Incoming-message trigger listener |
| `requirements.txt` | Telethon, python-dotenv, cryptg, hachoir |
| `.github/workflows/ci.yml` | Runs both unittest suites |

## Documentation

| Document | Path | Description |
|----------|------|-------------|
| README | README.md | Landing page: features, quick start, docs index |
| Set Up with an AI Agent | docs/agent-setup.md | Copy-paste agent setup prompt |
| Getting Started | docs/getting-started.md | Install, login, run, connect, uninstall |
| Tools | docs/tools.md | All tools, files, scheduling, transcription, skills |
| Rich Messages | docs/rich-messages.md | Rich Message syntax and limits |
| Exporting a Chat | docs/export.md | Background export and result.json format |
| Triggers | docs/triggers.md | Incoming-message trigger rules |
| Configuration | docs/configuration.md | Environment variables |
| Development | docs/development.md | Code layout and tests |
| Agent skills | skills/*/SKILL.md | How agents use the MCP tools (shipped to users) |

## AI Context Files

Files under `.ai-factory/` and `.claude/` are local to the maintainer's machine and ignored by git; they may be absent in a fresh clone.

| File | Purpose |
|------|---------|
| AGENTS.md | This file: project structure map |
| .ai-factory/DESCRIPTION.md | Project specification and tech stack |
| .ai-factory/ARCHITECTURE.md | Architecture: Structured Modules (Technical Layer); target layout and dependency rules |
| .ai-factory/rules/base.md | Detected coding conventions |
| .claude/skills/telethon-user-client/ | Telethon reference skill for agents editing `client/tg.py` |

## Agent Rules

- Never combine shell commands with `&&`, `||`, or `;` — execute each command as a separate call.
  - Wrong: `git checkout main && git pull`
  - Right: First `git checkout main`, then `git pull origin main`
- Run tests with `make test` (or `make ci` for syntax check + tests; add `VENV=.venv` if the venv lives there). Without Make: `python -m unittest discover -s tests -v` and, inside `client/`, the same command. Tests must never reach Telegram.
- Never run `make login` or `make run` on the owner's behalf: login needs the owner's terminal, and the server acts as the account.
- Never read, print or commit session files, credentials, login codes or tokens.
