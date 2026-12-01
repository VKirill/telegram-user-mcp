#!/usr/bin/env python3
"""HTTP transport for tg_mcp plus file exchange.

One process per account. Every request except the empty GET /health check needs
`Authorization: Bearer <TG_MCP_TOKEN>`: without it anyone who can reach the port
could read the account's chats and write as its owner. Bind it to localhost or a
private network (TG_MCP_HOST), never to a public interface.

Routes:
  POST <any path except /files>   MCP JSON-RPC
  PUT    /files/<name>            put a file into the outbox (for telegram_send_file)
  GET    /files/<path>            fetch a file from the outbox (e.g. after telegram_download)
  DELETE /files/<path>            delete a file from the outbox
  GET    /health                  {"ok": true}, no auth, no data
Files older than TG_OUTBOX_TTL_HOURS hours are removed on every /files request.
"""
import hmac
import json
import os
import re
import shutil
import sys
import tempfile
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tg_mcp  # noqa: E402

HOST = os.environ.get("TG_MCP_HOST", "127.0.0.1")
PORT = int(os.environ.get("TG_MCP_PORT", "12020"))
OUTBOX = Path(tg_mcp.OUTBOX)
MAX_FILE_BYTES = 2000 * 1024 * 1024  # Telegram limit without Premium
MAX_RPC_BYTES = 4 * 1024 * 1024
TTL_SECONDS = float(os.environ.get("TG_OUTBOX_TTL_HOURS", "72")) * 3600
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,149}")
CHUNK = 1 << 20


def load_token():
    token = os.environ.get("TG_MCP_TOKEN", "").strip()
    path = os.environ.get("TG_MCP_TOKEN_FILE")
    if not token and path and os.path.exists(path):
        token = Path(path).read_text().strip()
    return token


def outbox_base():
    OUTBOX.mkdir(mode=0o700, parents=True, exist_ok=True)
    return OUTBOX.resolve()


def outbox_path(rel):
    """A path inside the outbox, or None. Links outside and '..' are rejected after resolve."""
    base = outbox_base()
    rel = unquote(rel or "").strip("/")
    if not rel or "\x00" in rel:
        return None
    path = (base / rel).resolve()
    if path == base or base not in path.parents:
        return None
    return path


def purge_outbox(now=None):
    """Delete old files and emptied folders so the disk does not fill up."""
    if TTL_SECONDS <= 0:
        return
    now = now or time.time()
    base = outbox_base()
    # A chat export that is still being written keeps progress.json fresh: leave it whole,
    # even if its first attachments are already older than the TTL.
    active = []
    exports = base / "exports"
    if exports.is_dir():
        for job in exports.iterdir():
            try:
                if now - (job / "progress.json").stat().st_mtime <= TTL_SECONDS:
                    active.append(job)
            except OSError:
                pass
    for root, dirs, files in os.walk(base, topdown=False):
        here = Path(root)
        if any(here == job or job in here.parents for job in active):
            continue
        for name in files:
            p = here / name
            try:
                if now - p.lstat().st_mtime > TTL_SECONDS:
                    p.unlink()
            except OSError:
                pass
        if here != base:
            try:
                if now - here.stat().st_mtime > TTL_SECONDS:
                    os.rmdir(here)  # empty and old only: a fresh job folder may still be filling up
            except OSError:
                pass


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    token = ""

    def log_message(self, *a):
        pass

    # --- responses -------------------------------------------------------------
    def send_json(self, status, body, headers=None):
        data = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def fail(self, status, message):
        self.close_connection = True
        self.send_json(status, {"error": message})

    def authorized(self):
        if not self.token:
            return True  # only with an explicit TG_MCP_ALLOW_NO_AUTH=1, see main()
        got = self.headers.get("Authorization", "")
        ok = hmac.compare_digest(got.encode(), f"Bearer {self.token}".encode())
        if not ok:
            self.fail(401, "unauthorized")
        return ok

    def body_length(self, limit):
        if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
            self.fail(411, "Content-Length required")
            return None
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self.fail(400, "bad Content-Length")
            return None
        if length < 0 or length > limit:
            self.fail(413, "body too large")
            return None
        return length

    def route(self):
        return urlparse(self.path).path

    # --- methods -------------------------------------------------------------
    def do_GET(self):
        path = self.route()
        if path in ("/", "/health"):
            return self.send_json(200, {"ok": True})
        if not self.authorized():
            return
        if path.startswith("/files/"):
            purge_outbox()
            return self.send_file(outbox_path(path[len("/files/"):]))
        self.fail(404, "not found")

    def do_POST(self):
        if not self.authorized():
            return
        if self.route().startswith("/files"):
            return self.fail(405, "use PUT to upload")
        length = self.body_length(MAX_RPC_BYTES)
        if length is None:
            return
        try:
            req = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            return self.fail(400, "bad json")
        if isinstance(req, list):
            resp = [r for r in (tg_mcp.handle(x) for x in req if isinstance(x, dict)) if r is not None]
            resp = resp or None
        elif isinstance(req, dict):
            resp = tg_mcp.handle(req)
        else:
            return self.fail(400, "bad request")
        if resp is None:
            self.send_response(202)
            self.send_header("Content-Length", "0")
            self.send_header("Mcp-Session-Id", "tg")
            self.end_headers()
            return
        self.send_json(200, resp, {"Mcp-Session-Id": "tg"})

    def do_PUT(self):
        if not self.authorized():
            return
        path = self.route()
        if not path.startswith("/files/"):
            return self.fail(404, "not found")
        rel = unquote(path[len("/files/"):]).strip("/")
        if not NAME_RE.fullmatch(rel):
            return self.fail(400, "name: latin letters, digits, . _ - only; no folders; up to 150 chars")
        length = self.body_length(MAX_FILE_BYTES)
        if length is None:
            return
        if length == 0:
            return self.fail(400, "empty file")
        purge_outbox()
        base = outbox_base()
        dest = base / rel
        overwrite = "overwrite=1" in (urlparse(self.path).query or "")
        if dest.exists() and not overwrite:
            return self.fail(409, "file exists; add ?overwrite=1 or choose another name")
        fd, tmp = tempfile.mkstemp(prefix=".upload-", dir=base)
        try:
            left = length
            with os.fdopen(fd, "wb") as out:
                while left:
                    chunk = self.rfile.read(min(CHUNK, left))
                    if not chunk:
                        raise ConnectionError("client closed early")
                    out.write(chunk)
                    left -= len(chunk)
            os.replace(tmp, dest)
        except Exception:
            Path(tmp).unlink(missing_ok=True)
            return self.fail(400, "upload interrupted")
        self.send_json(201, {"name": rel, "size": length,
                             "send_with": {"tool": "telegram_send_file", "files": [rel]}})

    def do_DELETE(self):
        if not self.authorized():
            return
        path = self.route()
        target = outbox_path(path[len("/files/"):]) if path.startswith("/files/") else None
        if target is None or not target.exists():
            return self.fail(404, "not found")
        if target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink()
        self.send_json(200, {"deleted": str(target.relative_to(outbox_base()))})

    def send_file(self, target):
        if target is None or not target.is_file():
            return self.fail(404, "not found")
        size = target.stat().st_size
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(size))
        self.send_header("Content-Disposition", f'attachment; filename="{target.name}"')
        self.end_headers()
        with target.open("rb") as f:
            shutil.copyfileobj(f, self.wfile, CHUNK)


class Server(ThreadingHTTPServer):
    daemon_threads = True


def main():
    token = load_token()
    if not token and os.environ.get("TG_MCP_ALLOW_NO_AUTH") != "1":
        sys.exit("TG_MCP_TOKEN (or TG_MCP_TOKEN_FILE) is not set: refusing to start without auth")
    Handler.token = token
    outbox_base()
    Server((HOST, PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
