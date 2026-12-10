[← Configuration](configuration.md) · [Back to README](../README.md)

# Development

## Code layout

The codebase uses a Structured Modules (Technical Layer) layout under `src/telegram_user_mcp/`, with thin root launchers (`<= 35` lines) for backward compatibility:

```
tg_mcp.py                  # Thin stdio MCP launcher -> server_app.main_stdio
tg_mcp_http.py             # Thin HTTP MCP launcher -> server_app.main_http
tg_triggers.py             # Thin trigger listener launcher -> triggers.commands.main
client/tg.py               # Thin Telethon CLI launcher -> client_main.main
src/telegram_user_mcp/
├── server_app.py          # MCP server wiring, tool registry, stdio/HTTP entry points
├── client_main.py         # Telethon CLI entry point and subcommand dispatch
├── account/               # Account status, login, dialogs, info, folders, topics, plus search/history MCP tool specs
├── messaging/             # Client search/history reads, rich messages, edit, click, actions, drafts, reactions, polls, Mini Apps
├── files/                 # Outbox-restricted file sends (albums, voice, video notes) and media downloads
├── export/                # Background full-chat export job and completion webhooks
├── triggers/              # Realtime events, scheduled digests, MCP webhook CRUD tools (tools.py), inbound hooks
│   └── (each feature has models.py, gateway.py, services.py, commands.py, and tools.py where exposed over MCP)
└── infrastructure/        # Shared config, CLI/output/logging helpers, errors, outbox, webhooks.py, client_process, mcp/, telegram/
tests/                     # Unified unittest suite (including tests/test_architecture.py)
skills/                    # Agent skills shipped to users
examples/                  # systemd and launchd units, MCP client config, trigger rules
```

### Dependency rules

- **Layering inside a feature:** `commands.py` → `services.py` → `gateway.py` (all may import `models.py`). `models.py` stays free of Telethon and I/O.
- **Server / client isolation:** `server_app.py`, `*/tools.py`, `infrastructure/mcp/*`, and `infrastructure/client_process.py` never import `telethon`, `gateway.py`, or `services.py`.
- **Infrastructure & cross-module:** `infrastructure/` does not import feature modules; cross-module imports go through package `__init__.py` public APIs.
- **Verification:** `tests/test_architecture.py` enforces these import and layering rules automatically.

How the parts talk to each other: see [How it works](../README.md#how-it-works).

## Running the tests

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest discover -s tests -t . -v
```

Tests mock Telegram entirely; they cover link parsing, export boundaries, rich messages, outbox restrictions, auth, the file endpoint (including path traversal and symlink escapes), tool argument mapping, and architectural boundaries (`tests/test_architecture.py`).

CI runs the test suite on Python 3.11–3.14 (`.github/workflows/ci.yml`).

## Quick Commands

The `Makefile` wraps the common steps (GNU Make, including the 3.81 that ships with macOS). It uses `venv/` by default; pass `VENV=.venv` for the layout above.

| Command | Description |
|---------|-------------|
| `make install` | Create the venv and install pinned dependencies |
| `make test` | Run the unified unittest suite (`tests/`) |
| `make ci` | Syntax check (`compileall`) plus the unified test suite |
| `make login` | Interactive Telegram login (your own terminal) |
| `make status` | Is the account logged in |
| `make token` | Create `private/mcp-token` if missing (never printed) |
| `make run` | Start the HTTP server on `TG_MCP_HOST:TG_MCP_PORT` |
| `make health` | Check a running HTTP server |
| `make clean` | Remove Python caches |

Run `make help` for all available targets.

## See Also

- [Configuration](configuration.md) — Environment variables
- [Tools](tools.md) — Every tool, targets, files, scheduling, transcription, skills
