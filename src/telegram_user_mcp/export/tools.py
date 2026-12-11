"""MCP tool declarations and server-side job control for background chat exports."""
from __future__ import annotations

import json
import os
import signal
import time
from pathlib import Path
from typing import Any

from telegram_user_mcp.export.models import JOB_RE, new_job_id
from telegram_user_mcp.infrastructure.client_process import ToolContext, ToolSpec, opt_bool
from telegram_user_mcp.infrastructure.errors import UserError
from telegram_user_mcp.infrastructure.logging import get_logger
from telegram_user_mcp.infrastructure.outbox import ttl_seconds
from telegram_user_mcp.infrastructure.webhooks import public_delivery_record, validate_webhook_url

_logger = get_logger(__name__)


def is_active_job(
    path: Path,
    ttl: float | None = None,
    now: float | None = None,
) -> bool:
    """Return True if path belongs to an export job with a fresh progress.json."""
    ttl_val = ttl_seconds() if ttl is None else ttl
    if ttl_val <= 0:
        return False
    current = time.time() if now is None else now
    for candidate in (path, *path.parents):
        if candidate.parent.name == "exports":
            try:
                return current - (candidate / "progress.json").stat().st_mtime <= ttl_val
            except OSError:
                return False
    return False


def _pid_alive(pid: Any) -> bool:
    try:
        os.kill(int(pid), 0)
    except (OSError, TypeError, ValueError):
        return False
    cmdline = f"/proc/{int(pid)}/cmdline"
    if os.path.exists(cmdline):  # Linux: make sure the pid is still our exporter
        with open(cmdline, "rb") as f:
            return b"export" in f.read()
    return True


class ExportJobs:
    """Manages detached background chat export subprocesses."""

    def __init__(self, ctx: ToolContext) -> None:
        self._ctx = ctx
        self._exports_dir = Path(ctx.config.outbox_dir) / "exports"

    def _job_dir(self, job: Any) -> Path | None:
        if not job or not JOB_RE.fullmatch(str(job)):
            return None
        path = self._exports_dir / str(job)
        return path if path.is_dir() else None

    def _job_state(self, job_dir: Path) -> dict[str, Any]:
        try:
            with open(job_dir / "progress.json", encoding="utf-8") as f:
                state = json.load(f)
        except (OSError, json.JSONDecodeError):
            state = {"job": job_dir.name, "status": "starting"}
        if state.get("status") in ("starting", "running", "archiving") and not _pid_alive(state.get("pid")):
            state["status"] = "interrupted"
            state["note"] = "The exporter stopped without finishing (server restart or crash). Start a new export."
        rel = os.path.relpath(job_dir, self._ctx.config.outbox_dir)
        for key in ("result", "archive", "files_dir"):
            if state.get(key):
                if self._ctx.local:
                    state[f"{key}_path"] = str(job_dir / state[key])
                else:
                    state[f"{key}_url"] = f"{self._ctx.config.files_url}/{rel}/{state[key]}"
        if isinstance(state.get("webhook_delivery"), dict):
            state["webhook_delivery"] = public_delivery_record(state["webhook_delivery"])
        state.pop("pid", None)
        return state

    def start(self, a: dict[str, Any]) -> str:
        """Spawn a detached export job and wait briefly for early failures."""
        webhook_url = a.get("webhook_url")
        if webhook_url is not None:
            try:
                validate_webhook_url(webhook_url, self._ctx.config.webhook.allow_hosts)
            except UserError as exc:
                _logger.warning(
                    "export webhook rejected error=%s",
                    exc.code or type(exc).__name__,
                )
                raise ValueError(str(exc)) from exc

        target = a["target"]
        job = new_job_id()
        job_dir = self._exports_dir / job
        job_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        media = a.get("media", "all")
        if isinstance(media, list):
            media = ",".join(media) or "none"
        argv = ["export", target, "--job-dir", str(job_dir), "--media", str(media)]
        if a.get("max_file_mb"):
            argv += ["--max-file-mb", str(int(a["max_file_mb"]))]
        if a.get("after"):
            argv += ["--after", a["after"]]
        if a.get("before"):
            argv += ["--before", a["before"]]
        if not opt_bool(a, "archive", default=True):
            argv.append("--no-archive")
        if opt_bool(a, "keep_files"):
            argv.append("--keep-files")
        if opt_bool(a, "transcribe"):
            argv.append("--transcribe")
        if webhook_url is not None:
            argv += ["--webhook-url", webhook_url]
            if not self._ctx.local:
                argv += ["--public-files-url", self._ctx.config.files_url]

        proc = self._ctx.runner.spawn_detached(argv, job_dir / "export.log")
        _logger.info("export job %s started pid=%d", job, proc.pid)
        if webhook_url is not None:
            _logger.info("export webhook scheduled event=export job=%s", job)

        # Catch quick failures (bad target, not logged in) so the caller sees them at once.
        for _ in range(16):
            if proc.poll() is not None:
                break
            state = self._job_state(job_dir)
            if state.get("status") == "running":
                break
            time.sleep(0.5)

        exit_code = proc.poll()
        if exit_code not in (None, 0):
            _logger.warning("export job %s failed early exit=%s", job, exit_code)
            state = self._job_state(job_dir)
            try:
                with open(job_dir / "export.log", encoding="utf-8") as f:
                    tail = f.read()[-1000:].strip()
            except OSError:
                tail = ""
            return json.dumps(
                {"job": job, "status": "failed", "error": state.get("error") or tail},
                ensure_ascii=False,
            )

        state = self._job_state(job_dir)
        state.update(
            job=job,
            next="Call telegram_export_status with this job to follow progress; "
            "when status is done, download archive_url or result_url.",
        )
        return json.dumps(state, ensure_ascii=False, default=str)

    def status(self, a: dict[str, Any]) -> str:
        """Return progress for one export job or list the latest 20 jobs."""
        job = a.get("job")
        if job:
            job_dir = self._job_dir(job)
            if not job_dir:
                return json.dumps({"error": f"No export job {job}"})
            return json.dumps(self._job_state(job_dir), ensure_ascii=False, default=str)
        jobs = []
        if self._exports_dir.is_dir():
            for name in sorted(os.listdir(self._exports_dir), reverse=True)[:20]:
                job_dir = self._job_dir(name)
                if job_dir:
                    s = self._job_state(job_dir)
                    jobs.append(
                        {
                            k: s.get(k)
                            for k in (
                                "job",
                                "status",
                                "chat",
                                "messages",
                                "files",
                                "bytes",
                                "started_at",
                                "finished_at",
                                "archive_url",
                                "result_url",
                            )
                        }
                    )
        return json.dumps({"jobs": jobs}, ensure_ascii=False, default=str)

    def cancel(self, a: dict[str, Any]) -> str:
        """Send SIGTERM to a running export job."""
        job = a.get("job")
        job_dir = self._job_dir(job)
        if not job_dir:
            return json.dumps({"error": f"No export job {job}"})
        try:
            with open(job_dir / "progress.json", encoding="utf-8") as f:
                pid = json.load(f).get("pid")
        except (OSError, json.JSONDecodeError):
            pid = None
        if not pid or not _pid_alive(pid):
            return json.dumps({"job": job, "status": self._job_state(job_dir).get("status"), "note": "not running"})
        os.kill(int(pid), signal.SIGTERM)
        _logger.info("export job %s cancel sent", job)
        return json.dumps(
            {
                "job": job,
                "status": "cancelling",
                "note": "The exporter stops after the current message; result.json stays valid.",
            }
        )


def tools(ctx: ToolContext) -> list[ToolSpec]:
    """Return MCP tool specifications for background chat exports."""
    cfg = ctx.config
    jobs = ExportJobs(ctx)

    export_http = (
        f'download archive_url (curl -fsS -H "Authorization: Bearer $TOKEN" -o export.zip <archive_url>; '
        f"{cfg.token_hint}). "
    )
    export_local = "open archive_path or result_path, local files on this computer. "
    export_desc = (
        "Export a whole chat in the background, like Telegram Desktop's 'Export chat history': "
        "every message (oldest first) into one result.json plus attachments, packed into export.zip. "
        "Returns a job id at once; follow it with telegram_export_status and "
        + export_http
        + "Other Telegram tools keep working meanwhile. Big chats with media can take hours; "
        "the server deletes exports after a few days."
    )
    assert export_http in export_desc, "telegram_export"
    export_local_desc = export_desc.replace(export_http, export_local)

    status_http = "archive_url and result_url"
    status_local = "archive_path and result_path (local files)"
    status_desc = (
        "Progress of a chat export (messages, files, bytes, status: running, archiving, done, "
        f"failed, cancelled, interrupted) and, when done, {status_http}. "
        "Without job: the latest exports."
    )
    assert status_http in status_desc, "telegram_export_status"
    status_local_desc = status_desc.replace(status_http, status_local)

    return [
        ToolSpec(
            name="telegram_export",
            description=export_desc,
            local_description=export_local_desc,
            input_schema={
                "type": "object",
                "properties": {
                    "target": {"type": "string", "description": "Chat: @username, t.me chat link, numeric id, or me"},
                    "media": {
                        "type": "string",
                        "description": (
                            "Attachments to save: all (default), none, or a comma list of "
                            "photo,video,gif,video_note,voice,audio,sticker,document"
                        ),
                    },
                    "max_file_mb": {"type": "integer", "description": "Skip attachments larger than this many MB"},
                    "after": {"type": "string", "description": "Only from this date, ISO (no offset = UTC)"},
                    "before": {"type": "string", "description": "Only before this date, ISO"},
                    "archive": {"type": "boolean", "description": "false: no export.zip, take files one by one"},
                    "keep_files": {"type": "boolean", "description": "true: keep files/ next to export.zip"},
                    "transcribe": {
                        "type": "boolean",
                        "description": (
                            "true: add Telegram's transcription of voice and video messages "
                            "(Premium; without it stops after the free weekly quota)"
                        ),
                    },
                    "webhook_url": {
                        "type": "string",
                        "description": (
                            "Optional allowlisted http(s) URL to receive a callback when the export finishes"
                        ),
                    },
                },
                "required": ["target"],
            },
            handler=lambda a, _ctx: jobs.start(a),
        ),
        ToolSpec(
            name="telegram_export_status",
            description=status_desc,
            local_description=status_local_desc,
            input_schema={
                "type": "object",
                "properties": {"job": {"type": "string", "description": "Job id from telegram_export"}},
            },
            handler=lambda a, _ctx: jobs.status(a),
        ),
        ToolSpec(
            name="telegram_export_cancel",
            description="Stop a running chat export. What was exported so far stays in result.json.",
            input_schema={
                "type": "object",
                "properties": {"job": {"type": "string"}},
                "required": ["job"],
            },
            handler=lambda a, _ctx: jobs.cancel(a),
        ),
    ]
