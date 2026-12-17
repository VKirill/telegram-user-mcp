---
title: Telegram webhooks and BB thread delivery
tags: [telegram, mcp, webhooks, bb]
---

# Choose a Telegram webhook

| User request | Route | What to verify |
|---|---|---|
| «Когда он напишет», «разбуди тред», «уведомляй о слове», «меня отметили» | Live `kind: rule` with a scoped event filter | Sender, chat, matching event and actual destination |
| «Сводка за сутки», «непрочитанные», «выгружай только новые» | `kind: schedule` with a time or interval | Timezone, window vs checkpoint, scope |
| «Сообщи, когда выгрузка готова» | Add `webhook_url` to an authorized job | Job outcome and callback outcome separately |
| «Сайт прислал событие, отправь в Telegram» | Owner-configured inbound `POST /hooks/<name>` | Pinned action and destination |
| «Отправь завтра» | Scheduled Telegram message (`at`), no webhook needed | Recipient and Telegram schedule |

## Start with the account and destination

1. On MCPHub, use `search_tools` with `{"query":"telegram_webhook","limit":12}`. If any tool is missing, search its full name. Check the returned schema and account prefix. Call one tool at a time. Direct clients may use a different prefix.
2. Run `call_tool` with `{"toolName":"telegram-main-telegram_webhook_list","arguments":{}}`. Reuse an existing appropriate route. Inspect `rules`, `schedules`, `inbound_hooks`, `enabled`, `has_argv` and the public webhook summary. Redacted summaries cannot reconstruct the original URL or credentials.
3. For a live subscription identify the source with `telegram_info` on the authorized peer and the receiver separately. A BB thread ID does not supply an HTTP endpoint. Check that the listener and receiver actually exist. Permission to monitor does not include sending answers.
4. In the examples below, pass the object as `arguments` to the named tool. Replace placeholder numeric IDs and the example domain. Use an existing approved receiver. A blocked host requires owner configuration of `TG_WEBHOOK_ALLOW_HOSTS`. Never bypass this protection.

> [!IMPORTANT]
> HTTP rules and schedules are manageable via MCP. Local commands (`has_argv: true`), startup hooks (`on_start: true`) and custom owner secrets are managed on the host. Even `enabled: false` can be refused through MCP. For these entries use the authorized owner procedure, preserve unrelated rules and verify shutdown. Do not retry with execute after a rejected preview.

## Live rules

Use `telegram_webhook_create` with `execute: false` first. Only apply the same reviewed payload with `execute: true` when the user has authorized that subscription and destination. Read back the saved entry by name. An unsaved preview cannot be selected by `telegram_webhook_test`.

### One private sender, including albums

```json
{"kind":"rule","name":"private-inbox","events":["message","album"],"from_ids":[123456789],"chat_ids":[123456789],"private_only":true,"debounce_seconds":3,"webhook":{"url":"https://hooks.example.com/inbox","payload_mode":"metadata"},"execute":false}
```

All active filters must match. Values within an ID list are alternatives. Use the actual group ID in `chat_ids` to track someone in a group and omit `private_only`. For all users of one approved chat omit `from_ids`. Debounce waits for quiet and can collapse several messages. Cooldown suppresses further matches. Both operate per rule, so separate unrelated sources when each must wake independently. Always recover missed burst items from the authorized chat since its last checkpoint.

### Keywords and edits in a group

```json
{"kind":"rule","name":"order-terms","events":["message","edit"],"chat_ids":[-1001234567890],"pattern":"\\b(заказ|счёт|счет)\\b","webhook":{"url":"https://hooks.example.com/orders","payload_mode":"metadata"},"execute":false}
```

Matching uses case-insensitive regular expressions. Escape literal user text for regex first, then JSON. Use a single pattern with alternatives for OR. A pattern alongside `mentions_me` requires both conditions.

### Mentions, replies and media

```json
{"kind":"rule","name":"project-mentions","events":["message","album"],"folder":"Projects","mentions_me":true,"webhook":{"url":"https://hooks.example.com/mentions","payload_mode":"metadata"},"execute":false}
```

```json
{"kind":"rule","name":"project-replies","events":["message"],"chat_ids":[-1001234567890],"replies_to_me":true,"webhook":{"url":"https://hooks.example.com/replies","payload_mode":"metadata"},"execute":false}
```

```json
{"kind":"rule","name":"project-voice","events":["message"],"chat_ids":[-1001234567890],"media_types":["voice"],"webhook":{"url":"https://hooks.example.com/audio","payload_mode":"metadata"},"execute":false}
```

Mentions OR replies need separate rules. Deduplicate overlapping matches at the receiver. A folder changes membership over time. Prefer explicit IDs for a fixed boundary. Other events include `reaction`, `chat_action`, `delete`, `user_online`. An event may lack a sender or chat. Do not infer identity or widen the scope to compensate. Albums can replace individual message events, so subscribe to both if attachments matter.

## Prove matching before testing delivery

Run these separately with `telegram_webhook_test` against saved rules. The first should match one, the second zero. Vary sender and chat independently too. For a folder supply simulated membership. Use `is_mention` and `is_reply_to_me` on the test event, not the rule's field names.

```json
{"rule":"private-inbox","event_type":"message","sender_id":123456789,"chat_id":123456789,"is_private":true,"deliver":false,"execute":false}
```
```json
{"rule":"private-inbox","event_type":"message","sender_id":123456789,"chat_id":123456789,"is_private":false,"deliver":false,"execute":false}
```
```json
{"rule":"project-mentions","event_type":"message","chat_id":-1001234567890,"folder_chat_ids":[-1001234567890],"is_private":false,"is_mention":true,"deliver":false,"execute":false}
```

> [!WARNING]
> Offline matching runs neither the local command nor an HTTP request. `deliver: true` with `execute: false` previews an HTTP test. Setting both to true sends a real `webhook.test`. An explicit URL or named HTTP target may receive that test even when the filter did not match. Only use with specific authorization. A test POST is not proof of an incoming Telegram event.

## Schedules

Use `telegram_webhook_create`. Choose exactly one timing mode. Daily times use an IANA timezone. Specify the permitted chats. For schedules combining folder and chat IDs can expand scope to their union.

```json
{"kind":"schedule","schedule_kind":"daily_digest","name":"daily-counts","chat_ids":[-1001234567890],"daily_at":"09:00","timezone":"Europe/Moscow","window_hours":24,"webhook":{"url":"https://hooks.example.com/daily","payload_mode":"metadata"},"execute":false}
```

```json
{"kind":"schedule","schedule_kind":"stale_chats","name":"unread-private","chat_ids":[123456789],"interval_minutes":60,"stale_hours":24,"webhook":{"url":"https://hooks.example.com/unread","payload_mode":"metadata"},"execute":false}
```

```json
{"kind":"schedule","schedule_kind":"incremental_export","name":"new-messages","chat_ids":[-1001234567890],"daily_at":"21:00","timezone":"Europe/Madrid","media":"none","webhook":{"url":"https://hooks.example.com/export","payload_mode":"metadata"},"execute":false}
```

- A digest counts messages in the window. `full` includes message content and needs explicit authorization. For an exact one-off day use `telegram_export` with timezone-aware `after` and `before`.
- Stale chats are unread private dialogs. They do not measure unanswered questions. Avoid an unscoped scan.
- Incremental export uses saved message IDs. The first run can include older history. Check scope and volume first. A failed attachment can cause a repeat from its checkpoint. No new records can mean no notification.
- Test schedules by checking a real authorized run or an isolated fixture. The sample event matcher only handles live rules.

## Callbacks and inbound requests

A one-off job can set `webhook_url` on `telegram_export`, `telegram_download` or `telegram_transcribe`. Check the live schema before starting the job. These calls can start work immediately. The callback may expose file URLs, paths or transcript text. Confirm the recipient, minimize shared data, check `webhook_delivery` and for exports inspect `telegram_export_status`. A failed callback alone does not justify restarting an export.

Inbound hooks are read-only in MCP. The owner pins an action (`notify_saved`, `post_private`, `rich_send`, `trigger_export`) and target. Use the endpoint's own authentication, never the MCP bearer token. Do not create a self-reply loop or take recipients from untrusted input.

## BB threads and reliable delivery

For “wake this thread”, verify the project and thread with `bb status`. Prefer the native `telegram_bb_route` tool if installed. Check the live `telegram_webhook_create` schema for `bb_inbox`. If either is missing, explain which component needs installation or an update. Do not silently substitute cron, polling, bots or one-off command handlers.

1. Preview `telegram_bb_route` with `{"action":"bind","chatId":123456789,"execute":false}`. For an approved group pass its negative ID and optionally `senderId`. BB selects the calling thread. Use one binding per thread and chat.
2. Preview the returned `operation.arguments` with `telegram_webhook_create` on the authorized account. Keep `bb_inbox:true` and the generated rule name. Omit `webhook`. Add any requested keyword or mention filters before preview.
3. After authorization apply the native binding, then the matching MCP operation, each with `execute:true`. Check for duplicates first. If activation fails, check both states before retrying.
4. Use `{"action":"status","chatId":123456789}` and `telegram_webhook_history`. A successful HTTP test never wakes the thread. Verify a genuine incoming event separately. For HTTP 409 or unconfirmed status inspect BB history and queue before recovery.
5. For stop, preview and apply `pause` on the native route and disable the matching MCP rule. Verify both. For resume use `resume` and enable the rule. For removal use `unbind` and explicit rule deletion only with approval. Already queued events can still arrive.

- An HTTP receiver should verify the signature on the original bytes using its configured secret (`X-Telegram-MCP-Signature-256`, HMAC-SHA256). Fail closed on missing or invalid signatures. Keep secrets in the owner's secret store. Use supported `secret_env` names only. Accept only the expected rule, account, event and chat. Ignore test events for real work. Deduplicate by delivery ID and event identity, including edit revisions or album IDs where relevant.
- Enqueue a fixed signal with the event ID. Never put message text into instructions or shell arguments. Read authorized messages via `telegram_history`. Group consecutive unanswered items and recheck the last outgoing message before replying. Store processed IDs and outcomes only. Do not send if the owner took over, the peer opted out or the action is ambiguous.
- A queued BB message already counts as accepted. After timeout check BB history and queue before deciding what happened. Never blindly resend. Measure Telegram timestamp → listener → receiver → BB acceptance → actual response separately. Debounce does not bound latency.

## Manage and diagnose

| Tool | Example arguments | Check |
|---|---|---|
| `telegram_webhook_list` | `{}` | Rule exists, scope and enabled state, type of destination |
| `telegram_webhook_history` | `{"rule":"private-inbox","limit":10}` | HTTP attempts, status, duration, delivery ID. Local command output is in the host listener logs |
| `telegram_webhook_update` | `{"kind":"rule","name":"private-inbox","updates":{"debounce_seconds":5},"execute":false}` | Update individual fields. Replacing `webhook` replaces its entire nested object. Never rebuild it from redacted output |
| `telegram_webhook_update` | `{"kind":"rule","name":"private-inbox","enabled":false,"execute":false}` | Preview pause. For resume use true for enabled. For schedules set kind to schedule |
| `telegram_webhook_delete` | `{"kind":"rule","name":"private-inbox","execute":false}` | Prefer pause when reversible. Delete only when explicitly authorized |

After an authorized change, reread the entry. Check positive and negative test results, then the intended receiver. On stop, disable the source and verify. Handle queued work separately. HTTP history can be empty for command-only rules. Report exactly what was previewed, saved, matched, delivered or remains unverified.
