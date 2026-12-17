[← Triggers](triggers.md) · [Back to README](../README.md) · [Configuration →](configuration.md)

# Webhooks

`telegram-user-mcp` supports webhooks across four levels, with fail-closed SSRF protection, HMAC-SHA256 signing, metadata-first payloads, and metadata-only delivery logging.

| Level | Component | Purpose |
|---|---|---|
| **1. Realtime events** | `tg_triggers.py` | Fire outbound HTTP webhooks (or `argv`) on live Telegram updates |
| **2. Scheduled digests** | `tg_triggers.py` | Periodic/daily digests, stale unread alerts, and incremental exports |
| **3. Job callbacks** | `telegram_export`, `telegram_download`, `telegram_transcribe` | Notify an allowlisted `webhook_url` when a job completes |
| **4. MCP CRUD & inbound hooks** | `telegram_webhook_*` + `POST /hooks/<name>` | Manage rules via MCP tools and accept authenticated external triggers |

## Native BB delivery

The optional [Telegram Inbox plugin](../integrations/bb-plugin-telegram-inbox/README.md) binds a live rule to a BB thread. Preview `telegram_bb_route` in that thread and pass the returned arguments to `telegram_webhook_create`. The top-level `bb_inbox:true` selects a fixed, signed metadata destination. Only one chat and message or album events are supported. See [agent examples](../skills/telegram-user/references/webhooks.md) for rule filters and shutdown.

## Level 1: Realtime Telegram event webhooks

In `triggers/<account>.json`, rules in `rules` subscribe to live MTProto updates via `events`:

| Event | Trigger source | Notes |
|---|---|---|
| `message` | Incoming `NewMessage` | Skips album items (`grouped_id`) when any enabled rule listens to `album` |
| `album` | Incoming `Album` | Fires once per media group with `message_ids` |
| `edit` | Incoming `MessageEdited` | Matches updated text/media |
| `delete` | `MessageDeleted` | Private/legacy deletions emit `chat_id: null` and `message_ids` |
| `reaction` | `UpdateMessageReactions` | Captures `reaction` (emoji, `custom:<id>`, or `paid`) and `sender_id` when available |
| `chat_action` | `ChatAction` | Joins, leaves, pins, title/photo changes (`action`) |
| `user_online` | `UserUpdate` | Online status updates (`online: true/false`, `is_private: true`) |

Rules can filter by `from_ids`, `chat_ids`, `private_only`, `folder` (resolved from Telegram for each matching event; a failed lookup authorizes no chats), `mentions_me`, `replies_to_me`, `media_types`, and `pattern`, and throttle bursts with `cooldown_seconds` and `debounce_seconds`. Reloading a changed, disabled or deleted rule cancels its pending deliveries and prevents retries; it cannot recall a request already sent.

## Level 2: Scheduled digests and exports

Entries under `schedules` run inside `tg_triggers.py` (or once via `tg_triggers.py --run-schedule <name>`) and persist watermarks (`last_run`, `last_message_ids`) in `<private_dir>/webhook-state.json` (mode `0o600`). Overlapping runs of the same schedule are skipped; different schedules keep independent checkpoints:

| `kind` | Schedule trigger | Behavior |
|---|---|---|
| `daily_digest` | `daily_at` (`HH:MM` + IANA `timezone`) or `interval_minutes` | Scans `chat_ids` / `folder` over `window_hours`, optionally filters by `pattern`, and reports counts (or messages in `full` mode) |
| `stale_chats` | `daily_at` or `interval_minutes` | Finds unread private dialogs whose `last_message_date` is older than `stale_hours`; dispatches only when `count > 0` |
| `incremental_export` | `daily_at` or `interval_minutes` | Exports messages newer than persisted `last_message_ids` into the configured outbox (`TG_OUTBOX`), under `exports/`, using `media`; a failed attachment is retried from its message on the next run; dispatches only when `total_messages > 0` |

### Example `triggers/<account>.json` with Level 1 + Level 2

```json
{
  "rules": [
    {
      "name": "vip-mentions",
      "enabled": true,
      "events": ["message", "album"],
      "folder": "Clients",
      "mentions_me": true,
      "cooldown_seconds": 30,
      "webhook": {
        "url": "https://hooks.example.com/telegram/mentions",
        "secret_env": "MY_WEBHOOK_SECRET",
        "payload_mode": "metadata"
      }
    }
  ],
  "schedules": [
    {
      "name": "morning-digest",
      "enabled": true,
      "kind": "daily_digest",
      "folder": "Clients",
      "daily_at": "09:00",
      "timezone": "Europe/Moscow",
      "window_hours": 24,
      "webhook": {
        "url": "https://hooks.example.com/telegram/digest",
        "secret_env": "MY_WEBHOOK_SECRET",
        "payload_mode": "metadata"
      }
    }
  ]
}
```

## Level 3: Job completion callbacks (`webhook_url`)

Pass `webhook_url` (must match `TG_WEBHOOK_ALLOW_HOSTS`) to:

- `telegram_export` — emits `export.done`, `export.failed`, or `export.cancelled` on finish and stores `webhook_delivery` in `progress.json`.
- `telegram_download` — emits `download.completed` with file metadata (`name`, `size`, `message_id`, `chat_id`, `kind`, plus `download_url` or `downloaded_to`) and appends `{"webhook_delivery": ...}`.
- `telegram_transcribe` — emits `transcribe.completed` with `target`, `message_id`, `pending`, `trial_remains`, `trial_resets_at`, `text` and adds `webhook_delivery` to the response.

## Level 4: MCP CRUD tools and inbound HTTP hooks

### MCP management tools

Agents can inspect, test, and edit `triggers/<account>.json` without direct file edits:

- `telegram_webhook_list` — returns `rules`, `schedules` (with only the webhook URL scheme, host, and port visible; header values and `secret_env` names are hidden; `has_argv` indicates a local command without exposing its arguments), and read-only `inbound_hooks` summaries (`name`, `enabled`, `action`, `target` — never secrets).
- `telegram_webhook_create`, `telegram_webhook_update`, `telegram_webhook_delete` — dry-run by default (`execute: true` writes atomically with `0o600` permissions under a read-modify-write file lock), validate rule/schedule identifiers, regexes, schedule bounds, and `TG_WEBHOOK_ALLOW_HOSTS`. MCP tools manage HTTP `webhook` rules and schedules only and restrict `secret_env` to `TG_WEBHOOK_SECRET` / `TG_WEBHOOK_SECRET_<NAME>`; local subprocess `argv`, `on_start`, and custom `secret_env` entries are owner-managed directly in `triggers/<account>.json` and cannot be modified or deleted via MCP.
- `telegram_webhook_test` — matches sample events offline against rules; with `deliver: true` and `execute: true`, sends a real `webhook.test` HTTP POST.
- `telegram_webhook_history` — reads recent metadata-only records from `webhook-deliveries.jsonl`.

### Inbound HTTP hooks (`POST /hooks/<name>`)

In HTTP mode, `tg_mcp_http.py` exposes `POST /hooks/<name>` authenticated independently of `TG_MCP_TOKEN` using owner-managed `TG_INBOUND_HOOKS_FILE` (`triggers/<account>.inbound.json`, see [`examples/inbound-hooks.example.json`](../examples/inbound-hooks.example.json)). Agents cannot modify inbound hook definitions through MCP tools; each hook pins its allowed `action` and `target`:

| `action` | Executed tool | Notes |
|---|---|---|
| `notify_saved` | `telegram_post` (`target: "me"`) | Sends rendered message to Saved Messages |
| `post_private` | `telegram_post` | Sends rendered message to pinned private `target` |
| `rich_send` | `telegram_rich_send` | Sends rendered rich Markdown to pinned `target` |
| `trigger_export` | `telegram_export` | Starts background export of pinned `target` with optional `media` |

Message templates use Python `string.Template` placeholders over flattened JSON payload keys (e.g. `$repo`, `$alert_severity`) and are capped at `max_chars` (up to `4000` characters). Requests must authenticate with either `X-Hook-Secret: <secret>` or `X-Hub-Signature-256: sha256=<hmac-sha256-hex>` configured via `secret_env` or `secret_file`.

## Payload schemas (`metadata` vs `full`)

`payload_mode` defaults to `"metadata"` so message bodies stay off external webhook receivers unless `"full"` is explicitly set:

- **Realtime `metadata`:** `rule`, `event_type`, `chat_id`, `sender_id`, `message_id`, `message_ids`, `is_private`, `media_type`, `is_mention`, `is_reply_to_me`, `reaction`, `action`, `online`, `date`.
- **Realtime `full`:** adds `text`, `chat_title`, `sender_username`.
- **Scheduled `daily_digest`:** `schedule`, `kind`, `generated_at`, `window_hours`, `total_messages`, `chats` (`chat_id`, `message_count`, `max_message_id`, plus `messages` in `full` mode).
- **Scheduled `stale_chats`:** `schedule`, `kind`, `generated_at`, `stale_hours`, `count`, `chats` (`chat_id`, `unread_count`, `last_message_date`, plus `title` and `username` in `full` mode).
- **Scheduled `incremental_export`:** `schedule`, `kind`, `generated_at`, `total_messages`, `total_files`, `exports` (`chat_id`, `min_id`, `max_id`, `checkpoint_id`, `count`, `files`, `file_errors`, `result_path`). `max_id` includes the last attempted message; `checkpoint_id` is the last fully saved message.
- **Export callback:** `job`, `status`, `chat`, `messages`, `files`, `bytes`, `started_at`, `finished_at`, `error`, plus `result_url`/`archive_url` (HTTP) or `result_path`/`archive_path` (local).

## Security, signing, and hot-reload

- **URL and header syntax:** use ASCII URLs with a DNS name or IP literal. Percent-encode spaces and non-ASCII path/query text; raw whitespace, controls and backslashes are rejected. Custom header values must be printable Latin-1.
- **SSRF allowlist (fail-closed):** outbound webhooks are blocked unless `TG_WEBHOOK_ALLOW_HOSTS` lists matching exact hosts (e.g. `hooks.example.com`) or single-level/subdomain wildcards (`*.example.com`). HTTP redirects are rejected, URLs containing embedded `user:pass@host` credentials are refused, and `Host`, framing, and hop-by-hop headers cannot be overridden by custom `webhook.headers` (`Host` is always derived from the validated URL).
- **HMAC-SHA256 signing:** every outbound POST includes `Content-Type: application/json`, `X-Telegram-MCP-Event`, `X-Telegram-MCP-Delivery` (UUID4), and—when a secret is resolved from `secret_env`, `TG_WEBHOOK_SECRET`, or `TG_WEBHOOK_SECRET_FILE`—`X-Telegram-MCP-Signature-256: sha256=<hex>`:

```python
import hashlib, hmac

def verify(raw_body: bytes, secret: str, header_sig: str) -> bool:
    expected = "sha256=" + hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode("ascii"), header_sig.strip().encode("utf-8"))
```

- **Retries and history:** transient network errors, HTTP `429`, and HTTP `5xx` are retried up to `TG_WEBHOOK_RETRIES` attempts with exponential backoff (`0.5s`, `1s`, `2s`, ..., capped at `30s`); other `3xx`/`4xx` responses fail without retry. Metadata-only records (`delivery_id`, `timestamp`, `rule`, `event`, `target_scheme`, `target_host`, `target_port`, `ok`, `status_code`, `attempts`, `duration_ms`, `error`) are written to `TG_WEBHOOK_HISTORY_FILE` (mode `0o600`, paths, query strings and fragments omitted, including when reading older records).
- **Hot-reload and backward compatibility:** `tg_triggers.py` checks `triggers/<account>.json` every 2 seconds (and on `SIGHUP`), validates before swapping, and keeps the last valid configuration if a reload fails to parse. Existing legacy JSON-array trigger files continue to work unchanged.

## See Also

- [Triggers](triggers.md) — Rule filter syntax, `argv` environment variables, and `--simulate`
- [Configuration](configuration.md) — All `TG_WEBHOOK_*` and `TG_INBOUND_HOOKS_FILE` variables
- [Tools](tools.md) — `telegram_webhook_*`, `telegram_export`, `telegram_download`, `telegram_transcribe`
