[← Set Up with an AI Agent](agent-setup.md) · [Back to README](../README.md) · [Tools →](tools.md)

# Getting Started

## Install

Python 3.11 or newer (tested on 3.11–3.14). Linux and macOS; on Windows use WSL.

```sh
git clone https://github.com/VKirill/telegram-user-mcp ~/telegram-user-mcp
cd ~/telegram-user-mcp
python3 -m venv venv && venv/bin/pip install -r requirements.txt
```

If `python3 -m venv` fails or Python is too old, [uv](https://docs.astral.sh/uv/) makes the same environment: `uv venv --seed --python 3.12 venv` (`--seed` adds pip), then the `pip install` above.

## Login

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

## Run

```sh
install -d -m 700 private
openssl rand -hex 32 > private/mcp-token && chmod 600 private/mcp-token
TG_MCP_TOKEN_FILE=private/mcp-token venv/bin/python tg_mcp_http.py     # 127.0.0.1:12020
curl -s http://127.0.0.1:12020/health                                  # {"ok": true}
```

As a service: on Linux [`examples/systemd/telegram-user-mcp@.service`](../examples/systemd/telegram-user-mcp@.service) (`systemctl enable --now telegram-user-mcp@main`; it runs as user `telegram` from `/opt/telegram-user-mcp`, so create that user and `chown -R` the folder to it, or edit the paths). On macOS [`examples/launchd/telegram-user-mcp.plist`](../examples/launchd/telegram-user-mcp.plist) (replace `INSTALL_DIR`, then `launchctl bootstrap`, as its comment says). When agents connect from other machines, set `TG_MCP_HOST` to a private VPN address and `TG_MCP_PUBLIC_URL` to the address they use, so `download_url` links point there.

### Optional: triggers, webhooks, and inbound hooks

- **Outbound webhooks and schedules:** Set `TG_WEBHOOK_ALLOW_HOSTS` (plus `TG_WEBHOOK_SECRET` or `TG_WEBHOOK_SECRET_FILE` for HMAC signing) for both `tg_mcp_http.py` (job callbacks and `telegram_webhook_*`) and `tg_triggers.py` (realtime events and scheduled digests). On Linux, enable [`examples/systemd/telegram-user-triggers@.service`](../examples/systemd/telegram-user-triggers@.service) alongside `triggers/<account>.json` (see [`examples/triggers.example.json`](../examples/triggers.example.json)).
- **Inbound HTTP hooks (`POST /hooks/<name>`):** In HTTP mode, `tg_mcp_http.py` accepts authenticated external webhooks defined in `TG_INBOUND_HOOKS_FILE` (`triggers/<account>.inbound.json`, see [`examples/inbound-hooks.example.json`](../examples/inbound-hooks.example.json)). Keep the config file mode `0o600` and supply each hook's secret via `secret_env` or `secret_file` (separate from `TG_MCP_TOKEN`). See [Webhooks](webhooks.md).

## Connect a client

Any MCP client with streamable-HTTP support and custom headers works, for example [`examples/mcp-client.json`](../examples/mcp-client.json):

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

## Update

After `git pull`, you do not need to reinstall dependencies. If you keep per-account copies of the client launcher, recopy `client/tg.py` into `accounts/<name>/tg.py`. A standalone copy of the launcher outside the repository clone is no longer supported.

## Uninstall

1. End the session: Telegram → Settings → Devices → `telegram-user-mcp`.
2. Disconnect the agent: `claude mcp remove telegram --scope user` (Claude Code) or `codex mcp remove telegram` (Codex), and delete the `telegram-user` and `telegram-rich-messages` folders from its skills folder.
3. Server mode: stop the service (`systemctl disable --now telegram-user-mcp@main` and delete the unit, or `launchctl bootout gui/$(id -u)/telegram-user-mcp` and delete the plist).
4. Delete the install folder. It holds the session and `credentials.env` with your `api_hash`, so do not leave it behind. The app on my.telegram.org can stay or be deleted there.

## See Also

- [Set Up with an AI Agent](agent-setup.md) — Copy-paste prompt that makes your agent install everything
- [Webhooks](webhooks.md) — Multi-level webhooks, scheduled digests, inbound HTTP hooks
- [Configuration](configuration.md) — Environment variables
- [Tools](tools.md) — Every tool, targets, files, scheduling, transcription, skills
