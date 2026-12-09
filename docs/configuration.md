[← Triggers](triggers.md) · [Back to README](../README.md) · [Development →](development.md)

# Configuration

| Variable | Default | Meaning |
|---|---|---|
| `TG_MCP_TOKEN` / `TG_MCP_TOKEN_FILE` | — | Bearer token (required; `TG_MCP_ALLOW_NO_AUTH=1` disables auth for local testing) |
| `TG_MCP_HOST`, `TG_MCP_PORT` | `127.0.0.1`, `12020` | Listen address |
| `TG_MCP_PUBLIC_URL` | `http://<host>:<port>` | Base URL put into `download_url` and tool descriptions |
| `TG_MCP_TOKEN_HINT` | generic text | How your agents obtain the token, shown in tool descriptions |
| `TG_ACCOUNT_DIR` | `main` | Account name |
| `TG_ROOT` | this folder | Install root |
| `TG_PRIVATE_DIR` | `<root>/accounts/<account>/private` | Session and credentials |
| `TG_OUTBOX` | `<root>/outbox` | File exchange folder |
| `TG_OUTBOX_TTL_HOURS` | `72` | Auto-delete age for outbox files (`0` = never) |
| `TG_DEVICE_MODEL` | `telegram-user-mcp` | Device name shown in Telegram → Devices; keep it the same for the server and triggers |
| `TG_TIMEOUT` | `180` | Default per-call timeout, seconds |
| `TG_LOCK_WAIT` | `60` | How long a command waits in the queue while another one uses the account, seconds |
| `TG_LOG_LEVEL` | `WARNING` | Log level written to `stderr` (never logs message text or secrets) |
| `TG_SCRIPT` | `<root>/accounts/<account>/tg.py` if present, else `<root>/client/tg.py` | Path to the Telethon client launcher script |
| `TG_PYTHON` | `<root>/venv/bin/python` if present, else `sys.executable` | Python interpreter used to run `TG_SCRIPT` |
| `TG_TRIGGERS_FILE` | `<root>/triggers/<account>.json` | Path to the trigger rules JSON file |
| `TG_TRIGGER_TIMEOUT` | `60` | Timeout for each trigger action command, seconds |

## See Also

- [Getting Started](getting-started.md) — Manual install, login, run, connect, uninstall
- [Triggers](triggers.md) — Run commands on matching incoming messages
- [Exporting a Chat](export.md) — Background full-chat export and result.json format
