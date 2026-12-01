#!/usr/bin/env python3
"""Incoming-message triggers for one Telegram account: rule {sender/chat, text regex} -> command.

One long MTProto connection with updates on. It uses an in-memory copy of the account
auth key (same key, same host as tg.py), so tg.py keeps sole ownership of the session
file and its client.lock and the MCP tools keep working.

Rules: triggers/<account>.json, a list of
  {"name", "from_ids": [..], "chat_ids": [..], "private_only": bool,
   "pattern": "<regex, case-insensitive>", "argv": ["cmd", ...], "on_start": bool}
The command gets TG_TRIGGER_RULE/CHAT_ID/SENDER_ID/MESSAGE_ID in env, never the text.
Logs carry the rule name, ids and the exit code only: message texts are never logged.

Test path without Telegram (same matching and action code):
  tg_triggers.py --simulate <sender_id> "<text>" [--fire]
"""
import argparse
import asyncio
import fcntl
import json
import logging
import os
import re
import sqlite3
import sys
from pathlib import Path

from dotenv import dotenv_values
from telethon import TelegramClient, events
from telethon.crypto import AuthKey
from telethon.sessions import MemorySession

ROOT = Path(os.environ.get("TG_ROOT") or Path(__file__).resolve().parent)
ACCOUNT = os.environ.get("TG_ACCOUNT_DIR", "main")
PRIVATE = Path(os.environ.get("TG_PRIVATE_DIR") or (ROOT / "accounts" / ACCOUNT / "private"))
DEVICE_MODEL = os.environ.get("TG_DEVICE_MODEL", "telegram-user-mcp")
RULES_FILE = Path(os.environ.get("TG_TRIGGERS_FILE", ROOT / "triggers" / f"{ACCOUNT}.json"))
ACTION_TIMEOUT = int(os.environ.get("TG_TRIGGER_TIMEOUT", "60"))

log = logging.getLogger("tg-triggers")


def load_rules(path=RULES_FILE):
    rules = json.loads(path.read_text())
    for r in rules:
        r["re"] = re.compile(r["pattern"], re.IGNORECASE)
        r["from_ids"] = {int(x) for x in r.get("from_ids", [])}
        r["chat_ids"] = {int(x) for x in r.get("chat_ids", [])}
        if not r.get("argv"):
            raise ValueError(f"rule {r.get('name')}: argv is empty")
    return rules


def matching(rules, sender_id, chat_id, is_private, text):
    for r in rules:
        if r["from_ids"] and sender_id not in r["from_ids"]:
            continue
        if r["chat_ids"] and chat_id not in r["chat_ids"]:
            continue
        if r.get("private_only") and not is_private:
            continue
        if r["re"].search(text or ""):
            yield r


async def fire(rule, chat_id=None, sender_id=None, message_id=None):
    env = dict(os.environ, TG_TRIGGER_RULE=rule["name"], TG_TRIGGER_CHAT_ID=str(chat_id or ""),
               TG_TRIGGER_SENDER_ID=str(sender_id or ""), TG_TRIGGER_MESSAGE_ID=str(message_id or ""))
    log.info("fire rule=%s chat=%s sender=%s msg=%s", rule["name"], chat_id, sender_id, message_id)
    try:
        p = await asyncio.create_subprocess_exec(*rule["argv"], env=env, stdout=asyncio.subprocess.PIPE,
                                                 stderr=asyncio.subprocess.PIPE)
        out, err = await asyncio.wait_for(p.communicate(), ACTION_TIMEOUT)
        # stderr only on failure: many CLIs print unrelated notices there.
        text = out if p.returncode == 0 else out + err
        tail = " ".join(text.decode(errors="replace").split())[-300:]
        log.info("done rule=%s exit=%s out=%s", rule["name"], p.returncode, tail)
    except asyncio.TimeoutError:
        p.kill()
        log.error("timeout rule=%s after %ss", rule["name"], ACTION_TIMEOUT)
    except OSError as e:
        log.error("cannot start rule=%s: %s", rule["name"], type(e).__name__)


def memory_session():
    # Wait for a running tg.py command so the session file is not read mid-write.
    with (PRIVATE / "client.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        db = sqlite3.connect(f"file:{PRIVATE / 'account.session'}?mode=ro", uri=True)
        try:
            dc, addr, port, key = db.execute(
                "select dc_id, server_address, port, auth_key from sessions").fetchone()
        finally:
            db.close()
    s = MemorySession()
    s.set_dc(dc, addr, port)
    s.auth_key = AuthKey(key)
    return s


async def listen(rules):
    creds = dotenv_values(PRIVATE / "credentials.env", interpolate=False)
    # Same client identity as tg.py, so the authorization record does not flip.
    client = TelegramClient(memory_session(), int(creds["TG_API_ID"]), creds["TG_API_HASH"],
                            device_model=DEVICE_MODEL, app_version="1.0",
                            receive_updates=True, auto_reconnect=True, connection_retries=None,
                            retry_delay=5, flood_sleep_threshold=60)
    await client.connect()
    if not await client.is_user_authorized():
        log.error("account %s is not authorized; complete login with tg.py first", ACCOUNT)
        return 1

    @client.on(events.NewMessage(incoming=True))
    async def on_message(ev):
        for r in matching(rules, ev.sender_id, ev.chat_id, ev.is_private, ev.raw_text):
            asyncio.create_task(fire(r, ev.chat_id, ev.sender_id, ev.id))

    await client.get_me()  # first request opens the update stream
    log.info("listening account=%s rules=%s", ACCOUNT, ",".join(r["name"] for r in rules))
    for r in rules:
        if r.get("on_start"):
            asyncio.create_task(fire(r))  # catch up on what arrived while we were down
    await client.run_until_disconnected()
    return 1


def main():
    ap = argparse.ArgumentParser(description="Telegram incoming-message triggers")
    ap.add_argument("--simulate", nargs=2, metavar=("SENDER_ID", "TEXT"),
                    help="match a private message from SENDER_ID with TEXT, without Telegram")
    ap.add_argument("--fire", action="store_true", help="with --simulate: also run the matched actions")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, stream=sys.stdout,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("telethon").setLevel(logging.WARNING)
    rules = load_rules()
    if args.simulate:
        sender = int(args.simulate[0])
        hits = list(matching(rules, sender, sender, True, args.simulate[1]))
        print(json.dumps({"matched": [r["name"] for r in hits]}))
        if args.fire:
            async def run_all():
                await asyncio.gather(*(fire(r, sender, sender, 0) for r in hits))
            asyncio.run(run_all())
        return 0
    return asyncio.run(listen(rules))


if __name__ == "__main__":
    sys.exit(main())
