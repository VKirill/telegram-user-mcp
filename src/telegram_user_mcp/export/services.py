"""Chat export business logic and streaming job state."""
from __future__ import annotations

import json
import os
import re
import shutil
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Mapping

from telegram_user_mcp.export.gateway import chat_record, export_record, media_kind
from telegram_user_mcp.export.models import EXPORT_FORMAT, media_filter
from telegram_user_mcp.files import FilesGateway, media_ext, rich_media, safe_name
from telegram_user_mcp.infrastructure.config import WebhookConfig
from telegram_user_mcp.infrastructure.errors import UserError
from telegram_user_mcp.infrastructure.logging import get_logger
from telegram_user_mcp.infrastructure.telegram.rpc_errors import flood_wait_seconds
from telegram_user_mcp.infrastructure.webhooks import deliver_webhook
from telegram_user_mcp.messaging import MessagesGateway

log = get_logger(__name__)


class ExportJob:
    """result.json is written as a stream: a crash or cancel still leaves valid JSON."""

    def __init__(self, job_dir: str | Path) -> None:
        self.dir = Path(job_dir)
        self.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.files = self.dir / "files"
        self.progress_path = self.dir / "progress.json"
        self.state: dict[str, Any] = {
            "job": self.dir.name,
            "status": "starting",
            "pid": os.getpid(),
            "started_at": datetime.now(timezone.utc),
            "messages": 0,
            "files": 0,
            "bytes": 0,
            "files_skipped": 0,
            "file_errors": 0,
            "last_message_date": None,
        }
        self._out: Any = None
        self._count = 0
        self._last_save = 0.0

    def save(self, force: bool = False, **changes: Any) -> None:
        """Persist progress.json atomically, throttled unless force=True."""
        self.state.update(changes)
        now = time.monotonic()
        if not force and now - self._last_save < 2:
            return
        self._last_save = now
        self.state["updated_at"] = datetime.now(timezone.utc)
        tmp = self.progress_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, ensure_ascii=False, default=str, indent=2))
        os.replace(tmp, self.progress_path)

    def open(self, header: dict[str, Any]) -> None:
        """Open result.json and write the header and opening messages array."""
        self._out = (self.dir / "result.json").open("w", encoding="utf-8")
        self._out.write("{\n")
        for key, value in header.items():
            self._out.write(f'"{key}": {json.dumps(value, ensure_ascii=False, default=str)},\n')
        self._out.write('"messages": [\n')

    def add(self, record: dict[str, Any]) -> None:
        """Append one message record to result.json."""
        self._out.write((",\n" if self._count else "") + json.dumps(record, ensure_ascii=False, default=str))
        self._count += 1

    def close(self, summary: dict[str, Any]) -> None:
        """Close the messages array and write the summary object."""
        if self._out:
            self._out.write('\n],\n"summary": ' + json.dumps(summary, ensure_ascii=False, default=str) + "\n}\n")
            self._out.close()
            self._out = None


def archive_export(job: ExportJob, keep_files: bool) -> Path:
    """Package result.json and downloaded files into export.zip."""
    archive = job.dir / "export.zip"
    partial = job.dir / "export.zip.partial"
    with zipfile.ZipFile(partial, "w", allowZip64=True) as z:
        z.write(job.dir / "result.json", "result.json", compress_type=zipfile.ZIP_DEFLATED)
        if job.files.exists():
            for path in sorted(job.files.rglob("*")):
                if path.is_file():
                    z.write(path, str(path.relative_to(job.dir)), compress_type=zipfile.ZIP_STORED)
    os.replace(partial, archive)
    if not keep_files and job.files.exists():
        shutil.rmtree(job.files)
    return archive


def _format_error(exc: Exception) -> str:
    wait_seconds = flood_wait_seconds(exc)
    if wait_seconds is not None:
        return f"FloodWaitError: retry after {wait_seconds} s"
    if isinstance(exc, UserError):
        return str(exc)
    return type(exc).__name__


def _serialize_timestamp(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def build_export_webhook_payload(
    state: Mapping[str, Any],
    job_dir: Path,
    outbox_dir: Path,
    *,
    public_files_url: str | None = None,
) -> dict[str, Any]:
    """Build a metadata-only webhook payload for a finished export job."""
    payload: dict[str, Any] = {
        "job": state.get("job"),
        "status": state.get("status"),
        "chat": state.get("chat"),
        "messages": state.get("messages", 0),
        "files": state.get("files", 0),
        "bytes": state.get("bytes", 0),
        "started_at": _serialize_timestamp(state.get("started_at")),
        "finished_at": _serialize_timestamp(state.get("finished_at")),
        "error": state.get("error"),
    }
    if public_files_url:
        base_url = public_files_url.rstrip("/")
        resolved_job = Path(job_dir).resolve()
        resolved_outbox = Path(outbox_dir).resolve()
        if resolved_job.is_relative_to(resolved_outbox):
            rel = resolved_job.relative_to(resolved_outbox).as_posix()
        else:
            rel = f"exports/{Path(job_dir).name}"
        for key in ("result", "archive"):
            if state.get(key):
                payload[f"{key}_url"] = f"{base_url}/{rel}/{state[key]}"
    else:
        for key in ("result", "archive"):
            if state.get(key):
                payload[f"{key}_path"] = str(Path(job_dir) / state[key])
    return payload


def deliver_export_webhook(
    job: ExportJob,
    webhook_url: str,
    *,
    webhook_cfg: WebhookConfig,
    outbox_dir: Path,
    history_path: Path | None = None,
    public_files_url: str | None = None,
    deliver_fn: Callable[..., dict[str, Any]] = deliver_webhook,
) -> dict[str, Any]:
    """Deliver a finished export callback without failing the export result on errors."""
    status = str(job.state.get("status") or "failed")
    event = {
        "done": "export.done",
        "failed": "export.failed",
        "cancelled": "export.cancelled",
    }.get(status, f"export.{status}")
    job_id = job.state.get("job")
    payload = build_export_webhook_payload(
        job.state,
        job.dir,
        outbox_dir,
        public_files_url=public_files_url,
    )
    effective_history = history_path if history_path is not None else webhook_cfg.history_file
    try:
        delivery = deliver_fn(
            webhook_url,
            event,
            payload,
            allow_hosts=webhook_cfg.allow_hosts,
            secret=webhook_cfg.secret or None,
            timeout=webhook_cfg.timeout,
            retries=webhook_cfg.retries,
            history_path=effective_history,
            history_limit=webhook_cfg.history_limit,
        )
        if delivery.get("ok"):
            log.info(
                "export webhook delivered event=%s job=%s ok=%s status=%s",
                event,
                job_id,
                True,
                delivery.get("status_code"),
            )
        else:
            log.warning(
                "export webhook failed event=%s job=%s ok=%s status=%s error=%s",
                event,
                job_id,
                False,
                delivery.get("status_code"),
                delivery.get("error"),
            )
    except Exception as exc:
        err_code = exc.code if isinstance(exc, UserError) and exc.code else type(exc).__name__
        log.warning(
            "export webhook failed event=%s job=%s error=%s",
            event,
            job_id,
            err_code,
        )
        delivery = {
            "event": event,
            "ok": False,
            "status_code": None,
            "error": err_code,
        }

    job.save(force=True, webhook_delivery=delivery)
    return delivery


class ExportService:
    """Orchestrates streaming chat export, media downloads, and archiving."""

    def __init__(self, messages: Any, files: Any, job: ExportJob) -> None:
        self.messages = messages
        self.files = files
        self.job = job
        self.cancelled = False

    def cancel(self) -> None:
        """Request graceful cancellation after the current message."""
        self.cancelled = True

    async def _export_file(self, m: Any, kind: str, args: Any) -> dict[str, Any]:
        f = m.file
        if args.max_file_mb and f.size and f.size > args.max_file_mb * 1024 * 1024:
            self.job.state["files_skipped"] += 1
            return {"skipped": "too_large"}
        folder = self.job.files / kind
        folder.mkdir(parents=True, exist_ok=True)
        ext = f.ext if f.ext and re.fullmatch(r"\.[a-zA-Z0-9]{1,12}", f.ext) else ""
        name = f"{m.id}_" + safe_name(f.name, f"{kind}{ext}")
        if ext and not Path(name).suffix:
            name += ext
        target = folder / name
        partial = target.with_name(target.name + ".partial")
        try:
            result = await self.files.download_media(m, file=str(partial))
        except Exception as exc:
            if flood_wait_seconds(exc) is not None:
                raise
            partial.unlink(missing_ok=True)
            self.job.state["file_errors"] += 1
            return {"error": type(exc).__name__}
        if not result:
            self.job.state["file_errors"] += 1
            return {"error": "no_file"}
        os.replace(result, target)
        size = target.stat().st_size
        self.job.state["files"] += 1
        self.job.state["bytes"] += size
        return {"path": str(target.relative_to(self.job.dir)), "size": size}

    async def _export_rich_file(
        self, m: Any, index: int, kind: str, media: Any, args: Any
    ) -> dict[str, Any]:
        size = getattr(media, "size", None)
        if args.max_file_mb and size and size > args.max_file_mb * 1024 * 1024:
            self.job.state["files_skipped"] += 1
            return {"kind": kind, "skipped": "too_large"}
        folder = self.job.files / kind
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f"{m.id}_rich{index}{media_ext(kind, media)}"
        partial = target.with_name(target.name + ".partial")
        try:
            result = await self.files.download_media(media, file=str(partial))
        except Exception as exc:
            if flood_wait_seconds(exc) is not None:
                raise
            partial.unlink(missing_ok=True)
            self.job.state["file_errors"] += 1
            return {"kind": kind, "error": type(exc).__name__}
        if not result:
            self.job.state["file_errors"] += 1
            return {"kind": kind, "error": "no_file"}
        os.replace(result, target)
        actual_size = target.stat().st_size
        self.job.state["files"] += 1
        self.job.state["bytes"] += actual_size
        return {"kind": kind, "path": str(target.relative_to(self.job.dir)), "size": actual_size}

    async def run(self, args: Any) -> dict[str, Any]:
        """Run the export job and return the final job state."""
        kinds = args.media
        log.info(
            "export started media=%s transcribe=%s",
            ",".join(sorted(kinds)) or "none",
            bool(args.transcribe),
        )
        status, error = "running", None
        try:
            peer, message_id, topic = await self.messages.resolve(args.target)
            if message_id and not topic:
                raise UserError("Export takes a chat, not a message link")
            entity = await self.messages.get_entity(peer)
            chat = chat_record(entity)
            filters = {
                "after": args.after,
                "before": args.before,
                "media": sorted(kinds),
                "max_file_mb": args.max_file_mb,
                "topic_id": topic,
            }
            self.job.open(
                {
                    "format": EXPORT_FORMAT,
                    "chat": chat,
                    "exported_at": datetime.now(timezone.utc),
                    "filters": filters,
                }
            )
            self.job.save(force=True, status="running", chat=chat, filters=filters)
            kwargs: dict[str, Any] = {"reverse": True}
            if args.after:
                kwargs["offset_date"] = args.after
            if topic:
                kwargs["reply_to"] = topic
            async for m in self.messages.iter_messages(peer, **kwargs):
                if self.cancelled:
                    status = "cancelled"
                    break
                if args.before and m.date >= args.before:
                    break
                await self.messages.complete_rich(peer, m)
                kind = media_kind(m)
                record = export_record(m, kind)
                if kind in kinds and m.file:
                    record["file"].update(await self._export_file(m, kind, args))
                rich_files = [(k, x) for k, x in rich_media(m) if k in kinds]
                if rich_files:
                    record["rich_files"] = [
                        await self._export_rich_file(m, i, k, x, args)
                        for i, (k, x) in enumerate(rich_files, 1)
                    ]
                if (
                    args.transcribe
                    and kind in ("voice", "video_note")
                    and not self.job.state.get("transcription_stopped")
                ):
                    try:
                        t = await self.messages.transcribe(peer, m.id, wait=60)
                        record["transcription"] = t["text"] if not t["pending"] else None
                        self.job.state["transcribed"] = self.job.state.get("transcribed", 0) + (
                            0 if t["pending"] else 1
                        )
                        if t["trial_remains"] == 0:
                            self.job.state["transcription_stopped"] = "free weekly quota used up"
                    except UserError as exc:
                        record["transcription_error"] = str(exc)
                        if str(exc).startswith("PREMIUM_ACCOUNT_REQUIRED"):
                            self.job.state["transcription_stopped"] = str(exc)
                self.job.add(record)
                self.job.state["messages"] += 1
                self.job.state["last_message_date"] = m.date
                self.job.save()
            else:
                status = "done"
            if status == "running":
                status = "done"
        except Exception as exc:
            status, error = "failed", _format_error(exc)

        summary: dict[str, Any] = {
            k: self.job.state[k]
            for k in ("messages", "files", "bytes", "files_skipped", "file_errors")
        }
        if args.transcribe:
            summary.update(
                transcribed=self.job.state.get("transcribed", 0),
                transcription_stopped=self.job.state.get("transcription_stopped"),
            )
        summary.update(status=status, error=error, complete=status == "done")
        self.job.close(summary)

        archive = None
        if status == "done" and args.archive:
            self.job.save(force=True, status="archiving")
            try:
                archive = archive_export(self.job, args.keep_files)
            except OSError as exc:
                status, error = "failed", f"archive: {type(exc).__name__}"

        result = self.job.dir / "result.json"
        self.job.save(
            force=True,
            status=status,
            error=error,
            finished_at=datetime.now(timezone.utc),
            result=str(result.relative_to(self.job.dir)) if result.exists() else None,
            archive=str(archive.relative_to(self.job.dir)) if archive else None,
            files_dir="files" if self.job.files.exists() else None,
        )
        if status == "cancelled":
            log.warning("export cancelled")
        elif status == "failed":
            log.warning("export failed error=%s", error)
        log.info(
            "export finished status=%s messages=%d files=%d",
            status,
            self.job.state["messages"],
            self.job.state["files"],
        )
        return self.job.state

    def fail(self, exc: Exception) -> dict[str, Any]:
        """Record a failed export before or without running the message loop."""
        error = _format_error(exc)
        result = self.job.dir / "result.json"
        self.job.save(
            force=True,
            status="failed",
            error=error,
            finished_at=datetime.now(timezone.utc),
            result=str(result.relative_to(self.job.dir)) if result.exists() else None,
            archive=None,
            files_dir="files" if self.job.files.exists() else None,
        )
        log.warning("export failed error=%s", error)
        return self.job.state


async def run_incremental_export(
    client: Any,
    chat_id: int,
    *,
    min_id: int = 0,
    job_dir: Path,
    media: str = "none",
    max_file_mb: int = 0,
) -> dict[str, Any]:
    """Stream messages newer than ``min_id`` into ``job_dir`` using standard export media handling."""
    kinds = media_filter(media)
    msg_gw = MessagesGateway(client)
    files_gw = FilesGateway(client)
    peer, _, _ = await msg_gw.resolve(str(chat_id))
    entity = await msg_gw.get_entity(peer)
    title = getattr(entity, "title", None) or getattr(entity, "first_name", None)

    export_args = SimpleNamespace(max_file_mb=max_file_mb)
    job: ExportJob | None = None
    svc: ExportService | None = None
    count = 0
    max_id = checkpoint_id = min_id
    complete = True

    try:
        async for m in msg_gw.iter_messages(peer, min_id=min_id, reverse=True):
            if isinstance(m.id, int) and m.id <= min_id:
                continue
            if job is None:
                job = ExportJob(job_dir)
                svc = ExportService(msg_gw, files_gw, job)
                job.open(
                    {
                        "format": EXPORT_FORMAT,
                        "chat_id": int(chat_id),
                        "title": title,
                        "min_id": min_id,
                        "media": media,
                    }
                )
            assert svc is not None
            await msg_gw.complete_rich(peer, m)
            if getattr(getattr(m, "rich_message", None), "part", False):
                log.warning("Incremental export paused: full rich message unavailable")
                complete = False
                break
            kind = media_kind(m)
            record = export_record(m, kind)
            if kind in kinds and getattr(m, "file", None):
                record["file"].update(await svc._export_file(m, kind, export_args))
            rich_files = [(k, x) for k, x in rich_media(m) if k in kinds]
            if rich_files:
                record["rich_files"] = [
                    await svc._export_rich_file(m, i, k, x, export_args)
                    for i, (k, x) in enumerate(rich_files, 1)
                ]
            job.add(record)
            count += 1
            if isinstance(m.id, int) and m.id > max_id:
                max_id = m.id
            if job.state["file_errors"]:
                complete = False
                break  # Retry this message from the last fully saved ID next run.
            checkpoint_id = max_id
    except Exception as exc:
        if job is not None:
            job.close(
                {
                    "messages": count,
                    "files": job.state["files"],
                    "bytes": job.state["bytes"],
                    "files_skipped": job.state["files_skipped"],
                    "file_errors": job.state["file_errors"],
                    "min_id": min_id,
                    "max_id": max_id,
                    "status": "failed",
                    "error": _format_error(exc),
                    "complete": False,
                }
            )
        raise

    if job is None:
        return {
            "chat_id": int(chat_id),
            "min_id": min_id,
            "max_id": min_id,
            "count": 0,
            "files": 0,
            "bytes": 0,
            "file_errors": 0,
            "result_path": None,
        }

    summary = {
        "messages": count,
        "files": job.state["files"],
        "bytes": job.state["bytes"],
        "files_skipped": job.state["files_skipped"],
        "file_errors": job.state["file_errors"],
        "min_id": min_id,
        "max_id": max_id,
        "checkpoint_id": checkpoint_id,
        "status": "done" if complete else "partial",
        "complete": complete,
    }
    job.close(summary)
    return {
        "chat_id": int(chat_id),
        "min_id": min_id,
        "max_id": max_id,
        "count": count,
        "checkpoint_id": checkpoint_id,
        "files": job.state["files"],
        "bytes": job.state["bytes"],
        "file_errors": job.state["file_errors"],
        "result_path": str(job.dir / "result.json"),
    }
