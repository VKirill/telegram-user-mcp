[← Configuration](configuration.md) · [Back to README](../README.md)

# Development

## Code layout

| Path | Role |
|---|---|
| `tg_mcp.py` | MCP server: tool list, JSON-RPC dispatch, stdio mode (local) |
| `tg_mcp_http.py` | HTTP mode: bearer auth, `/files` endpoint, outbox cleanup |
| `client/tg.py` | Telethon client run as a separate process for every tool call; also `login` |
| `tg_triggers.py` | Incoming-message trigger listener |
| `tests/`, `client/tests/` | Server and client unit tests (`unittest`) |
| `skills/` | Agent skills shipped to users |
| `examples/` | systemd and launchd units, MCP client config, trigger rules |

How the parts talk to each other: see [How it works](../README.md#how-it-works).

## Running the tests

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest discover -s tests -v
(cd client && ../.venv/bin/python -m unittest discover -s tests -v)
```

Tests mock Telegram entirely; they cover link parsing, export boundaries, rich messages, outbox restrictions, auth, the file endpoint (including path traversal and symlink escapes) and tool argument mapping.

CI runs both suites on Python 3.11–3.14 (`.github/workflows/ci.yml`).

## Quick Commands

The `Makefile` wraps the common steps (GNU Make, including the 3.81 that ships with macOS). It uses `venv/` by default; pass `VENV=.venv` for the layout above.

| Command | Description |
|---------|-------------|
| `make install` | Create the venv and install pinned dependencies |
| `make test` | Run server and client tests |
| `make ci` | Syntax check plus both test suites |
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
