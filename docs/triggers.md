[← Exporting a Chat](export.md) · [Back to README](../README.md) · [Webhooks →](webhooks.md)

# Triggers

`tg_triggers.py` keeps one live MTProto connection (using an in-memory copy of the session) and reacts to incoming Telegram events or scheduled jobs configured in `triggers/<account>.json` ([example](../examples/triggers.example.json)).

## Config formats

Both formats are supported for 100% backward compatibility:

- **Legacy JSON array:** `[ { ...rule... }, ... ]`
- **Structured object:** `{ "rules": [ ... ], "schedules": [ ... ] }`

Every rule must configure at least one of `argv` (local subprocess) or `webhook` (HTTP POST to an allowlisted URL). See [Webhooks](webhooks.md) for `webhook` targets, scheduled jobs (`schedules`), and inbound HTTP hooks.

## Realtime rule fields

| Field | Default | Meaning |
|---|---|---|
| `name` | required | Unique rule name for logs and webhook history |
| `enabled` | `true` | Set `false` to pause a rule without deleting it |
| `events` | `["message"]` | Event types: `message`, `album`, `edit`, `delete`, `reaction`, `chat_action`, `user_online` |
| `from_ids`, `chat_ids` | `[]` | Only these senders / chats (empty = any) |
| `private_only` | `false` | Only one-to-one private chats |
| `folder` | `null` | Match only chats belonging to this Telegram folder name or ID |
| `mentions_me` | `false` | Only messages that mention the account owner |
| `replies_to_me` | `false` | Only messages replying to the account owner |
| `media_types` | `[]` | Filter by media kind (e.g. `photo`, `video`, `voice`, `document`) |
| `pattern` | `null` | Case-insensitive regex on message text (required unless `events`, `mentions_me`, `replies_to_me`, or `media_types` is set) |
| `cooldown_seconds` | `0.0` | Minimum interval between fires of this rule |
| `debounce_seconds` | `0.0` | Wait for quiet window before firing (cancels pending burst events) |
| `on_start` | `false` | Fire once when `tg_triggers.py` starts |
| `argv` | `[]` | Command to run without a shell; receives `TG_TRIGGER_RULE`, `TG_TRIGGER_EVENT`, `TG_TRIGGER_CHAT_ID`, `TG_TRIGGER_SENDER_ID`, `TG_TRIGGER_MESSAGE_ID` (never message text) |
| `webhook` | `null` | HTTP target `{url, secret_env, payload_mode, headers}` (see [Webhooks](webhooks.md)) |

## CLI usage and offline testing

`tg_triggers.py` supports offline validation, event simulation, and one-shot schedule runs:

```sh
# Validate rules and schedules offline (exits 0 if valid, 1 on error)
venv/bin/python tg_triggers.py --validate

# Simulate a private event against configured rules without connecting to Telegram
venv/bin/python tg_triggers.py --simulate 123456789 "https://youtu.be/dQw4w9WgXcQ"
venv/bin/python tg_triggers.py --simulate 123456789 "edited text" --event edit --fire

# Run one named Level 2 scheduled digest/export job immediately and exit
venv/bin/python tg_triggers.py --run-schedule morning-digest
```

Logs contain rule names, event types, IDs, delivery outcomes, and exit codes only — never message text or secrets. Running rules hot-reload automatically within ~2 seconds when `triggers/<account>.json` changes (or immediately on `SIGHUP`).

> [!CAUTION]
> Never run the listener with a session copied to another machine: the same key used from two IPs at once is revoked by Telegram (`AUTH_KEY_DUPLICATED`).

## See Also

- [Webhooks](webhooks.md) — Multi-level webhooks, scheduled digests, HMAC verification, inbound HTTP hooks
- [Configuration](configuration.md) — Environment variables
- [Getting Started](getting-started.md) — Service units and setup
