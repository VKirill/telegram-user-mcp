"""Stdio JSON-RPC transport for local MCP clients."""
from __future__ import annotations

import json
import sys
from typing import IO

from telegram_user_mcp.infrastructure.logging import get_logger
from telegram_user_mcp.infrastructure.mcp.jsonrpc import McpApp, handle

_logger = get_logger(__name__)


def serve_stdio(
    app: McpApp,
    stdin: IO[str] | None = None,
    stdout: IO[str] | None = None,
) -> None:
    """Read one JSON-RPC request per line from stdin and write responses to stdout."""
    in_stream = sys.stdin if stdin is None else stdin
    out_stream = sys.stdout if stdout is None else stdout
    for line in in_stream:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            _logger.debug("invalid JSON line skipped")
            continue
        resp = handle(app, req)
        if resp is not None:
            out_stream.write(json.dumps(resp, ensure_ascii=False) + "\n")
            out_stream.flush()
