"""Unit tests for export services."""
from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from telethon import types

from telegram_user_mcp.export.gateway import media_kind
from telegram_user_mcp.export.models import EXPORT_FORMAT, media_filter
from telegram_user_mcp.export.services import ExportJob, ExportService
from telegram_user_mcp.infrastructure.errors import UserError


def msg(id: int, text: str = "", kind: str | None = None, size: int = 10, name: str | None = None, day: int = 1):
    flags = {k: None for k in ("gif", "video_note", "voice", "sticker", "video", "audio", "photo", "document")}
    media = None
    file = None
    if kind == "webpage":
        media = types.MessageMediaWebPage(webpage=types.WebPageEmpty(id=1))
        flags["photo"] = object()
    elif kind:
        media = object()
        flags[kind] = object()
        if kind != "photo":
            flags["document"] = object()
        file = SimpleNamespace(name=name, size=size, mime_type="application/x-test", ext=".bin", duration=None)
    return SimpleNamespace(
        id=id,
        date=datetime(2026, 1, day, tzinfo=timezone.utc),
        edit_date=None,
        sender_id=7,
        sender=None,
        raw_text=text,
        reply_to_msg_id=None,
        grouped_id=None,
        views=None,
        forwards=None,
        action=None,
        entities=None,
        fwd_from=None,
        media=media,
        file=file,
        **flags,
    )


class FakeMessagesGateway:
    def __init__(self, messages, *, cancel_after=None, transcribe_fn=None) -> None:
        self.messages = messages
        self.cancel_after = cancel_after
        self.transcribe_fn = transcribe_fn
        self.service: ExportService | None = None

    async def resolve(self, target):
        return "peer", None, None

    async def get_entity(self, peer):
        return SimpleNamespace(id=42, title="Test chat", username="test")

    async def complete_rich(self, peer, m):
        return None

    async def iter_messages(self, peer, **kw):
        assert kw.get("reverse") is True
        for m in self.messages:
            if kw.get("offset_date") and m.date < kw["offset_date"]:
                continue
            if self.cancel_after is not None and m.id > self.cancel_after and self.service is not None:
                self.service.cancel()
            yield m

    async def transcribe(self, peer, msg_id, wait=60):
        if self.transcribe_fn is None:
            raise AssertionError("transcribe called unexpectedly")
        return await self.transcribe_fn(peer, msg_id, wait=wait)


class FakeFilesGateway:
    def __init__(self, fail_ids=None) -> None:
        self.fail_ids = fail_ids or set()

    async def download_media(self, m, file):
        if m.id in self.fail_ids:
            raise ConnectionError("boom")
        Path(file).write_bytes(b"x" * m.file.size)
        return file


class ExportServicesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.messages = [
            msg(1, "hello"),
            msg(2, "photo", "photo", size=5),
            msg(3, "link preview", "webpage"),
            msg(4, "doc", "document", size=7, name="Отчёт 2026.pdf"),
            msg(5, "big video", "video", size=3 * 1024 * 1024, day=2),
            msg(6, "broken", "document", size=4, name="bad.bin", day=3),
        ]

    def run_export(self, *, messages=None, fail_ids=None, cancel_after=None, transcribe_fn=None, **kw):
        args = dict(
            target="@test",
            job_dir=str(self.tmp / "job"),
            media=media_filter("all"),
            max_file_mb=2,
            after=None,
            before=None,
            archive=True,
            keep_files=False,
            transcribe=False,
        )
        args.update(kw)
        job = ExportJob(args["job_dir"])
        job.save(force=True)
        mgw = FakeMessagesGateway(
            self.messages if messages is None else messages,
            cancel_after=cancel_after,
            transcribe_fn=transcribe_fn,
        )
        fgw = FakeFilesGateway(fail_ids={6} if fail_ids is None else fail_ids)
        service = ExportService(mgw, fgw, job)
        mgw.service = service
        with (
            patch("telegram_user_mcp.export.gateway.utils.get_peer_id", return_value=-1000042),
            patch(
                "telegram_user_mcp.export.gateway.utils.get_display_name",
                side_effect=lambda e: getattr(e, "title", None),
            ),
        ):
            asyncio.run(service.run(SimpleNamespace(**args)))
        job_dir = Path(args["job_dir"])
        return job_dir, json.loads((job_dir / "progress.json").read_text())

    # ported from client/tests/test_export.py::Export.test_full_export_with_files_and_zip
    def test_full_export_with_files_and_zip(self) -> None:
        job, state = self.run_export()
        self.assertEqual(state["status"], "done")
        self.assertEqual(
            (state["messages"], state["files"], state["files_skipped"], state["file_errors"]),
            (6, 2, 1, 1),
        )
        self.assertEqual(state["archive"], "export.zip")
        self.assertFalse((job / "files").exists())
        result = json.loads((job / "result.json").read_text())
        self.assertEqual(result["format"], EXPORT_FORMAT)
        self.assertEqual(result["chat"]["title"], "Test chat")
        self.assertEqual([m["id"] for m in result["messages"]], [1, 2, 3, 4, 5, 6])
        self.assertTrue(result["summary"]["complete"])
        by_id = {m["id"]: m for m in result["messages"]}
        self.assertEqual(by_id[3]["media_type"], "webpage")
        self.assertNotIn("file", by_id[3])
        self.assertEqual(by_id[4]["file"]["path"], "files/document/4_Отчёт_2026.pdf")
        self.assertEqual(by_id[5]["file"]["skipped"], "too_large")
        self.assertEqual(by_id[6]["file"]["error"], "ConnectionError")
        with zipfile.ZipFile(job / "export.zip") as z:
            names = set(z.namelist())
        self.assertEqual(names, {"result.json", "files/photo/2_photo.bin", "files/document/4_Отчёт_2026.pdf"})
        self.assertFalse(list(job.rglob("*.partial")))

    # ported from client/tests/test_export.py::Export.test_no_media_no_archive_period
    def test_no_media_no_archive_period(self) -> None:
        job, state = self.run_export(
            media=media_filter("none"),
            archive=False,
            after=datetime(2026, 1, 2, tzinfo=timezone.utc),
            before=datetime(2026, 1, 3, tzinfo=timezone.utc),
        )
        self.assertEqual(state["status"], "done")
        self.assertIsNone(state.get("archive"))
        result = json.loads((job / "result.json").read_text())
        self.assertEqual([m["id"] for m in result["messages"]], [5])
        self.assertIsNone(result["messages"][0]["file"]["path"])

    # ported from client/tests/test_export.py::Export.test_cancel_leaves_valid_json
    def test_cancel_leaves_valid_json(self) -> None:
        job, state = self.run_export(cancel_after=2)
        self.assertEqual(state["status"], "cancelled")
        self.assertIsNone(state.get("archive"))
        result = json.loads((job / "result.json").read_text())
        self.assertEqual([m["id"] for m in result["messages"]], [1, 2])
        self.assertFalse(result["summary"]["complete"])

    # ported from client/tests/test_export.py::Export.test_transcribe_voice_messages
    def test_transcribe_voice_messages(self) -> None:
        messages = [msg(1, "hi"), msg(2, "", "voice", size=3), msg(3, "", "voice", size=3)]
        calls = []

        async def fake_transcribe(peer, msg_id, wait=60):
            calls.append(msg_id)
            if msg_id == 3:
                raise UserError("PREMIUM_ACCOUNT_REQUIRED: needs Telegram Premium")
            return {
                "message_id": msg_id,
                "text": "привет",
                "pending": False,
                "trial_remains": 1,
                "trial_resets_at": None,
            }

        job, _state = self.run_export(
            messages=messages,
            fail_ids=set(),
            transcribe=True,
            archive=False,
            transcribe_fn=fake_transcribe,
        )
        result = json.loads((job / "result.json").read_text())
        by_id = {m["id"]: m for m in result["messages"]}
        self.assertEqual(by_id[2]["transcription"], "привет")
        self.assertIn("PREMIUM_ACCOUNT_REQUIRED", by_id[3]["transcription_error"])
        self.assertEqual(result["summary"]["transcribed"], 1)
        self.assertIn("PREMIUM", result["summary"]["transcription_stopped"])
        self.assertEqual(calls, [2, 3])

    # ported from client/tests/test_export.py::Export.test_media_filter
    def test_media_filter(self) -> None:
        self.assertEqual(media_filter("none"), set())
        self.assertEqual(media_filter("photo, video"), {"photo", "video"})
        with self.assertRaises(Exception):
            media_filter("photo,exe")

    # ported from client/tests/test_export.py::Export.test_media_kind
    def test_media_kind(self) -> None:
        self.assertIsNone(media_kind(msg(1)))
        self.assertEqual(media_kind(msg(1, kind="webpage")), "webpage")
        self.assertEqual(media_kind(msg(1, kind="voice")), "voice")
        self.assertEqual(media_kind(msg(1, kind="photo")), "photo")
