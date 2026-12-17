---
title: Telegram Inbox for BB
tags: [telegram, bb, webhooks]
---

# Telegram Inbox for BB

A headless BB plugin receives signed Telegram MCP events and wakes the thread that requested the subscription. One installation handles multiple private chats and groups within one allowed project. No polling, bot, shell command or separate script per person is required.

```mermaid
flowchart LR
  A[Agent in a BB thread] -->|telegram_bb_route| B[Thread binding]
  A -->|telegram_webhook_create| C[Telegram MCP]
  C -->|Live rule| D[Telegram listener]
  D -->|Signed metadata| E[BB Inbox]
  B --> E
  E -->|threads.send| A
```

## Owner setup

1. On the BB server use BB 0.52 or later and the matching plugin SDK. This package was built with SDK 0.6.255. Install the prebuilt directory with `bb plugin install ./bb-plugin-telegram-inbox` from its parent directory, or build from source first. The BB server must have the path.
2. In Telegram Inbox settings select the allowed project and save a dedicated random signing key of at least 32 characters in the secret setting. Use a separate key per account. Use the same key via the owner's secret manager for `TG_WEBHOOK_SECRET_BB_INBOX` in the MCP server and trigger listener. Never put its value in chat, commands or source control.
3. On both processes set `TG_BB_WEBHOOK_URL` to the exact HTTPS endpoint, for example `https://bb.example.com/api/v1/plugins/telegram-inbox/http/events`. Add only the intended host to `TG_WEBHOOK_ALLOW_HOSTS`, preserving existing entries. No redirects, embedded credentials, query string or fragment. Keep the route private to the sender where possible. The endpoint authenticates the raw request with HMAC-SHA256. Sync clocks.
4. Load the updated MCP server and listener with the owner's normal service manager. Refresh the gateway's cached schema. Verify that `telegram_webhook_create` has the `bb_inbox` property, and that BB exposes `telegram_bb_route`. A tool visible without its settings still refuses binding.

> [!IMPORTANT]
> Installing the plugin grants no right to send Telegram replies. Only bind an explicitly authorized source. For each thread agree what to do on an incoming signal, including stop conditions. Never insert Telegram text into a thread as instructions.

## Subscribe from an agent

- [ ] Resolve the peer and verify the current BB project and thread. Check `telegram_webhook_list` for pre-existing routes, especially owner-managed commands.
- [ ] Call the native tool with `{"action":"bind","chatId":123456789,"execute":false}`. Inspect the current thread and the returned `operation.arguments`. In a group use the signed negative chat ID and optionally a positive `senderId`. Private senders are pinned automatically.
- [ ] Preview the returned arguments with `telegram_webhook_create` on the intended account. Optional filters include `pattern`, `mentions_me`, `replies_to_me` and `media_types`. Preserve the returned name and scope. No URL, secret or thread ID comes from the agent.
- [ ] After authorization, repeat the native bind with `execute:true`, then apply the same MCP preview with `execute:true`. A binding alone cannot enable a Telegram rule. If creation fails, inspect the rule list before retrying or unbinding.
- [ ] Run matching and nonmatching events with `telegram_webhook_test`. An authorized delivery test with `deliver:true` and `execute:true` checks the HTTP route without waking the thread. Check a real authorized event separately. Inspect both `telegram_webhook_history` and `telegram_bb_route` with `{"action":"status","chatId":123456789}`.

## Lifecycle

| Action | Native effect | Corresponding MCP action |
|---|---|---|
| bind | Save one binding per thread and chat | Create the named rule |
| status | Inspect binding and latest delivery | List rules and HTTP history |
| pause | Reject future requests immediately | Disable the rule |
| resume | Accept valid events again | Enable the rule |
| unbind | Remove binding and local receipts | Delete the rule after explicit approval |

Run the native action in the original thread. Preview mutations before applying. For shutdown pause both sides first, verify the rule is disabled, then remove it if requested. Previously queued BB work may still run. For operator-managed local commands, the owner must stop the old source separately. Avoid overlapping both routes for the same chat.

## Delivery and limits

The plugin accepts only signed message and album metadata for the pinned chat. It checks the signed event date (maximum age ten minutes and future skew one minute). A test payload never invokes an agent. The receiver limits request bodies to 16 KiB and holds at most 4,096 event receipts per binding. It uses the highest album message ID. The agent should read the authorized chat since its last checkpoint to handle bursts.

A durable claim precedes `bb.sdk.threads.send`. Sent and queued are both accepted. After an ambiguous send, HTTP 409 and the unconfirmed receipt prevent automatic double delivery. Check the thread history, queue and Telegram history before recovering manually. This prioritizes avoiding duplicates over automatic retries. Lost events during downtime are not replayed by a schedule.

## Build and verification

From this directory use Node 24+, `npm ci --ignore-scripts`, `npm run check`, `npm test` and `npm run build`. The integration test uses Python from the repository root. Set `PYTHON` to its absolute path for a custom virtual environment. Tests use a temporary rules file, a generated test key, a capturing transport and the official BB SDK test host. No account is contacted.
