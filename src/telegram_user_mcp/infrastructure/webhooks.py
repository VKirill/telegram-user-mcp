"""Shared webhook SSRF allowlist validation, HMAC signing, delivery, and history."""
from __future__ import annotations

import hashlib
import hmac
import http.client
import ipaddress
import json
import os
import re
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import urlparse

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX platforms
    fcntl = None  # type: ignore[assignment]

from telegram_user_mcp.infrastructure.errors import UserError
from telegram_user_mcp.infrastructure.logging import get_logger

_logger = get_logger(__name__)

DELIVERY_RECORD_FIELDS = (
    "delivery_id",
    "timestamp",
    "rule",
    "event",
    "target_host",
    "target_scheme",
    "target_port",
    "ok",
    "status_code",
    "attempts",
    "duration_ms",
    "error",
)

_PROTECTED_HEADERS = frozenset(
    {
        "host",
        "content-type",
        "content-length",
        "transfer-encoding",
        "connection",
        "proxy-connection",
        "keep-alive",
        "te",
        "trailer",
        "upgrade",
        "x-telegram-mcp-event",
        "x-telegram-mcp-delivery",
        "x-telegram-mcp-signature-256",
    }
)
_HEADER_NAME_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")

_DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")

_HISTORY_LOCK = threading.Lock()


def _has_forbidden_header_chars(value: str) -> bool:
    return any(not ch.isprintable() or ord(ch) > 255 for ch in value)


def _validate_custom_header(name: str, value: str) -> tuple[str, str]:
    if not name or not _HEADER_NAME_RE.fullmatch(name):
        raise UserError(f"Invalid webhook header name: {name!r}", code="WEBHOOK_INVALID_HEADER")
    if _has_forbidden_header_chars(value):
        raise UserError(
            f"Webhook header {name!r} must contain printable Latin-1 characters",
            code="WEBHOOK_INVALID_HEADER",
        )
    return name, value


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Reject HTTP redirects so allowlisted webhooks cannot redirect to internal hosts."""

    def redirect_request(  # type: ignore[override]
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> None:
        return None


def _normalize_host_pattern(raw: str) -> str:
    pattern = raw.strip().lower()
    if pattern.startswith("[") and pattern.endswith("]"):
        pattern = pattern[1:-1]
    return pattern.rstrip(".")


def parse_allow_hosts(raw: str) -> tuple[str, ...]:
    """Parse a comma- or whitespace-separated host allowlist into unique lowercase patterns."""
    seen: dict[str, None] = {}
    for part in re.split(r"[,\s]+", (raw or "").strip()):
        host = _normalize_host_pattern(part)
        if host:
            seen.setdefault(host, None)
    return tuple(seen.keys())


def _host_matches(host: str, pattern: str) -> bool:
    if not host or not pattern:
        return False
    if pattern.startswith("*."):
        base = pattern[2:]
        if not base or "*" in base:
            return False
        suffix = pattern[1:]
        return len(host) > len(suffix) and host.endswith(suffix)
    if "*" in pattern:
        return False
    return host == pattern


def validate_webhook_url(url: str, allow_hosts: Sequence[str]) -> str:
    """Validate webhook scheme, forbid userinfo, and enforce host allowlist (fail-closed)."""
    if not isinstance(url, str) or not url or url != url.strip():
        raise UserError("Webhook URL must be a non-empty URL without surrounding whitespace", code="WEBHOOK_INVALID_URL")
    if any(not "!" <= ch <= "~" or ch == "\\" for ch in url):
        raise UserError("Webhook URL contains an invalid character", code="WEBHOOK_INVALID_URL")

    try:
        parsed = urlparse(url)
    except ValueError as exc:
        raise UserError("Invalid webhook URL", code="WEBHOOK_INVALID_URL") from exc
    if parsed.scheme.lower() not in ("http", "https"):
        raise UserError("Webhook URL must use http or https", code="WEBHOOK_INVALID_URL")
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise UserError("Webhook URL must not contain embedded credentials", code="WEBHOOK_INVALID_URL")
    try:
        _ = parsed.port
    except ValueError as exc:
        raise UserError("Webhook URL contains an invalid port", code="WEBHOOK_INVALID_URL") from exc

    host = (parsed.hostname or "").lower().removesuffix(".")
    if "[" in parsed.netloc or "]" in parsed.netloc:
        # Validate the whole authority, not just the substring between brackets.
        if not re.fullmatch(r"\[[0-9A-Fa-f:.]+\](?::[0-9]+)?", parsed.netloc):
            raise UserError("Invalid IPv6 webhook authority", code="WEBHOOK_INVALID_URL")
        try:
            ipaddress.IPv6Address(host)
        except ValueError as exc:
            raise UserError("Invalid IPv6 webhook host", code="WEBHOOK_INVALID_URL") from exc
    elif len(host) > 253 or not all(_DNS_LABEL.fullmatch(label) for label in host.split(".")):
        raise UserError("Invalid webhook host", code="WEBHOOK_INVALID_URL")

    patterns = tuple(p for p in (_normalize_host_pattern(item) for item in allow_hosts) if p)
    if not patterns or not any(_host_matches(host, pattern) for pattern in patterns):
        raise UserError(
            f"Webhook host {host!r} is not allowed by TG_WEBHOOK_ALLOW_HOSTS",
            code="WEBHOOK_HOST_NOT_ALLOWED",
        )
    return url


def sign_payload(body: bytes, secret: str) -> str:
    """Return an HMAC-SHA256 signature header value formatted as ``sha256=<hex>``."""
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def verify_signature(body: bytes, secret: str, header_value: str) -> bool:
    """Constant-time check for an ``X-Telegram-MCP-Signature-256`` / ``X-Hub-Signature-256`` value."""
    if not secret or not header_value:
        return False
    expected = sign_payload(body, secret)
    return hmac.compare_digest(expected.encode("ascii"), header_value.strip().encode("utf-8"))


def _default_transport(
    url: str,
    body: bytes,
    headers: Mapping[str, str],
    timeout: int,
) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=body, headers=dict(headers), method="POST")
    opener = urllib.request.build_opener(_NoRedirectHandler())
    try:
        with opener.open(req, timeout=timeout) as resp:
            status = getattr(resp, "status", None) or resp.getcode()
            return int(status), b""
    except urllib.error.HTTPError as exc:
        try:
            code = int(exc.code)
        finally:
            exc.close()
        return code, b""


def _extract_status_code(result: Any) -> int:
    if isinstance(result, int):
        return result
    if isinstance(result, (tuple, list)) and len(result) >= 1:
        return int(result[0])
    status = getattr(result, "status", None)
    if status is not None:
        return int(status)
    raise ValueError("Unsupported transport response")


def public_delivery_record(record: Mapping[str, Any]) -> dict[str, Any]:
    """Drop private fields (including paths saved by earlier versions)."""
    return {key: record.get(key) for key in DELIVERY_RECORD_FIELDS}


def append_delivery_record(
    path: Path,
    record: Mapping[str, Any],
    *,
    limit: int = 200,
) -> None:
    """Append a metadata-only delivery record to a 0o600 JSONL file and trim to ``limit``."""
    clean = public_delivery_record(record)
    serialized = json.dumps(clean, ensure_ascii=False, separators=(",", ":"))
    target = Path(path)

    with _HISTORY_LOCK:
        target.parent.mkdir(parents=True, exist_ok=True)
        lock_path = target.parent / f".{target.name}.lock"
        lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            if fcntl is not None:
                fcntl.flock(lock_fd, fcntl.LOCK_EX)
            try:
                lines: list[str] = []
                if target.exists():
                    raw_text = target.read_text(encoding="utf-8")
                    lines = [line for line in raw_text.splitlines() if line.strip()]
                lines.append(serialized)
                if limit <= 0:
                    kept: list[str] = []
                else:
                    kept = lines[-limit:]
                content = ("\n".join(kept) + "\n") if kept else ""

                fd, tmp_name = tempfile.mkstemp(prefix=".wh-", suffix=".tmp", dir=str(target.parent))
                try:
                    os.chmod(tmp_name, 0o600)
                    with os.fdopen(fd, "w", encoding="utf-8") as handle:
                        handle.write(content)
                    os.replace(tmp_name, target)
                    os.chmod(target, 0o600)
                except Exception:
                    if os.path.exists(tmp_name):
                        os.unlink(tmp_name)
                    raise
            finally:
                if fcntl is not None:
                    fcntl.flock(lock_fd, fcntl.LOCK_UN)
        finally:
            os.close(lock_fd)


def read_delivery_history(
    path: Path,
    *,
    limit: int = 50,
    rule: str | None = None,
) -> list[dict[str, Any]]:
    """Read up to ``limit`` most recent delivery metadata records (newest first), optionally filtered by ``rule``."""
    target = Path(path)
    if limit <= 0 or not target.exists():
        return []
    records: list[dict[str, Any]] = []
    for line in target.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        try:
            item = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if not isinstance(item, dict):
            continue
        if rule is not None and item.get("rule") != rule:
            continue
        records.append(public_delivery_record(item))
    return list(reversed(records[-limit:]))


def deliver_webhook(
    url: str,
    event: str,
    payload: Mapping[str, Any],
    *,
    allow_hosts: Sequence[str],
    secret: str | None = None,
    headers: Mapping[str, str] | None = None,
    timeout: int = 15,
    retries: int = 3,
    history_path: Path | None = None,
    history_limit: int = 200,
    rule_name: str | None = None,
    transport: Callable[..., Any] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    cancelled: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Validate ``url`` against ``allow_hosts`` and POST JSON ``payload`` with HMAC and retries.

    ``retries`` specifies the maximum number of delivery attempts (minimum 1).
    Transient network errors, HTTP 429, and HTTP 5xx responses are retried with
    exponential backoff; other HTTP 4xx/3xx responses fail immediately without retry.
    """
    try:
        validated_url = validate_webhook_url(url, allow_hosts)
    except UserError as exc:
        _logger.warning("webhook rejected event=%s error=%s", event, exc.code or type(exc).__name__)
        raise

    parsed = urlparse(validated_url)
    target_host = (parsed.hostname or "").lower()
    delivery_id = str(uuid.uuid4())
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    req_headers: dict[str, str] = {}
    if headers:
        for key, value in headers.items():
            key_str = str(key)
            val_str = str(value)
            if key_str.lower() in _PROTECTED_HEADERS:
                continue
            clean_key, clean_val = _validate_custom_header(key_str, val_str)
            req_headers[clean_key] = clean_val
    req_headers["Host"] = parsed.netloc
    req_headers["Content-Type"] = "application/json"
    req_headers["X-Telegram-MCP-Event"] = event
    req_headers["X-Telegram-MCP-Delivery"] = delivery_id
    if secret:
        req_headers["X-Telegram-MCP-Signature-256"] = sign_payload(body, secret)

    max_attempts = max(1, int(retries))
    send_fn = _default_transport if transport is None else transport

    started = time.monotonic()
    ok = False
    status_code: int | None = None
    error: str | None = None
    attempts = 0
    retryable = False

    for attempt in range(1, max_attempts + 1):
        if cancelled is not None and cancelled():
            status_code = None
            error = "rule_changed"
            retryable = False
            break
        attempts = attempt
        _logger.debug(
            "webhook start delivery=%s event=%s host=%s attempt=%d",
            delivery_id,
            event,
            target_host,
            attempt,
        )
        try:
            result = send_fn(validated_url, body, req_headers, timeout)
            status_code = _extract_status_code(result)
            if 200 <= status_code < 300:
                ok = True
                error = None
                retryable = False
                break
            ok = False
            error = f"HTTP {status_code}"
            retryable = status_code == 429 or 500 <= status_code <= 599
        except urllib.error.HTTPError as exc:
            status_code = int(exc.code)
            ok = False
            error = f"HTTP {status_code}"
            retryable = status_code == 429 or 500 <= status_code <= 599
        except UnicodeEncodeError as exc:
            status_code = None
            error = type(exc).__name__
            retryable = False
        except (http.client.HTTPException, urllib.error.URLError, OSError) as exc:
            status_code = None
            ok = False
            error = type(exc).__name__
            retryable = True

        if not retryable or attempt >= max_attempts:
            break
        delay = min(30.0, 0.5 * (2 ** (attempt - 1)))
        sleep_fn(delay)

    duration_ms = int(round((time.monotonic() - started) * 1000))
    record: dict[str, Any] = {
        "delivery_id": delivery_id,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "rule": rule_name,
        "event": event,
        "target_host": target_host,
        "target_scheme": parsed.scheme,
        "target_port": parsed.port,
        "ok": ok,
        "status_code": status_code,
        "attempts": attempts,
        "duration_ms": duration_ms,
        "error": error,
    }

    if not ok and retryable:
        _logger.warning("webhook exhausted event=%s error=%s", event, error or "unknown")
    _logger.info(
        "webhook done delivery=%s event=%s ok=%s status=%s ms=%d",
        delivery_id,
        event,
        ok,
        status_code,
        duration_ms,
    )

    if history_path is not None:
        append_delivery_record(Path(history_path), record, limit=history_limit)

    return record
