#!/usr/bin/env python3
"""MCP server on top of a local Telegram user client (MTProto, Telethon).

TG_ACCOUNT_DIR selects the account, so one code base serves several accounts,
each with its own session. Every tool call runs client/tg.py as a separate
process; tg.py holds the session lock itself, so commands run one at a time.

Configuration (environment):
  TG_ROOT              install root (default: the directory of this file)
  TG_ACCOUNT_DIR       account name (default: main); data in <root>/accounts/<name>/private
  TG_SCRIPT            client script (default: <root>/accounts/<name>/tg.py if present, else <root>/client/tg.py)
  TG_PYTHON            interpreter for the client (default: <root>/venv/bin/python if present, else this one)
  TG_OUTBOX            file exchange folder (default: <root>/outbox)
  TG_MCP_PUBLIC_URL    base URL agents use to reach the server (default: http://<host>:<port>)
  TG_MCP_TOKEN_HINT    how an agent gets the bearer token; shown in tool descriptions
  TG_TIMEOUT           default per-call timeout, seconds (default: 180)
"""
import json
import os
import secrets
import subprocess
import sys
import time

ROOT = os.environ.get("TG_ROOT") or os.path.dirname(os.path.abspath(__file__))
ACCOUNT = os.environ.get("TG_ACCOUNT_DIR", "main")
_ACCOUNT_SCRIPT = os.path.join(ROOT, "accounts", ACCOUNT, "tg.py")
SCRIPT = os.environ.get("TG_SCRIPT") or (
    _ACCOUNT_SCRIPT if os.path.exists(_ACCOUNT_SCRIPT) else os.path.join(ROOT, "client", "tg.py"))
_VENV_PYTHON = os.path.join(ROOT, "venv", "bin", "python")
PYTHON = os.environ.get("TG_PYTHON") or (_VENV_PYTHON if os.path.exists(_VENV_PYTHON) else sys.executable)
PRIVATE_DIR = os.environ.get("TG_PRIVATE_DIR") or os.path.join(ROOT, "accounts", ACCOUNT, "private")
TIMEOUT = int(os.environ.get("TG_TIMEOUT", "180"))
OUTBOX = os.environ.get("TG_OUTBOX") or os.path.join(ROOT, "outbox")
_HOST = os.environ.get("TG_MCP_HOST", "127.0.0.1")
_PORT = os.environ.get("TG_MCP_PORT", "12020")
PUBLIC_URL = (os.environ.get("TG_MCP_PUBLIC_URL") or f"http://{_HOST}:{_PORT}").rstrip("/")
FILES_URL = PUBLIC_URL + "/files"
TOKEN_HINT = os.environ.get("TG_MCP_TOKEN_HINT", "TOKEN is the bearer token configured on the server")


def download_dir():
    """A fresh folder per download, so repeated runs never overwrite earlier files."""
    name = time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3)
    return os.path.join(OUTBOX, "downloads", name)


def with_download_urls(text):
    """Add a download_url to every JSONL record whose file landed inside the outbox."""
    base = os.path.realpath(OUTBOX)
    lines = []
    for line in text.splitlines():
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            lines.append(line)
            continue
        path = record.get("downloaded_to") if isinstance(record, dict) else None
        if path:
            real = os.path.realpath(path)
            if real.startswith(base + os.sep):
                record["download_url"] = FILES_URL + "/" + os.path.relpath(real, base)
        lines.append(json.dumps(record, ensure_ascii=False))
    return "\n".join(lines)


UPLOAD_HOWTO = (
    "First upload the file to the server outbox over HTTP: "
    "curl -fsS -H \"Authorization: Bearer $TOKEN\" -T ./video.mp4 " + FILES_URL + "/video.mp4 "
    "(" + TOKEN_HINT + "), then pass video.mp4 in files. "
    "Or pass a direct http(s) link in url and the server downloads it itself."
)

TOOLS = [
    {
        "name": "telegram_status",
        "description": "Check that the account is logged in. Returns user_id and username.",
        "inputSchema": {"type": "object", "properties": {}},
        "argv": lambda a: ["status"],
    },
    {
        "name": "telegram_dialogs",
        "description": "List the account's chats, groups and channels.",
        "inputSchema": {
            "type": "object",
            "properties": {"limit": {"type": "integer", "description": "How many to return (default 50)"}},
        },
        "argv": lambda a: ["dialogs", "--limit", str(a.get("limit", 50))],
    },
    {
        "name": "telegram_search",
        "description": "Search messages across all chats at once. To search inside one chat use telegram_history with search.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Word, phrase or address to find"},
                "only_private": {"type": "boolean", "description": "true: private one-to-one chats only"},
                "limit": {"type": "integer", "description": "Maximum matches (default 50)"},
            },
            "required": ["query"],
        },
        "argv": lambda a: ["search", a["query"], "--limit", str(a.get("limit", 50))]
        + (["--only-private"] if a.get("only_private") else []),
    },
    {
        "name": "telegram_history",
        "description": "Export one chat's history, newest first (JSONL). limit caps the messages inspected: "
                       "for a period, check that the oldest message returned is already before after, "
                       "otherwise raise limit.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {"type": "string", "description": "@username, t.me chat link or numeric id"},
                "limit": {"type": "integer", "description": "Messages to inspect (default 100)"},
                "search": {"type": "string", "description": "Only messages containing this text"},
                "after": {"type": "string", "description": "Inclusive start, ISO: 2026-08-01T00:00:00+03:00 (no offset = UTC)"},
                "before": {"type": "string", "description": "Exclusive end, ISO"},
            },
            "required": ["target"],
        },
        "argv": lambda a: ["history", a["target"], "--limit", str(a.get("limit", 100))]
        + (["--search", a["search"]] if a.get("search") else [])
        + (["--after", a["after"]] if a.get("after") else [])
        + (["--before", a["before"]] if a.get("before") else []),
        "timeout": 600,
    },
    {
        "name": "telegram_info",
        "description": "Details of a chat, channel or user.",
        "inputSchema": {
            "type": "object",
            "properties": {"target": {"type": "string"}},
            "required": ["target"],
        },
        "argv": lambda a: ["info", a["target"]],
    },
    {
        "name": "telegram_download",
        "description": "Download attachments from one message (post link) or from a chat's latest messages. "
                       "Files stay on the server; each record has a download_url: "
                       "curl -fsS -H \"Authorization: Bearer $TOKEN\" -o file <download_url> (" + TOKEN_HINT + "). "
                       "The server deletes old files automatically after a few days.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {"type": "string", "description": "Message link, or a chat (@username, id, me)"},
                "album": {"type": "boolean", "description": "true: take the whole album of that message"},
                "limit": {"type": "integer", "description": "For a chat: latest messages to inspect (default 20)"},
                "search": {"type": "string", "description": "For a chat: only messages containing this text"},
            },
            "required": ["target"],
        },
        "argv": lambda a: ["download", a["target"], "--output", download_dir()]
        + (["--album"] if a.get("album") else [])
        + (["--limit", str(a.get("limit", 20))])
        + (["--search", a["search"]] if a.get("search") else []),
        "post": with_download_urls,
        "timeout": 1500,
    },
    {
        "name": "telegram_post",
        "description": "Send a text message to a private chat (a user, or me for Saved Messages). "
                       "Without execute=true nothing is sent: it shows the recipient to check first.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {"type": "string", "description": "@username, user id, or me"},
                "text": {"type": "string"},
                "silent": {"type": "boolean", "description": "true: no notification sound"},
                "execute": {"type": "boolean", "description": "true: really send"},
            },
            "required": ["target", "text"],
        },
        "argv": lambda a: ["send", a["target"], "--text", a["text"]]
        + (["--silent"] if a.get("silent") else [])
        + (["--execute"] if a.get("execute") else []),
        "timeout": 120,
    },
    {
        "name": "telegram_send_file",
        "description": "Send files (video, photo, documents) to a private chat as the account owner. "
                       + UPLOAD_HOWTO + " "
                       "Up to 10 files per call (one album), up to 2000 MB each. "
                       "Without execute=true nothing is sent: it shows the recipient and files to check first.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {"type": "string", "description": "@username, user id, or me"},
                "files": {"type": "array", "items": {"type": "string"},
                          "description": "File names in the outbox (or paths inside it)"},
                "url": {"type": "string", "description": "Direct http(s) link to a file, instead of files"},
                "caption": {"type": "string", "description": "Caption of the first file"},
                "thumb": {"type": "string", "description": "Preview image from the outbox (single file only)"},
                "as_document": {"type": "boolean", "description": "true: send as a plain file, no player or preview"},
                "silent": {"type": "boolean", "description": "true: no notification sound"},
                "delete_after": {"type": "boolean", "description": "true: delete the files from the outbox after sending"},
                "execute": {"type": "boolean", "description": "true: really send"},
            },
            "required": ["target"],
        },
        "argv": lambda a: ["send", a["target"]]
        + [x for f in (a.get("files") or []) for x in ("--file", f)]
        + (["--url", a["url"]] if a.get("url") else [])
        + (["--text", a["caption"]] if a.get("caption") else [])
        + (["--thumb", a["thumb"]] if a.get("thumb") else [])
        + (["--as-document"] if a.get("as_document") else [])
        + (["--silent"] if a.get("silent") else [])
        + (["--delete-after"] if a.get("delete_after") else [])
        + (["--execute"] if a.get("execute") else []),
        "timeout": 1500,
    },
]

BY_NAME = {t["name"]: t for t in TOOLS}


def client_env():
    env = dict(os.environ)
    env.setdefault("TG_OUTBOX", OUTBOX)
    if SCRIPT != _ACCOUNT_SCRIPT:
        # A shared client script keeps each account's session in its own folder.
        env.setdefault("TG_PRIVATE_DIR", PRIVATE_DIR)
    return env


def run(argv, timeout=None):
    timeout = timeout or TIMEOUT
    try:
        p = subprocess.run([PYTHON, SCRIPT] + argv, capture_output=True, text=True,
                           timeout=timeout, env=client_env())
    except subprocess.TimeoutExpired:
        return f"Timeout {timeout} s: the command did not finish"
    out = (p.stdout or "").strip()
    err = (p.stderr or "").strip()
    if p.returncode != 0:
        return f"Error (exit {p.returncode}): {err or out or 'no output'}"
    return out or err or "(empty response)"


def call_tool(name, args):
    """Run a tool and return the response text; None if there is no such tool."""
    tool = BY_NAME.get(name)
    if tool is None:
        return None
    try:
        argv = tool["argv"](args or {})
    except KeyError as e:
        return f"Missing required parameter: {e}"
    text = run(argv, tool.get("timeout"))
    post = tool.get("post")
    return post(text) if post and not text.startswith(("Error", "Timeout")) else text


def tool_list():
    return [{k: t[k] for k in ("name", "description", "inputSchema")} for t in TOOLS]


def handle(req):
    """One MCP JSON-RPC request -> response (None for notifications)."""
    method, mid = req.get("method"), req.get("id")
    if method == "initialize":
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": "2025-06-18",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": f"telegram-{ACCOUNT}", "version": "1.0.0"}}}
    if method == "notifications/initialized" or (mid is None and str(method).startswith("notifications/")):
        return None
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": tool_list()}}
    if method == "tools/call":
        params = req.get("params") or {}
        text = call_tool(params.get("name"), params.get("arguments"))
        if text is None:
            return {"jsonrpc": "2.0", "id": mid,
                    "error": {"code": -32601, "message": f"No tool {params.get('name')}"}}
        return {"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": text}]}}
    if mid is not None:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"Unknown method {method}"}}
    return None


def main():
    """stdio mode: one JSON request per line (for local MCP clients)."""
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            continue
        resp = handle(req)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
