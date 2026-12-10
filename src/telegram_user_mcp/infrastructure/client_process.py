"""Subprocess runner and tool specification primitives for the MCP server."""
from __future__ import annotations

import os
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .config import ServerConfig
from .logging import get_logger

logger = get_logger(__name__)


@dataclass(frozen=True)
class ToolContext:
    """Runtime dependencies passed to tool handlers and post-processors."""

    config: ServerConfig
    runner: ClientRunner
    local: bool


@dataclass(frozen=True)
class ToolSpec:
    """Declarative specification for a single MCP tool."""

    name: str
    description: str
    input_schema: dict[str, Any]
    argv: Callable[[dict[str, Any]], list[str]] | None = None
    stdin: Callable[[dict[str, Any]], str | None] | None = None
    post: Callable[[str, ToolContext], str] | None = None
    handler: Callable[[dict[str, Any], ToolContext], str] | None = None
    timeout: int | None = None
    local_description: str | None = None

    def public(self, local: bool = False) -> dict[str, Any]:
        """Return the public MCP tool schema dictionary."""
        description = (
            self.local_description
            if local and self.local_description is not None
            else self.description
        )
        return {
            "name": self.name,
            "description": description,
            "inputSchema": self.input_schema,
        }


class ClientRunner:
    """Executes the Telethon client CLI as an isolated subprocess."""

    def __init__(self, config: ServerConfig) -> None:
        self._config = config

    def env(self) -> dict[str, str]:
        """Build subprocess environment with TG_OUTBOX and TG_PRIVATE_DIR defaults."""
        env = dict(os.environ)
        env.setdefault("TG_OUTBOX", str(self._config.outbox_dir))
        account_script = self._config.root / "accounts" / self._config.account / "tg.py"
        if self._config.script != account_script:
            # A shared client script keeps each account's session in its own folder.
            env.setdefault("TG_PRIVATE_DIR", str(self._config.private_dir))
        return env

    def run(
        self,
        argv: list[str],
        timeout: int | None = None,
        stdin: str | None = None,
    ) -> str:
        """Run the client script synchronously and return formatted output or error."""
        effective_timeout = timeout or self._config.timeout
        cmd_name = argv[0] if argv else ""
        logger.debug("client %s started", cmd_name)
        start = time.monotonic()
        try:
            proc = subprocess.run(
                [str(self._config.python), str(self._config.script), *argv],
                capture_output=True,
                text=True,
                timeout=effective_timeout,
                env=self.env(),
                input=stdin,
            )
        except subprocess.TimeoutExpired:
            logger.warning("client %s timeout after %ss", cmd_name, effective_timeout)
            return f"Timeout {effective_timeout} s: the command did not finish"

        elapsed = time.monotonic() - start
        logger.debug("client %s exit=%d in %.2fs", cmd_name, proc.returncode, elapsed)
        out = (proc.stdout or "").strip()
        err = (proc.stderr or "").strip()
        if proc.returncode != 0:
            return f"Error (exit {proc.returncode}): {out or err or 'no output'}"
        return out or "(empty response)"

    def spawn_detached(
        self,
        argv: list[str],
        log_path: Path | str,
    ) -> subprocess.Popen[bytes]:
        """Spawn the client script in a new session, redirecting output to log_path."""
        cmd_name = argv[0] if argv else ""
        with open(log_path, "ab") as log:
            proc = subprocess.Popen(
                [str(self._config.python), str(self._config.script), *argv],
                stdout=log,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                env=self.env(),
                start_new_session=True,
            )
        logger.info("detached client %s pid=%d", cmd_name, proc.pid)
        return proc
