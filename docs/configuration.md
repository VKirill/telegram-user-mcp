[← Webhooks](webhooks.md) · [Back to README](../README.md) · [Development →](development.md)

# Configuration

## Server, client, and webhook variables

| Variable | Default | Meaning |
|---|---|---|
| `TG_MCP_TOKEN` / `TG_MCP_TOKEN_FILE` | — | Bearer token (required; `TG_MCP_ALLOW_NO_AUTH=1` disables auth for local testing) |
| `TG_MCP_HOST`, `TG_MCP_PORT` | `127.0.0.1`, `12020` | Listen address |
| `TG_MCP_PUBLIC_URL` | `http://<host>:<port>` | Base URL put into `download_url` and tool descriptions |
| `TG_MCP_TOKEN_HINT` | generic text | How your agents obtain the token, shown in tool descriptions |
| `TG_ACCOUNT_DIR` | `main` | Account name |
| `TG_ROOT` | this folder | Install root |
| `TG_PRIVATE_DIR` | `<root>/accounts/<account>/private` | Session, credentials, webhook state, and delivery history |
| `TG_OUTBOX` | `<root>/outbox` | File exchange folder |
| `TG_OUTBOX_TTL_HOURS` | `72` | Auto-delete age for outbox files (`0` = never) |
| `TG_DEVICE_MODEL` | `telegram-user-mcp` | Device name shown in Telegram → Devices; keep it the same for the server and triggers |
| `TG_TIMEOUT` | `180` | Default per-call timeout, seconds |
| `TG_LOCK_WAIT` | `60` | How long a command waits in the queue while another one uses the account, seconds |
| `TG_LOG_LEVEL` | `WARNING` | Log level written to `stderr` (never logs message text or secrets) |
| `TG_SCRIPT` | `<root>/accounts/<account>/tg.py` if present, else `<root>/client/tg.py` | Path to the Telethon client launcher script |
| `TG_PYTHON` | `<root>/venv/bin/python` if present, else `sys.executable` | Python interpreter used to run `TG_SCRIPT` |
| `TG_TRIGGERS_FILE` | `<root>/triggers/<account>.json` | Path to the trigger rules and schedules JSON file |
| `TG_TRIGGER_TIMEOUT` | `60` | Timeout for each trigger `argv` command, seconds |
| `TG_WEBHOOK_ALLOW_HOSTS` | `""` (deny all) | Comma- or whitespace-separated allowlist of exact hosts or `*.domain.tld` wildcards for outbound webhooks |
| `TG_BB_WEBHOOK_URL` | unset | Optional fixed HTTPS endpoint for [BB Inbox](../integrations/bb-plugin-telegram-inbox/README.md). Configure on both the MCP server and listener |
| `TG_WEBHOOK_SECRET_BB_INBOX` | unset | Dedicated signing key of at least 32 characters for BB Inbox. Configure via the secret manager on both processes and in the plugin |
| `TG_WEBHOOK_SECRET` / `TG_WEBHOOK_SECRET_FILE` | — | Default HMAC-SHA256 signing secret (`TG_WEBHOOK_SECRET` overrides `TG_WEBHOOK_SECRET_FILE`; per-rule `secret_env` overrides both) |
| `TG_WEBHOOK_TIMEOUT` | `15` | Outbound webhook HTTP request timeout, seconds (`>= 1`) |
| `TG_WEBHOOK_RETRIES` | `3` | Maximum outbound webhook attempts on transient network errors, HTTP 429, or 5xx (`>= 0`) |
| `TG_WEBHOOK_HISTORY_LIMIT` | `200` | Maximum metadata records retained in `TG_WEBHOOK_HISTORY_FILE` (`>= 1`) |
| `TG_WEBHOOK_HISTORY_FILE` | `<private_dir>/webhook-deliveries.jsonl` | Mode `0o600` JSONL log of outbound webhook delivery metadata |
| `TG_INBOUND_HOOKS_FILE` | `<root>/triggers/<account>.inbound.json` | Owner-managed JSON config for `POST /hooks/<name>` inbound webhooks |

## Login and trigger child-process variables

- **Automated login** (`credentials.env` / `login.env`, see [Getting Started](getting-started.md)): `TG_API_ID`, `TG_API_HASH`, `TG_PHONE`, `TG_LOGIN_CODE`.
- **Exported to trigger `argv` commands** by `tg_triggers.py` (never message text): `TG_TRIGGER_RULE`, `TG_TRIGGER_EVENT`, `TG_TRIGGER_CHAT_ID`, `TG_TRIGGER_SENDER_ID`, `TG_TRIGGER_MESSAGE_ID`.

## See Also

- [Getting Started](getting-started.md) — Manual install, login, run, connect, uninstall
- [Webhooks](webhooks.md) — Multi-level webhooks, scheduled digests, inbound HTTP hooks
- [Triggers](triggers.md) — Incoming-event trigger rules and CLI simulation
- [Exporting a Chat](export.md) — Background full-chat export and result.json format
