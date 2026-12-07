[Back to README](../README.md) · [Getting Started →](getting-started.md)

# Set Up with an AI Agent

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
   log out (Telegram > Settings > Devices) and how to remove it (docs/getting-started.md, "Uninstall").
````

## See Also

- [Getting Started](getting-started.md) — Manual install, login, run, connect, uninstall
- [Tools](tools.md) — Every tool, targets, files, scheduling, transcription, skills
- [Configuration](configuration.md) — Environment variables
