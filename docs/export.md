[← Rich Messages](rich-messages.md) · [Back to README](../README.md) · [Triggers →](triggers.md)

# Exporting a Chat

`telegram_export` saves every message of a chat, oldest first, into one `result.json` and its attachments into `files/<kind>/`, then packs both into `export.zip`. It runs in the background on its own connection (an in-memory copy of the session), so other tools keep working, and it survives the 10-minute call limits of MCP gateways.

```json
{"name": "telegram_export", "arguments": {"target": "@some_channel", "media": "all", "max_file_mb": 500}}
{"name": "telegram_export_status", "arguments": {"job": "20261201-120000-a1b2c3"}}
```

```sh
curl -fsS -H "Authorization: Bearer $TOKEN" -o export.zip "<archive_url>"
```

| Option | Meaning |
|---|---|
| `media` | `all` (default), `none` (text only), or a comma list: `photo,video,gif,video_note,voice,audio,sticker,document` |
| `max_file_mb` | Skip larger attachments (recorded as `"skipped": "too_large"`) |
| `after`, `before` | Limit to a period (ISO dates; no offset = UTC) |
| `archive: false` | No zip; fetch `result.json` and files one by one from `files_dir_url` |
| `keep_files: true` | Keep `files/` next to the zip |
| `transcribe: true` | Add Telegram's transcription to voice and video messages (stops if free weekly quota is exhausted) |
| `webhook_url` | Optional allowlisted `http(s)` URL (`TG_WEBHOOK_ALLOW_HOSTS`) to receive `export.done`, `export.failed`, or `export.cancelled` when the job finishes |

`result.json` layout:

```json
{
  "format": "telegram-user-mcp/export-1",
  "chat": {"id": -1001234567890, "title": "Some channel", "username": "some_channel", "type": "Channel"},
  "exported_at": "2026-12-01 12:00:00+00:00",
  "filters": {"after": null, "before": null, "media": ["photo", "video"], "max_file_mb": 500, "topic_id": null},
  "messages": [
    {"id": 1, "date": "2024-03-01 09:00:00+00:00", "sender_id": -1001234567890, "sender": "Some channel",
     "text": "Hello", "views": 1200, "media_type": "photo",
     "entities": [{"type": "Url", "offset": 0, "length": 5, "url": null}],
     "file": {"size": 183422, "mime_type": "image/jpeg", "path": "files/photo/1_photo.jpg"}}
  ],
  "summary": {"messages": 1, "files": 1, "bytes": 183422, "files_skipped": 0, "file_errors": 0,
              "status": "done", "error": null, "complete": true}
}
```

The file is written as a stream, so even a cancelled or failed export leaves valid JSON (`summary.complete` is `false`). A failed attachment is recorded as `"error"` and the export goes on. Flood waits up to 15 minutes are slept through automatically. Exports are deleted with the rest of the outbox after `TG_OUTBOX_TTL_HOURS`; a running export is never purged. Restarting the server stops a running export (status `interrupted`): start a new one.

When `webhook_url` is set, the URL is validated against `TG_WEBHOOK_ALLOW_HOSTS` before the job starts. On completion, the exporter sends `export.done`, `export.failed`, or `export.cancelled` with job metadata (`job`, `status`, `chat`, `messages`, `files`, `bytes`, `started_at`, `finished_at`, `error`, plus `result_url`/`archive_url` in HTTP mode or `result_path`/`archive_path` in local mode) and records the delivery outcome under `webhook_delivery` in `progress.json` without failing the export if webhook delivery fails.

From the command line: `venv/bin/python client/tg.py export @some_channel --job-dir /tmp/export --media none`.

## See Also

- [Tools](tools.md) — Every tool, targets, files, scheduling, transcription, skills
- [Webhooks](webhooks.md) — Multi-level webhooks, signing, allowlists, and delivery history
- [Configuration](configuration.md) — Environment variables
