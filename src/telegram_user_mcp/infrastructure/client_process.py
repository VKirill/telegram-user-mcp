"""Subprocess runner and tool specification primitives for the MCP server."""
from __future__ import annotations

import os
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

from .config import ServerConfig
from .logging import get_logger

logger = get_logger(__name__)


def opt_bool(args: Mapping[str, Any], key: str, *, default: bool = False) -> bool:
    """Return a strict boolean argument value, rejecting strings like 'false' or numbers."""
    val = args.get(key)
    if val is None:
        return default
    if not isinstance(val, bool):
        raise ValueError(f"{key} must be a boolean (true or false)")
    return val


def opt_list(args: Mapping[str, Any], key: str, *, required: bool = False) -> list[Any]:
    """Return a list argument value, rejecting non-array types such as strings."""
    if key not in args or args[key] is None:
        if required:
            raise KeyError(key)
        return []
    val = args[key]
    if not isinstance(val, list):
        raise ValueError(f"{key} must be an array")
    return val


def validate_tool_args(schema: Mapping[str, Any], args: Any) -> None:
    """Validate top-level MCP tool arguments against the declared JSON schema types."""
    if not isinstance(args, Mapping):
        raise ValueError("Tool arguments must be a JSON object")
    properties = schema.get("properties")
    if not isinstance(properties, Mapping):
        return
    for key, prop in properties.items():
        if key not in args or args[key] is None or not isinstance(prop, Mapping):
            continue
        val = args[key]
        expected = prop.get("type")
        if expected == "boolean":
            if not isinstance(val, bool):
                raise ValueError(f"{key} must be a boolean (true or false)")
        elif expected == "array":
            if not isinstance(val, list):
                raise ValueError(f"{key} must be an array")
        elif expected == "object":
            if not isinstance(val, Mapping):
                raise ValueError(f"{key} must be a JSON object")
        elif expected == "integer":
            if isinstance(val, bool):
                raise ValueError(f"{key} must be an integer")
            if isinstance(val, float):
                raise ValueError(f"{key} must be an integer")
            if not isinstance(val, int):
                try:
                    int(val)
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"{key} must be an integer") from exc
        elif expected == "number":
            if isinstance(val, bool):
                raise ValueError(f"{key} must be a number")
            if not isinstance(val, (int, float)):
                try:
                    float(val)
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"{key} must be a number") from exc
        elif expected == "string":
            if key == "media" and isinstance(val, list):
                continue
            if not isinstance(val, str):
                raise ValueError(f"{key} must be a string")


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
