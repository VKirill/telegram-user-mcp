[← Getting Started](getting-started.md) · [Back to README](../README.md) · [Rich Messages →](rich-messages.md)

# Tools

| Tool | What it does |
|---|---|
| `telegram_status` | Is the account logged in; user id, username, Premium |
| `telegram_dialogs` | List chats, groups and channels |
| `telegram_search` | Search all chats at once (`only_private` to skip groups and channels) |
| `telegram_history` | One chat's messages, newest first, with the buttons under each; `limit`, `search`, `after`, `before` |
| `telegram_info` | Details of a chat, channel or user |
| `telegram_download` | Attachments of a post (with `album`) or a chat's latest messages; returns `download_url` per file; optional `webhook_url` callback |
| `telegram_post` | Send text to any writable chat (user, group, channel, or `me`), now or scheduled, optionally repeating, protected, or as a `reply_to` (dry-run unless `execute: true`) |
| `telegram_send_file` | Send up to 10 files to any writable chat as an album, or one `voice` / round `video_note`, with caption, thumbnail, `reply_to`, scheduled or protected (dry-run unless `execute: true`) |
| `telegram_scheduled` | List a chat's scheduled messages with send time and repeat period |
| `telegram_unschedule` | Cancel scheduled messages, or send them now (dry-run unless `execute: true`) |
| `telegram_transcribe` | Telegram's speech-to-text for a voice or video message; optional `webhook_url` callback |
| `telegram_edit` | Edit the text of your own message, or the caption of its photo, video or file; the attachment stays (dry-run unless `execute: true`) |
| `telegram_click` | Press a button under a bot message: inline, reply keyboard or chat picker; returns the bot's answer and new messages (dry-run unless `execute: true`) |
| `telegram_rich_send` | Send a Rich Message written in rich Markdown or HTML, optionally with `reply_to` (dry-run unless `execute: true`) |
| `telegram_rich_edit` | Replace the body of a Rich Message sent earlier (dry-run unless `execute: true`) |
| `telegram_export` | Export a whole chat in the background: `result.json` with attachments packed into `export.zip`; optional `webhook_url` callback |
| `telegram_export_status` | Progress of an export and, when done, `archive_url` / `result_url`; without `job` lists recent exports |
| `telegram_export_cancel` | Stop a running export; what was exported so far stays valid |
| `telegram_folders` | List Telegram chat folders (dialog filters) and their included/excluded chat IDs |
| `telegram_topics` | List forum topics in a supergroup/forum chat, optionally filtered by `query` |
| `telegram_forward` | Forward 1–100 messages between chats, with `drop_author`, `drop_media_captions`, `noforwards` (dry-run unless `execute: true`) |
| `telegram_delete` | Delete 1–100 messages in a chat, for everyone (`revoke: true`, default) or self only (dry-run unless `execute: true`) |
| `telegram_pin` | Pin or unpin (`unpin: true`) a message in a chat (dry-run unless `execute: true`) |
| `telegram_mark_read` | Mark messages as read up to `max_id` or clear unread mentions/reactions (dry-run unless `execute: true`) |
| `telegram_drafts` | List all saved cloud message drafts across chats |
| `telegram_draft_save` | Save or clear (`clear: true`) a cloud draft in a chat, optionally with `reply_to` and `no_webpage` (dry-run unless `execute: true`) |
| `telegram_react` | Add or remove (`remove: true`) an emoji reaction on a message, optionally `big` (dry-run unless `execute: true`) |
| `telegram_reactions` | List users/chats who reacted to a message, optionally filtered by `emoji` |
| `telegram_poll_create` | Create a poll or quiz (2–10 options, `multiple_choice`, `quiz`, `correct_option`, `public_voters`) (dry-run unless `execute: true`) |
| `telegram_poll_vote` | Vote in a poll by 0-based `option_indices` or exact `option_texts` (dry-run unless `execute: true`) |
| `telegram_poll_results` | Fetch current vote counts and options for a poll message |
| `telegram_open_webapp` | Request a signed Telegram Mini App launch URL (`button`, `main`, `app`, or `simple` mode) (dry-run unless `execute: true`) |
| `telegram_webhook_list` | List realtime trigger rules, scheduled jobs, and read-only inbound hook summaries |
| `telegram_webhook_create` | Preview a realtime rule or scheduled job. For [BB Inbox](../integrations/bb-plugin-telegram-inbox/README.md) use the native BB tool `telegram_bb_route` first and pass its `bb_inbox: true` arguments. Apply with `execute: true` |
| `telegram_webhook_update` | Update fields or toggle `enabled` on a named rule or schedule (dry-run unless `execute: true`) |
| `telegram_webhook_delete` | Delete a named rule or schedule from `triggers/<account>.json` (dry-run unless `execute: true`) |
| `telegram_webhook_test` | Match a sample event offline against rules, or deliver a `webhook.test` POST with `deliver: true, execute: true` |
| `telegram_webhook_history` | Read recent metadata-only webhook delivery records from `webhook-deliveries.jsonl` |

Targets: `@username`, `t.me/...` links (public `t.me/name/123`, private `t.me/c/ID/123`, forum topics), numeric ids, `me`. Invite links are never joined automatically.

## Sending files, replies, and video notes

Upload the file to the server's outbox first (or copy it into `outbox/` in local stdio mode), then pass its name:

```sh
TOKEN=...   # the server's bearer token
curl -fsS -H "Authorization: Bearer $TOKEN" -T ./clip.mp4 http://127.0.0.1:12020/files/clip.mp4
```

```json
{"name": "telegram_send_file", "arguments": {"target": "@friend", "files": ["clip.mp4"], "caption": "Look", "delete_after": true, "execute": true}}
```

- **Direct URL:** pass `url` with an `http(s)` link and the server downloads it itself. Files outside the outbox, including symlinks to the session, are rejected.
- **Video vs document vs voice vs video note:** videos are sent with a player (`hachoir` reads duration and dimensions); `as_document: true` sends a plain file; `voice: true` sends one audio file as a voice message; `video_note: true` sends one square MP4 as a round video note (cannot be combined with `voice`, `as_document`, or multiple files).
- **Replies:** pass `reply_to` (integer message ID) on `telegram_post`, `telegram_send_file`, `telegram_rich_send`, or `telegram_draft_save` to reply to a specific message.

## Scheduling and protection

`telegram_post` and `telegram_send_file` accept:

| Option | Meaning |
|---|---|
| `at` | Send later instead of now: `online` (when the recipient comes online), `+30m`, `+2h`, `+3d`, or an ISO time (`2026-12-24T09:00:00+03:00`; no offset = UTC). Telegram itself delivers it, even if this server is down. |
| `repeat` | `daily`, `weekly`, `biweekly`, `monthly` (30 days), `quarterly` (91), `semiannual` (182), `yearly`: Telegram re-sends the message on this period after the first time. Needs `at`, Telegram Premium, and a single message (not an album). |
| `protect` | The recipient cannot forward or save the message or file. |

`telegram_scheduled` lists what is waiting; `telegram_unschedule` cancels it or sends it right away. Telethon 1.46 drops `noforwards` and the repeat period when sending files, so the client sets them on the raw request itself.

## Voice transcription

`telegram_transcribe` asks Telegram to turn a voice or video message into text. With Premium it is unlimited; without it Telegram allows a few short recordings per week, and the answer shows `trial_remains` and `trial_resets_at`. Pass `webhook_url` (an allowlisted URL in `TG_WEBHOOK_ALLOW_HOSTS`) to deliver a `transcribe.completed` callback when transcription finishes. `telegram_export` with `transcribe: true` adds a `transcription` to every voice and video message, and stops asking once the free quota is used up. `telegram_status` shows whether the account has Premium.

## Fetching downloads

`telegram_download` saves into `outbox/downloads/<job>/` and returns a `download_url` per file (or `downloaded_to` in local stdio mode). Pass `webhook_url` to receive a metadata-only `download.completed` callback once all files finish downloading:

```sh
curl -fsS -H "Authorization: Bearer $TOKEN" -o media.mp4 "<download_url>"
curl -fsS -H "Authorization: Bearer $TOKEN" -X DELETE http://127.0.0.1:12020/files/downloads/<job>
```

File endpoint rules: upload names are `[A-Za-z0-9._-]`, up to 150 characters, no folders; an existing file is kept unless `?overwrite=1`; up to 2000 MB per file; files older than `TG_OUTBOX_TTL_HOURS` (72) are deleted automatically.

## Folders, topics, actions, drafts, reactions, and polls

- **Folders and forum topics:** `telegram_folders` lists your dialog filters (useful for checking chat IDs or targeting a `folder` in webhook rules/schedules). `telegram_topics` lists forum topics in a supergroup/forum chat.
- **Chat actions:** `telegram_forward` forwards 1–100 messages across chats (supports `drop_author`, `drop_media_captions`, `noforwards`). `telegram_delete` (verifies every `message_id` belongs to the target chat before deleting and rejects `revoke: false` in channels/supergroups), `telegram_pin`, and `telegram_mark_read` all default to dry-run (`execute: true` required).
- **Cloud drafts (safe review flow):** use `telegram_draft_save` to stage a reply in a chat without sending it so the owner can review, edit, or send manually in Telegram; `telegram_drafts` lists existing drafts.
- **Reactions and polls:** `telegram_react` / `telegram_reactions` set, remove, or inspect emoji reactions. `telegram_poll_create` creates standard or quiz polls (2–10 options), `telegram_poll_vote` submits votes by `option_indices` or exact `option_texts`, and `telegram_poll_results` returns live counts.

## Mini Apps (`telegram_open_webapp`)

`telegram_open_webapp` requests a Telegram Mini App launch URL in one of 4 modes:

| Mode | Required parameters | Optional parameters | Meaning |
|---|---|---|---|
| `button` | `bot`, `peer`, `url` | `start_param`, `platform`, `compact` | Open a bot web app attached to a chat button (`RequestWebViewRequest`) |
| `main` | `bot` | `peer` (defaults to `bot`), `start_param`, `platform`, `compact` | Open the bot's main Mini App (`RequestMainWebViewRequest`) |
| `app` | `bot`, `peer`, `short_name` | `start_param`, `platform`, `compact` | Open a named direct-link Mini App (`RequestAppWebViewRequest`) |
| `simple` | `bot` | `url`, `platform` | Open a simple WebView URL for the bot (`RequestSimpleWebViewRequest`) |

Supported `platform` values: `web` (default), `weba`, `webk`, `android`, `ios`, `tdesktop`, `macos`, `unigram`.

**Browser automation workflow:** call `telegram_open_webapp` without `execute: true` first to validate parameters, then call with `execute: true` to mint the launch URL and pass it directly in memory to a browser automation tool (for example Playwright) to inspect or interact with the Mini App.

> [!CAUTION]
> The URL returned by `telegram_open_webapp` (`execute: true`) is signed with temporary `tgWebAppData` authentication credentials for your Telegram account. Treat it as a short-lived secret: the server never logs it or writes it to receipts, and you or your agent must never log, save to disk, commit, or share it.

## Webhooks and triggers

Use `telegram_webhook_list`, `telegram_webhook_create`, `telegram_webhook_update`, `telegram_webhook_delete`, `telegram_webhook_test`, and `telegram_webhook_history` to inspect (with secrets redacted), test, and manage realtime HTTP webhook rules and scheduled digests in `triggers/<account>.json` without manually editing JSON (`secret_env` over MCP is restricted to `TG_WEBHOOK_SECRET` / `TG_WEBHOOK_SECRET_<NAME>`; local subprocess `argv`, `on_start`, and custom `secret_env` entries remain owner-managed in the rules file and cannot be modified or deleted via MCP). Outbound webhooks require `TG_WEBHOOK_ALLOW_HOSTS`; see [Webhooks](webhooks.md) for all 4 levels, signing, and inbound HTTP hooks.

## Agent skills

When a client connects, the server returns `instructions` with the rules agents need: dry-run first, which tool for which job, one call at a time. For agents that use skills, [`skills/`](../skills/) has two:

- [`telegram-user`](../skills/telegram-user/SKILL.md): reading, searching, exporting, downloading, managing chats/polls/Mini Apps/webhooks, and sending through this server's tools.
- [`telegram-rich-messages`](../skills/telegram-rich-messages/SKILL.md): composing Rich Messages and sending them with `telegram_rich_send`.

They name only the tools, never a path or a host, so they work with any agent and any install. Copy the folders into your agent's skills directory (for example `~/.claude/skills/`).

## See Also

- [Rich Messages](rich-messages.md) — Native Rich Messages: syntax, limits, reading
- [Webhooks](webhooks.md) — Multi-level webhooks, scheduled digests, inbound HTTP hooks
- [Exporting a Chat](export.md) — Background full-chat export and result.json format
