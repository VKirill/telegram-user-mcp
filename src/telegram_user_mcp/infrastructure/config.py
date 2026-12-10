"""Path and environment configuration loaders for client, server, and triggers."""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

REPO_ROOT = Path(__file__).resolve().parents[3]


@dataclass(frozen=True)
class ClientPaths:
    """Resolved filesystem paths and runtime settings for the Telegram client."""

    root: Path
    private_dir: Path
    outbox_dir: Path
    stack_dir: Path
    device_model: str
    lock_wait: int


@dataclass(frozen=True)
class ServerConfig:
    """Resolved paths and network settings for the MCP server."""

    root: Path
    account: str
    script: Path
    python: Path
    private_dir: Path
    timeout: int
    outbox_dir: Path
    host: str
    port: str
    public_url: str
    files_url: str
    token_hint: str


@dataclass(frozen=True)
class TriggerPaths:
    """Resolved paths and settings for the incoming-message trigger listener."""

    root: Path
    account: str
    private_dir: Path
    device_model: str
    rules_file: Path
    action_timeout: int


def client_paths(
    launcher_dir: str | Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> ClientPaths:
    """Resolve client paths matching client/tg.py across all install layouts."""
    env = os.environ if environ is None else environ
    root = Path(launcher_dir).resolve() if launcher_dir is not None else (REPO_ROOT / "client")
    default_private = (
        root.parent / "accounts" / env.get("TG_ACCOUNT_DIR", "main") / "private"
        if root.name == "client"
        else root / "private"
    )
    private_dir = Path(env.get("TG_PRIVATE_DIR") or default_private)
    device_model = env.get("TG_DEVICE_MODEL", "telegram-user-mcp")
    stack_dir = (
        root.parent.parent
        if root.parent.name == "accounts"
        else (root.parent if root.name == "client" else private_dir.parent)
    )
    outbox_dir = Path(env.get("TG_OUTBOX") or (stack_dir / "outbox"))
    lock_wait = int(env.get("TG_LOCK_WAIT", "60"))
    return ClientPaths(
        root=root,
        private_dir=private_dir,
        outbox_dir=outbox_dir,
        stack_dir=stack_dir,
        device_model=device_model,
        lock_wait=lock_wait,
    )


def server_config(
    root: str | Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> ServerConfig:
    """Resolve MCP server paths and URLs matching tg_mcp.py."""
    env = os.environ if environ is None else environ
    resolved_root = Path(env.get("TG_ROOT") or (root if root is not None else REPO_ROOT)).resolve()
    account = env.get("TG_ACCOUNT_DIR", "main")
    account_script = resolved_root / "accounts" / account / "tg.py"
    script = Path(
        env.get("TG_SCRIPT")
        or (account_script if account_script.exists() else resolved_root / "client" / "tg.py")
    )
    venv_python = resolved_root / "venv" / "bin" / "python"
    python = Path(
        env.get("TG_PYTHON") or (venv_python if venv_python.exists() else sys.executable)
    )
    private_dir = Path(
        env.get("TG_PRIVATE_DIR") or (resolved_root / "accounts" / account / "private")
    )
    timeout = int(env.get("TG_TIMEOUT", "180"))
    outbox_dir = Path(env.get("TG_OUTBOX") or (resolved_root / "outbox"))
    host = env.get("TG_MCP_HOST", "127.0.0.1")
    port = env.get("TG_MCP_PORT", "12020")
    public_url = (env.get("TG_MCP_PUBLIC_URL") or f"http://{host}:{port}").rstrip("/")
    files_url = public_url + "/files"
    token_hint = env.get(
        "TG_MCP_TOKEN_HINT",
        "TOKEN is the bearer token configured on the server",
    )
    return ServerConfig(
        root=resolved_root,
        account=account,
        script=script,
        python=python,
        private_dir=private_dir,
        timeout=timeout,
        outbox_dir=outbox_dir,
        host=host,
        port=port,
        public_url=public_url,
        files_url=files_url,
        token_hint=token_hint,
    )


def trigger_paths(
    launcher_dir: str | Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> TriggerPaths:
    """Resolve trigger listener paths matching tg_triggers.py."""
    env = os.environ if environ is None else environ
    base = Path(launcher_dir).resolve() if launcher_dir is not None else REPO_ROOT
    root = Path(env.get("TG_ROOT") or base)
    account = env.get("TG_ACCOUNT_DIR", "main")
    private_dir = Path(
        env.get("TG_PRIVATE_DIR") or (root / "accounts" / account / "private")
    )
    device_model = env.get("TG_DEVICE_MODEL", "telegram-user-mcp")
    rules_file = Path(
        env.get("TG_TRIGGERS_FILE", root / "triggers" / f"{account}.json")
    )
    action_timeout = int(env.get("TG_TRIGGER_TIMEOUT", "60"))
    return TriggerPaths(
        root=root,
        account=account,
        private_dir=private_dir,
        device_model=device_model,
        rules_file=rules_file,
        action_timeout=action_timeout,
    )
