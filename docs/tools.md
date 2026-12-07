[← Getting Started](getting-started.md) · [Back to README](../README.md) · [Rich Messages →](rich-messages.md)

# Tools

| Tool | What it does |
|---|---|
| `telegram_status` | Is the account logged in; user id, username, Premium |
| `telegram_dialogs` | List chats, groups and channels |
| `telegram_search` | Search all chats at once (`only_private` to skip groups and channels) |
| `telegram_history` | One chat's messages, newest first, with the buttons under each; `limit`, `search`, `after`, `before` |
| `telegram_info` | Details of a chat, channel or user |
| `telegram_download` | Attachments of a post (with `album`) or a chat's latest messages; returns `download_url` per file |
| `telegram_post` | Send text to a private chat, now or scheduled, optionally repeating or protected (dry-run unless `execute: true`) |
| `telegram_send_file` | Send up to 10 files to a private chat as one album, with caption and thumbnail, as a voice message, scheduled or protected (dry-run unless `execute: true`) |
| `telegram_export` | Export a whole chat in the background: `result.json` with every message plus attachments, packed into `export.zip` |
| `telegram_export_status` | Progress of an export and, when done, `archive_url` / `result_url`; without `job` lists recent exports |
| `telegram_export_cancel` | Stop a running export; what was exported so far stays valid |
| `telegram_scheduled` | List a chat's scheduled messages with send time and repeat period |
| `telegram_unschedule` | Cancel scheduled messages, or send them now (dry-run unless `execute: true`) |
| `telegram_transcribe` | Telegram's speech-to-text for a voice or video message |
| `telegram_rich_send` | Send a Rich Message written in rich Markdown or HTML (dry-run unless `execute: true`) |
| `telegram_rich_edit` | Replace the body of a Rich Message sent earlier (dry-run unless `execute: true`) |
| `telegram_click` | Press a button under a bot message: inline, reply keyboard or chat picker; returns the bot's answer and new messages (dry-run unless `execute: true`) |
| `telegram_edit` | Edit the text of your own message, or the caption of its photo, video or file; the attachment stays (dry-run unless `execute: true`) |

Targets: `@username`, `t.me/...` links (public `t.me/name/123`, private `t.me/c/ID/123`, forum topics), numeric ids, `me`. Invite links are never joined automatically.


## Sending files

The file must be in the server's outbox: upload it, then pass its name.

```sh
TOKEN=...   # the server's bearer token
curl -fsS -H "Authorization: Bearer $TOKEN" -T ./clip.mp4 http://127.0.0.1:12020/files/clip.mp4
```

```json
{"name": "telegram_send_file", "arguments": {"target": "@friend", "files": ["clip.mp4"], "caption": "Look", "delete_after": true, "execute": true}}
```

Or pass `url` with a direct http(s) link and the server downloads it. Videos are sent with a player (duration and size are read by `hachoir`); `as_document: true` sends a plain file. Files outside the outbox, including symlinks to the session, are rejected.

## Scheduling and protection

`telegram_post` and `telegram_send_file` accept:

| Option | Meaning |
|---|---|
| `at` | Send later instead of now: `online` (when the recipient comes online), `+30m`, `+2h`, `+3d`, or an ISO time (`2026-12-24T09:00:00+03:00`; no offset = UTC). Telegram itself delivers it, even if this server is down. |
| `repeat` | `daily`, `weekly`, `biweekly`, `monthly` (30 days), `quarterly` (91), `semiannual` (182), `yearly`: Telegram re-sends the message on this period after the first time. Needs `at`, Telegram Premium, and a single message (not an album). |
| `protect` | The recipient cannot forward or save the message or file. |

`telegram_scheduled` lists what is waiting; `telegram_unschedule` cancels it or sends it right away. Telethon 1.46 drops `noforwards` and the repeat period when sending files, so the client sets them on the raw request itself.

## Voice transcription

`telegram_transcribe` asks Telegram to turn a voice or video message into text. With Premium it is unlimited; without it Telegram allows a few short recordings per week, and the answer shows `trial_remains` and `trial_resets_at`. `telegram_export` with `transcribe: true` adds a `transcription` to every voice and video message, and stops asking once the free quota is used up. `telegram_status` shows whether the account has Premium.

## Fetching downloads

`telegram_download` saves into `outbox/downloads/<job>/` and returns a `download_url` per file:

```sh
curl -fsS -H "Authorization: Bearer $TOKEN" -o media.mp4 "<download_url>"
curl -fsS -H "Authorization: Bearer $TOKEN" -X DELETE http://127.0.0.1:12020/files/downloads/<job>
```

File endpoint rules: upload names are `[A-Za-z0-9._-]`, up to 150 characters, no folders; an existing file is kept unless `?overwrite=1`; up to 2000 MB per file; files older than `TG_OUTBOX_TTL_HOURS` (72) are deleted automatically.

## Agent skills

When a client connects, the server returns `instructions` with the rules agents need: dry-run first, which tool for which job, one call at a time. For agents that use skills, [`skills/`](../skills/) has two:

- [`telegram-user`](../skills/telegram-user/SKILL.md): reading, searching, exporting, downloading and sending through this server's tools.
- [`telegram-rich-messages`](../skills/telegram-rich-messages/SKILL.md): composing Rich Messages and sending them with `telegram_rich_send`.

They name only the tools, never a path or a host, so they work with any agent and any install. Copy the folders into your agent's skills directory (for example `~/.claude/skills/`).

## See Also

- [Rich Messages](rich-messages.md) — Native Rich Messages: syntax, limits, reading
- [Exporting a Chat](export.md) — Background full-chat export and result.json format
- [Getting Started](getting-started.md) — Manual install, login, run, connect, uninstall
