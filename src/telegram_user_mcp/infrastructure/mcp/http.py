"""HTTP transport for the MCP server plus outbox file exchange."""
from __future__ import annotations

import hmac
import json
import os
import shutil
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import unquote, urlparse

from telegram_user_mcp.infrastructure.logging import get_logger
from telegram_user_mcp.infrastructure.mcp.jsonrpc import McpApp, handle
from telegram_user_mcp.infrastructure.outbox import (
    CHUNK,
    MAX_FILE_BYTES,
    NAME_RE,
    outbox_base,
    outbox_path,
    purge_outbox,
)

MAX_RPC_BYTES = 4 * 1024 * 1024

_logger = get_logger(__name__)


def load_token(environ: Mapping[str, str] | None = None) -> str:
    """Load the bearer token from TG_MCP_TOKEN or TG_MCP_TOKEN_FILE."""
    env = os.environ if environ is None else environ
    token = env.get("TG_MCP_TOKEN", "").strip()
    path = env.get("TG_MCP_TOKEN_FILE")
    if not token and path and os.path.exists(path):
        token = Path(path).read_text().strip()
    return token


class Server(ThreadingHTTPServer):
    """Threaded HTTP server with daemon worker threads."""

    daemon_threads = True


def make_handler(
    app: McpApp,
    outbox: str | Path,
    token: str,
    ttl_seconds: float,
    keep: Callable[[Path], bool] | None = None,
    hook_handler: Callable[[str, Mapping[str, str], bytes], tuple[int, dict[str, Any]]] | None = None,
) -> type[BaseHTTPRequestHandler]:
    """Build a request handler class bound to the given app, outbox, and auth settings."""
    outbox_dir = Path(outbox)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args: Any) -> None:
            pass

        def send_json(
            self,
            status: int,
            body: Any,
            headers: dict[str, str] | None = None,
        ) -> None:
            data = json.dumps(body, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def fail(self, status: int, message: str) -> None:
            self.close_connection = True
            self.send_json(status, {"error": message})

        def authorized(self) -> bool:
            if not token:
                return True  # only with explicit TG_MCP_ALLOW_NO_AUTH=1
            got = self.headers.get("Authorization", "")
            ok = hmac.compare_digest(got.encode(), f"Bearer {token}".encode())
            if not ok:
                _logger.warning("unauthorized request to %s", self.route())
                self.fail(401, "unauthorized")
            return ok

        def body_length(self, limit: int) -> int | None:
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

        def route(self) -> str:
            return urlparse(self.path).path

        def do_GET(self) -> None:
            path = self.route()
            if path in ("/", "/health"):
                return self.send_json(200, {"ok": True})
            if not self.authorized():
                return
            if path.startswith("/files/"):
                purge_outbox(outbox_dir, ttl_seconds, keep=keep)
                return self.send_file(outbox_path(outbox_dir, path[len("/files/"):]))
            self.fail(404, "not found")

        def do_POST(self) -> None:
            path = self.route()
            if path.startswith("/hooks/"):
                if hook_handler is None:
                    return self.fail(404, "not found")
                name = unquote(path[len("/hooks/"):])
                if not NAME_RE.fullmatch(name):
                    return self.fail(400, "bad hook name")
                length = self.body_length(MAX_RPC_BYTES)
                if length is None:
                    return
                raw_body = self.rfile.read(length)
                status, resp_body = hook_handler(name, self.headers, raw_body)
                return self.send_json(status, resp_body)
            if not self.authorized():
                return
            if path.startswith("/files"):
                return self.fail(405, "use PUT to upload")
            length = self.body_length(MAX_RPC_BYTES)
            if length is None:
                return
            try:
                req = json.loads(self.rfile.read(length) or b"{}")
            except json.JSONDecodeError:
                return self.fail(400, "bad json")
            if isinstance(req, list):
                resp = [r for r in (handle(app, x) for x in req if isinstance(x, dict)) if r is not None]
                resp = resp or None
            elif isinstance(req, dict):
                resp = handle(app, req)
            else:
                return self.fail(400, "bad request")
            if resp is None:
                self.send_response(202)
                self.send_header("Content-Length", "0")
                self.send_header("Mcp-Session-Id", "tg")
                self.end_headers()
                return
            self.send_json(200, resp, {"Mcp-Session-Id": "tg"})

        def do_PUT(self) -> None:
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
            purge_outbox(outbox_dir, ttl_seconds, keep=keep)
            base = outbox_base(outbox_dir)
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
            self.send_json(
                201,
                {
                    "name": rel,
                    "size": length,
                    "send_with": {"tool": "telegram_send_file", "files": [rel]},
                },
            )

        def do_DELETE(self) -> None:
            if not self.authorized():
                return
            path = self.route()
            target = outbox_path(outbox_dir, path[len("/files/"):]) if path.startswith("/files/") else None
            if target is None or not target.exists():
                return self.fail(404, "not found")
            if target.is_dir():
                shutil.rmtree(target)
            else:
                target.unlink()
            self.send_json(200, {"deleted": str(target.relative_to(outbox_base(outbox_dir)))})

        def send_file(self, target: Path | None) -> None:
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

    return Handler


def serve_http(
    app: McpApp,
    host: str,
    port: int,
    outbox: str | Path,
    token: str,
    ttl_seconds: float,
    keep: Callable[[Path], bool] | None = None,
    hook_handler: Callable[[str, Mapping[str, str], bytes], tuple[int, dict[str, Any]]] | None = None,
) -> None:
    """Start the HTTP MCP server and serve until interrupted."""
    outbox_base(outbox)
    handler = make_handler(app, outbox, token, ttl_seconds, keep=keep, hook_handler=hook_handler)
    Server((host, port), handler).serve_forever()
