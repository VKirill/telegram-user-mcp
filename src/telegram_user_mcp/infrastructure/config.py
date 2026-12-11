"""Path and environment configuration loaders for client, server, and triggers."""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

from .webhooks import parse_allow_hosts

REPO_ROOT = Path(__file__).resolve().parents[3]


def _parse_int(env: Mapping[str, str], key: str, default: int, *, minimum: int) -> int:
    raw = env.get(key)
    if raw is None or raw.strip() == "":
        return default
    value = int(raw)
    if value < minimum:
        raise ValueError(f"{key} must be >= {minimum}")
    return value


@dataclass(frozen=True)
class WebhookConfig:
    """Resolved webhook allowlist, signing secret, retry settings, and history/hook paths."""

    allow_hosts: tuple[str, ...] = ()
    secret: str = field(default="", repr=False)
    timeout: int = 15
    retries: int = 3
    history_limit: int = 200
    inbound_hooks_file: Path | None = None
    history_file: Path | None = None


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
    rules_file: Path | None = None
    inbound_hooks_file: Path | None = None
    webhook_history_file: Path | None = None
    webhook_state_file: Path | None = None
    webhook: WebhookConfig = field(default_factory=WebhookConfig)

    def __post_init__(self) -> None:
        if self.rules_file is None:
            object.__setattr__(self, "rules_file", self.root / "triggers" / f"{self.account}.json")
        if self.inbound_hooks_file is None:
            object.__setattr__(
                self,
                "inbound_hooks_file",
                self.webhook.inbound_hooks_file
                or (self.root / "triggers" / f"{self.account}.inbound.json"),
            )
        if self.webhook_history_file is None:
            object.__setattr__(
                self,
                "webhook_history_file",
                self.webhook.history_file or (self.private_dir / "webhook-deliveries.jsonl"),
            )
        if self.webhook_state_file is None:
            object.__setattr__(self, "webhook_state_file", self.private_dir / "webhook-state.json")


@dataclass(frozen=True)
class TriggerPaths:
    """Resolved paths and settings for the incoming-message trigger listener."""

    root: Path
    account: str
    private_dir: Path
    device_model: str
    rules_file: Path
    action_timeout: int
    inbound_hooks_file: Path | None = None
    webhook_history_file: Path | None = None
    webhook_state_file: Path | None = None
    webhook: WebhookConfig = field(default_factory=WebhookConfig)

    outbox_dir: Path | None = None

    def __post_init__(self) -> None:
        if self.outbox_dir is None:
            object.__setattr__(self, "outbox_dir", _outbox_dir({}, self.root))
        if self.inbound_hooks_file is None:
            object.__setattr__(
                self,
                "inbound_hooks_file",
                self.webhook.inbound_hooks_file
                or (self.root / "triggers" / f"{self.account}.inbound.json"),
            )
        if self.webhook_history_file is None:
            object.__setattr__(
                self,
                "webhook_history_file",
                self.webhook.history_file or (self.private_dir / "webhook-deliveries.jsonl"),
            )
        if self.webhook_state_file is None:
            object.__setattr__(self, "webhook_state_file", self.private_dir / "webhook-state.json")


def webhook_config(
    root: str | Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> WebhookConfig:
    """Resolve webhook SSRF allowlist, signing secret, retry settings, and file paths."""
    env = os.environ if environ is None else environ
    resolved_root = Path(env.get("TG_ROOT") or (root if root is not None else REPO_ROOT)).resolve()
    account = env.get("TG_ACCOUNT_DIR", "main")
    private_dir = Path(
        env.get("TG_PRIVATE_DIR") or (resolved_root / "accounts" / account / "private")
    )
    allow_hosts = parse_allow_hosts(env.get("TG_WEBHOOK_ALLOW_HOSTS", ""))

    raw_secret = env.get("TG_WEBHOOK_SECRET", "")
    if raw_secret:
        secret = raw_secret
    else:
        secret_file = env.get("TG_WEBHOOK_SECRET_FILE", "").strip()
        if secret_file and os.path.exists(secret_file):
            secret = Path(secret_file).read_text(encoding="utf-8").rstrip("\r\n")
        else:
            secret = ""

    timeout = _parse_int(env, "TG_WEBHOOK_TIMEOUT", 15, minimum=1)
    retries = _parse_int(env, "TG_WEBHOOK_RETRIES", 3, minimum=0)
    history_limit = _parse_int(env, "TG_WEBHOOK_HISTORY_LIMIT", 200, minimum=1)
    inbound_hooks_file = Path(
        env.get("TG_INBOUND_HOOKS_FILE") or (resolved_root / "triggers" / f"{account}.inbound.json")
    )
    history_file = Path(
        env.get("TG_WEBHOOK_HISTORY_FILE") or (private_dir / "webhook-deliveries.jsonl")
    )
    return WebhookConfig(
        allow_hosts=allow_hosts,
        secret=secret,
        timeout=timeout,
        retries=retries,
        history_limit=history_limit,
        inbound_hooks_file=inbound_hooks_file,
        history_file=history_file,
    )


def _outbox_dir(env: Mapping[str, str], root: Path) -> Path:
    return Path(env.get("TG_OUTBOX") or (root / "outbox"))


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
    outbox_dir = _outbox_dir(env, stack_dir)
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
    outbox_dir = _outbox_dir(env, resolved_root)
    host = env.get("TG_MCP_HOST", "127.0.0.1")
    port = env.get("TG_MCP_PORT", "12020")
    public_url = (env.get("TG_MCP_PUBLIC_URL") or f"http://{host}:{port}").rstrip("/")
    files_url = public_url + "/files"
    token_hint = env.get(
        "TG_MCP_TOKEN_HINT",
        "TOKEN is the bearer token configured on the server",
    )
    wh = webhook_config(root=resolved_root, environ=env)
    rules_file = Path(
        env.get("TG_TRIGGERS_FILE") or (resolved_root / "triggers" / f"{account}.json")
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
        rules_file=rules_file,
        inbound_hooks_file=wh.inbound_hooks_file,
        webhook_history_file=wh.history_file,
        webhook_state_file=private_dir / "webhook-state.json",
        webhook=wh,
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
    wh = webhook_config(root=root, environ=env)
    inbound_hooks_file = Path(
        env.get("TG_INBOUND_HOOKS_FILE") or (root / "triggers" / f"{account}.inbound.json")
    )
    webhook_history_file = Path(
        env.get("TG_WEBHOOK_HISTORY_FILE") or (private_dir / "webhook-deliveries.jsonl")
    )
    return TriggerPaths(
        root=root,
        account=account,
        private_dir=private_dir,
        device_model=device_model,
        rules_file=rules_file,
        action_timeout=action_timeout,
        outbox_dir=_outbox_dir(env, root),
        inbound_hooks_file=inbound_hooks_file,
        webhook_history_file=webhook_history_file,
        webhook_state_file=private_dir / "webhook-state.json",
        webhook=wh,
    )
