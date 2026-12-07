[← Exporting a Chat](export.md) · [Back to README](../README.md) · [Configuration →](configuration.md)

# Triggers

`tg_triggers.py` keeps one live connection and runs a command when an incoming message matches a rule in `triggers/<account>.json` ([example](../examples/triggers.example.json)):

| Field | Meaning |
|---|---|
| `name` | Rule name for logs |
| `from_ids`, `chat_ids` | Only these senders / chats (empty = any) |
| `private_only` | Only one-to-one chats |
| `pattern` | Case-insensitive regex on the message text |
| `argv` | Command to run, without a shell; gets `TG_TRIGGER_RULE`, `TG_TRIGGER_CHAT_ID`, `TG_TRIGGER_SENDER_ID`, `TG_TRIGGER_MESSAGE_ID` in the environment, never the text |
| `on_start` | Also fire once when the listener starts (catch up after downtime) |

Logs contain rule names, ids and exit codes only. Test without Telegram: `venv/bin/python tg_triggers.py --simulate <sender_id> "<text>" [--fire]`.

> [!CAUTION]
> Never run the listener with a session copied to another machine: the same key used from two IPs at once is revoked by Telegram (`AUTH_KEY_DUPLICATED`).

## See Also

- [Configuration](configuration.md) — Environment variables
- [Getting Started](getting-started.md) — Manual install, login, run, connect, uninstall
