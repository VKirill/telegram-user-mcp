# telegram-user-mcp

<p align="center"><img src="assets/preview.jpg" alt="One agent with many hands: search, history, send, schedule, protect, transcribe, export and Rich Messages" width="100%"></p>

An MCP server that lets AI agents work with **your own Telegram account** (not a bot): read and search chats, download attachments, and send text and files to private chats. Built on [Telethon](https://docs.telethon.dev/) (MTProto user API).

- 17 tools: status, dialogs, global search, chat history (period and text filters), chat info, download, send text, send files (albums, captions, thumbnails, voice messages), **Rich Messages** (headings, tables, collapsible details, formulas, galleries), **scheduled and repeating messages**, **protection from forwarding**, **Telegram's own voice transcription**, and **full chat export** to JSON with all attachments, like Telegram Desktop's "Export chat history".
- **Set up by your agent**: paste [one prompt](#set-up-with-an-ai-agent) into your coding agent and it installs, connects and checks everything; you only log in.
- Sending is **dry-run by default**: without `execute: true` a tool only shows the resolved recipient and files.
- Plain text and files go only to **private chats** (a user, or `me` for Saved Messages). Rich Messages go to any chat the account can write to, including groups and channels it manages.
- **Built-in agent guide**: the server sends usage instructions when a client connects, and [`skills/`](skills/) has ready-made agent skills that refer only to the tools, not to any local path.
- HTTP transport with a **required bearer token**, plus a small file-exchange endpoint so agents on other machines can upload files to send and fetch downloaded ones.
- Optional **incoming-message triggers**: run a command when a matching private message arrives.
- Small dependency list: Telethon plus `python-dotenv`, `cryptg` (fast encryption) and `hachoir` (media metadata).

> [!WARNING]
> This server acts as you. Anyone with the token can read your chats and write on your behalf. Bind it to `127.0.0.1` or a private network (VPN / WireGuard) only, keep the token secret, and review what your agents send. Automating a user account is subject to [Telegram's terms](https://core.telegram.org/api/terms); avoid bulk messaging.

## Set up with an AI agent

Copy the prompt below and send it to your coding agent (Claude Code, Codex or any agent that can run shell commands and connect MCP servers). The agent installs the server, asks you a few questions, connects the tools and skills to itself and checks the result. You only create a Telegram app, run one login command in your own terminal and restart the agent. Your api_hash, login code and two-step password are typed only into that command and never pass through the agent.

````text
Set up telegram-user-mcp for me: an MCP server that lets you work with my own Telegram
account (read, search, export, send, Rich Messages). Repository:
https://github.com/VKirill/telegram-user-mcp (read its README on GitHub first). Do every step
yourself and stop only where I have to act. Speak to me in the language I use with you
(ask if unsure), one step at a time.

Rules:
- Never ask me to paste my api_hash, a login code or a password into this chat, and never
  read them from files. I type them only into the `login` command in a terminal.
- Never run `client/tg.py login-start` or anything else that requests a login code.
- Before changing anything outside the install folder (your MCP config, skills folder,
  services, system folders), say what you will change.

Steps:
1. Ask me:
   a) Where should it run: on this computer, only for you (local mode, simplest), or as an
      always-on server that other agents or machines reach over the network (server mode)?
   b) Which folder to install into. Suggest ~/telegram-user-mcp for local mode and
      /opt/telegram-user-mcp for server mode, unless your own instructions name another
      place for projects. Avoid temporary folders such as /tmp: the login lives there.
   Also tell me which machine you are running on, since my terminal steps happen there.
2. Install:
   - Check `python3 --version`: 3.11 or newer is needed. Server mode in /opt needs sudo to
     create the folder; say so before using it.
   - Clone the repository into the folder, then inside it run
     `python3 -m venv venv && venv/bin/pip install -r requirements.txt`.
   - If that fails, or Python is older than 3.11, use uv instead:
     `uv venv --clear --seed --python 3.12 venv && venv/bin/pip install -r requirements.txt`
     (`--clear` replaces a half-made venv, `--seed` adds pip). If uv is missing, ask me
     before installing it (https://docs.astral.sh/uv/).
   - On Windows install inside WSL; a Windows agent then starts the server through
     `wsl.exe -- <folder>/venv/bin/python <folder>/tg_mcp.py`.
3. Check the environment, without printing values: `env | cut -d= -f1 | grep '^TG_'`.
   - TG_API_ID, TG_API_HASH, TG_PHONE: tell me this install ignores them once I log in,
     because its own credentials file wins.
   - TG_PRIVATE_DIR, TG_ACCOUNT_DIR, TG_ROOT, TG_OUTBOX, TG_SCRIPT, TG_PYTHON: these move
     the session or files elsewhere, so login and server could disagree. Tell me, and use
     `env -u NAME ...` for every such variable in the commands of steps 4 and 5.
   - Then run `venv/bin/python client/tg.py status`. Before login it stays offline and
     must show "authorized": false.
4. Login (I do this part):
   - Explain how to get api_id and api_hash: open https://my.telegram.org, log in with my
     phone number (the code comes to the Telegram app), open "API development tools" and
     create an app (any title and short name, platform Desktop). Keep the page open to copy
     App api_id and App api_hash from it.
   - Give me the exact command for a terminal on the machine you run on (not this chat):
     cd <folder> && venv/bin/python client/tg.py login
     If I am on another computer, give the SSH form too:
     ssh -t <user>@<host> 'cd <folder> && venv/bin/python client/tg.py login'
     In server mode run it as the service user: sudo -u <service user> venv/bin/python client/tg.py login
   - Tell me what it asks: api_id, api_hash (hidden), phone in international format such as
     +79991234567, a confirmation before the code is sent, the code from Telegram and, if
     I have one, the two-step password. Secrets are not shown and are saved only in
     <folder>/accounts/main/private.
   - Wait until I say it is done, then run `venv/bin/python client/tg.py status` and check
     "authorized": true and "credentials_source": ["file"].
5. Connect the server to yourself, under the name `telegram`. First check that no MCP server
   with that name exists (`claude mcp get telegram`, `codex mcp list`); if one does, ask me.
   - Local mode, a stdio server:
     Claude Code: claude mcp add --scope user telegram -- <folder>/venv/bin/python <folder>/tg_mcp.py
     Codex:       codex mcp add telegram -- <folder>/venv/bin/python <folder>/tg_mcp.py
     Other agents: the same command in their MCP config. Files are exchanged by path; the
     tool descriptions say how after the restart.
   - Server mode:
     * The service runs as its own user. Create it, `chown -R` the folder to it, and from
       then on run tg.py and updates as that user (sudo -u <service user> ...).
     * Token: `install -d -m 700 <folder>/private && openssl rand -hex 32 > <folder>/private/mcp-token
       && chmod 600 <folder>/private/mcp-token`. Never print it in the chat.
     * Service: Linux, copy examples/systemd/telegram-user-mcp@.service to
       /etc/systemd/system/, fix its user and paths, then `systemctl daemon-reload` and
       `systemctl enable --now telegram-user-mcp@main`. macOS, examples/launchd/telegram-user-mcp.plist
       (replace INSTALL_DIR, then launchctl bootstrap, as its comment says).
     * Network: TG_MCP_HOST stays 127.0.0.1, or a private VPN address if other machines
       connect; never a public interface. Set TG_MCP_PUBLIC_URL to the address the agents
       use (for example http://10.0.0.5:12020) so download links point there.
     * Check: `curl http://<TG_MCP_HOST>:12020/health` answers {"ok": true}.
     * Connect with the header Authorization: Bearer <token>:
       Claude Code: claude mcp add --scope user --transport http telegram http://HOST:12020/mcp --header "Authorization: Bearer $(cat <folder>/private/mcp-token)"
       (Claude Code stores the token in its config file ~/.claude.json.)
       Codex: codex mcp add telegram --url http://HOST:12020/mcp --bearer-token-env-var TELEGRAM_MCP_TOKEN,
       and TELEGRAM_MCP_TOKEN must be set in the environment Codex is started from.
6. Install the skills: copy the folders from <folder>/skills/ into your skills folder
   (Claude Code: ~/.claude/skills/; other agents: the folder their docs name). Check first
   that no folder with the same name would be overwritten.
7. New tools appear only after a restart. Tell me how to restart you and come back to this
   conversation: in a terminal, quit, go back to the folder you were started in (name it),
   then `claude --continue` (Claude Code) or `codex resume --last` (Codex); `claude --resume`
   shows a list if that picks the wrong one. In an app or IDE, reload its MCP servers or
   restart it and reopen this conversation. Ask me to send "continue the Telegram setup"
   afterwards. Then call telegram_status and telegram_dialogs with limit 3.
8. Ask whether you may send one test message to my Saved Messages. If I agree, send a short
   Rich Message there with telegram_rich_send (first without execute, then with
   execute: true) and ask me to look at it in Telegram.
9. Finish with a short summary: machine, folder, mode, how to update (git pull, then
   venv/bin/pip install -r requirements.txt, then restart the service or yourself), how to
   log out (Telegram > Settings > Devices) and how to remove it (README, "Uninstall").
````

## How it works

```
MCP client ──HTTP + Bearer──▶ tg_mcp_http.py ──▶ tg_mcp.py ──runs──▶ client/tg.py (Telethon, one call = one process)
                                   │                                        │
                                   └── /files ◀──▶ outbox/ ◀────────────────┘ (uploads to send, downloads to fetch)

tg_triggers.py ── live updates ──▶ rules in triggers/<account>.json ──▶ your command
```

Each tool call runs `client/tg.py` in a separate process that takes an exclusive lock on the session, so calls are serialized and the session file is never written concurrently. The trigger listener uses an in-memory copy of the same auth key and never writes the session file.

## Install

Python 3.11 or newer (tested on 3.11–3.14). Linux and macOS; on Windows use WSL.

```sh
git clone https://github.com/VKirill/telegram-user-mcp ~/telegram-user-mcp
cd ~/telegram-user-mcp
python3 -m venv venv && venv/bin/pip install -r requirements.txt
```

If `python3 -m venv` fails or Python is too old, [uv](https://docs.astral.sh/uv/) makes the same environment: `uv venv --seed --python 3.12 venv` (`--seed` adds pip), then the `pip install` above.

### Login

Get `api_id` and `api_hash` at <https://my.telegram.org/apps>. Then run, in your own terminal:

```sh
venv/bin/python client/tg.py login
```

It asks for `api_id`, `api_hash` and your phone number, asks before requesting the code, then asks for the code Telegram sends and, if you use one, the two-step password. Secrets are not echoed and are saved only in `accounts/main/private/` (mode 700), the same folder the MCP server reads; `TG_ACCOUNT_DIR` picks another account. `login` refuses to run without a terminal, so an agent does not start it by accident.

For automation, the same login works in steps: credentials in `credentials.env`, and the code and password each in `login.env`, which the client deletes after reading:

```sh
export TG_PRIVATE_DIR=/opt/telegram-user-mcp/accounts/main/private
install -d -m 700 "$TG_PRIVATE_DIR"
cat > "$TG_PRIVATE_DIR/credentials.env" <<'EOF'
TG_API_ID=1234567
TG_API_HASH=0123456789abcdef0123456789abcdef
TG_PHONE=+15550000000
EOF
chmod 600 "$TG_PRIVATE_DIR/credentials.env"

venv/bin/python client/tg.py login-start            # Telegram sends a code
echo 'TG_LOGIN_CODE=12345' > "$TG_PRIVATE_DIR/login.env"
venv/bin/python client/tg.py login-code              # the file is deleted after reading
# only if it prints password_required:
echo 'TG_2FA_PASSWORD=...' > "$TG_PRIVATE_DIR/login.env"
venv/bin/python client/tg.py login-password

venv/bin/python client/tg.py status                  # {"authorized": true, ...}
```

`TG_API_ID`, `TG_API_HASH` and `TG_PHONE` can also come from the environment, but only fill what `credentials.env` lacks: the file wins, so a variable left by another tool cannot switch the account. `login` ignores them and always asks. To log the session out, end it in Telegram → Settings → Devices.

### Run

```sh
install -d -m 700 private
openssl rand -hex 32 > private/mcp-token && chmod 600 private/mcp-token
TG_MCP_TOKEN_FILE=private/mcp-token venv/bin/python tg_mcp_http.py     # 127.0.0.1:12020
curl -s http://127.0.0.1:12020/health                                  # {"ok": true}
```

As a service: on Linux [`examples/systemd/telegram-user-mcp@.service`](examples/systemd/telegram-user-mcp@.service) (`systemctl enable --now telegram-user-mcp@main`; it runs as user `telegram` from `/opt/telegram-user-mcp`, so create that user and `chown -R` the folder to it, or edit the paths). On macOS [`examples/launchd/telegram-user-mcp.plist`](examples/launchd/telegram-user-mcp.plist) (replace `INSTALL_DIR`, then `launchctl bootstrap`, as its comment says). When agents connect from other machines, set `TG_MCP_HOST` to a private VPN address and `TG_MCP_PUBLIC_URL` to the address they use, so `download_url` links point there.

### Connect a client

Any MCP client with streamable-HTTP support and custom headers works, for example [`examples/mcp-client.json`](examples/mcp-client.json):

```json
{
  "mcpServers": {
    "telegram": {
      "type": "http",
      "url": "http://127.0.0.1:12020/mcp",
      "headers": { "Authorization": "Bearer ${TELEGRAM_MCP_TOKEN}" }
    }
  }
}
```

**Local mode (stdio).** An agent on the same computer can start the server itself, with no HTTP server and no token:

```sh
claude mcp add --scope user telegram -- ~/telegram-user-mcp/venv/bin/python ~/telegram-user-mcp/tg_mcp.py   # Claude Code
codex mcp add telegram -- ~/telegram-user-mcp/venv/bin/python ~/telegram-user-mcp/tg_mcp.py                 # Codex
```

In this mode files are exchanged by path: to send a file the agent copies it into `outbox/`, and downloads and exports return local paths (`downloaded_to`, `archive_path`, `result_path`) instead of `download_url` links. The tool descriptions and instructions switch to this automatically.

## Tools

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

### Sending files

The file must be in the server's outbox: upload it, then pass its name.

```sh
TOKEN=...   # the server's bearer token
curl -fsS -H "Authorization: Bearer $TOKEN" -T ./clip.mp4 http://127.0.0.1:12020/files/clip.mp4
```

```json
{"name": "telegram_send_file", "arguments": {"target": "@friend", "files": ["clip.mp4"], "caption": "Look", "delete_after": true, "execute": true}}
```

Or pass `url` with a direct http(s) link and the server downloads it. Videos are sent with a player (duration and size are read by `hachoir`); `as_document: true` sends a plain file. Files outside the outbox, including symlinks to the session, are rejected.

### Scheduling and protection

`telegram_post` and `telegram_send_file` accept:

| Option | Meaning |
|---|---|
| `at` | Send later instead of now: `online` (when the recipient comes online), `+30m`, `+2h`, `+3d`, or an ISO time (`2026-12-24T09:00:00+03:00`; no offset = UTC). Telegram itself delivers it, even if this server is down. |
| `repeat` | `daily`, `weekly`, `biweekly`, `monthly` (30 days), `quarterly` (91), `semiannual` (182), `yearly`: Telegram re-sends the message on this period after the first time. Needs `at`, Telegram Premium, and a single message (not an album). |
| `protect` | The recipient cannot forward or save the message or file. |

`telegram_scheduled` lists what is waiting; `telegram_unschedule` cancels it or sends it right away. Telethon 1.46 drops `noforwards` and the repeat period when sending files, so the client sets them on the raw request itself.

### Rich Messages

`telegram_rich_send` sends a native Telegram Rich Message: the body is rich Markdown (`markdown`) or rich HTML (`html`), and Telegram itself renders it. This is not the old `parse_mode` formatting, so there is nothing to escape.

```markdown
# Weekly report

Revenue **+12%**, see the table.

| Metric | Value |
|:--|--:|
| Leads | **42** |

<details><summary>Details</summary>

Collapsible text with *formatting*.

</details>
```

Supported: headings, **bold**, *italic*, ~~strike~~, ==marked==, `code`, `||spoiler||`, links, lists, task lists, quotes, tables, code blocks, `$$formulas$$`, dividers, `<details>`, `<footer>`, media by URL (`![](https://...)`) and `<tg-collage>` / `<tg-slideshow>` galleries. Without `execute: true` the tool only checks the input. After sending it reads the message back and reports `verified` when Telegram stored it as a rich message. A refusal by Telegram comes back as `rejected` with its error code; a broken connection as `failed_or_unknown` with the `random_id`, and a retry with that `random_id` returns the existing message instead of a duplicate. `telegram_rich_edit` replaces the body of an earlier message by `message_id`, including turning a plain text message into a rich one.

Reading works too: `telegram_history`, `telegram_search` and `telegram_export` put the readable text of a rich message into `text`, and `telegram_download` / `telegram_export` save the photos, videos and audio embedded in it. Long posts: Telegram apps show about the first **8 000 characters** (measured: 8 155 shown in full, 8 255 not) and the rest behind "Show more". Telegram delivers such a message cut, so the server fetches the whole one with `messages.getRichMessage`: history, download, export and the send readback see the full text, and the send answer marks it `collapsed`. The hard limit is **32 768 characters of text** (measured: 32 736 accepted, 32 791 refused with `RICH_MESSAGE_TEXT_TOO_LONG`; a 69 000-character body got `RICH_MESSAGE_MARKDOWN_INVALID`).

Plain `telegram_post` text understands simpler formatting: `**bold**`, `__italic__`, `~~strike~~`, `` `code` ``, code blocks and `[text](url)`.

### Agent skills

When a client connects, the server returns `instructions` with the rules agents need: dry-run first, which tool for which job, one call at a time. For agents that use skills, [`skills/`](skills/) has two:

- [`telegram-user`](skills/telegram-user/SKILL.md): reading, searching, exporting, downloading and sending through this server's tools.
- [`telegram-rich-messages`](skills/telegram-rich-messages/SKILL.md): composing Rich Messages and sending them with `telegram_rich_send`.

They name only the tools, never a path or a host, so they work with any agent and any install. Copy the folders into your agent's skills directory (for example `~/.claude/skills/`).

### Voice transcription

`telegram_transcribe` asks Telegram to turn a voice or video message into text. With Premium it is unlimited; without it Telegram allows a few short recordings per week, and the answer shows `trial_remains` and `trial_resets_at`. `telegram_export` with `transcribe: true` adds a `transcription` to every voice and video message, and stops asking once the free quota is used up. `telegram_status` shows whether the account has Premium.

### Fetching downloads

`telegram_download` saves into `outbox/downloads/<job>/` and returns a `download_url` per file:

```sh
curl -fsS -H "Authorization: Bearer $TOKEN" -o media.mp4 "<download_url>"
curl -fsS -H "Authorization: Bearer $TOKEN" -X DELETE http://127.0.0.1:12020/files/downloads/<job>
```

File endpoint rules: upload names are `[A-Za-z0-9._-]`, up to 150 characters, no folders; an existing file is kept unless `?overwrite=1`; up to 2000 MB per file; files older than `TG_OUTBOX_TTL_HOURS` (72) are deleted automatically.

### Exporting a whole chat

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

From the command line: `venv/bin/python client/tg.py export @some_channel --job-dir /tmp/export --media none`.

## Uninstall

1. End the session: Telegram → Settings → Devices → `telegram-user-mcp`.
2. Disconnect the agent: `claude mcp remove telegram --scope user` (Claude Code) or `codex mcp remove telegram` (Codex), and delete the `telegram-user` and `telegram-rich-messages` folders from its skills folder.
3. Server mode: stop the service (`systemctl disable --now telegram-user-mcp@main` and delete the unit, or `launchctl bootout gui/$(id -u)/telegram-user-mcp` and delete the plist).
4. Delete the install folder. It holds the session and `credentials.env` with your `api_hash`, so do not leave it behind. The app on my.telegram.org can stay or be deleted there.

## Triggers

`tg_triggers.py` keeps one live connection and runs a command when an incoming message matches a rule in `triggers/<account>.json` ([example](examples/triggers.example.json)):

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

## Configuration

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

## Development

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest discover -s tests -v
(cd client && ../.venv/bin/python -m unittest discover -s tests -v)
```

Tests mock Telegram entirely; they cover link parsing, export boundaries, rich messages, outbox restrictions, auth, the file endpoint (including path traversal and symlink escapes) and tool argument mapping.

## License

[MIT](LICENSE)
