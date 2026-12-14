"""Tests for files.services (ported from legacy client/tests)."""
from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from telegram_user_mcp import messaging
from telegram_user_mcp.files.services import DownloadService, SendService, validate_send
from telegram_user_mcp.infrastructure.errors import UserError


def _args(**kw):
    base = dict(target="@user", file=[], url=None, thumb=None, text=None)
    base.update(kw)
    return SimpleNamespace(**base)


class OutboxTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.box = self.tmp / "outbox"
        self.box.mkdir()
        (self.box / "a.mp4").write_bytes(b"video")
        (self.box / "thumb.jpg").write_bytes(b"jpg")
        (self.tmp / "account.session").write_bytes(b"secret")

    # ported from client/tests/test_send.py::Outbox.test_files_resolve_inside_outbox
    def test_files_resolve_inside_outbox(self) -> None:
        files, thumb = validate_send(_args(file=["a.mp4"], thumb="thumb.jpg"), self.box)
        self.assertEqual(files, [(self.box / "a.mp4").resolve()])
        self.assertEqual(thumb, (self.box / "thumb.jpg").resolve())
        self.assertEqual(validate_send(_args(file=[str(self.box / "a.mp4")]), self.box)[0], files)

    # ported from client/tests/test_send.py::Outbox.test_private_files_cannot_be_attached
    def test_private_files_cannot_be_attached(self) -> None:
        os.symlink(self.tmp / "account.session", self.box / "link.session")
        for bad in (
            "../account.session",
            str(self.tmp / "account.session"),
            "link.session",
            ".",
            "missing.mp4",
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(UserError):
                    validate_send(_args(file=[bad]), self.box)

    # ported from client/tests/test_send.py::Outbox.test_limits
    def test_limits(self) -> None:
        (self.box / "empty.txt").write_bytes(b"")
        cases = [
            _args(file=["empty.txt"]),
            _args(),
            _args(text="  "),
            _args(file=["a.mp4"] * 11),
            _args(file=["a.mp4", "a.mp4"], thumb="thumb.jpg"),
            _args(url="file:///etc/passwd"),
            _args(target="https://t.me/x/5", text="hi"),
            _args(file=["a.mp4", "a.mp4"], voice=True),
            _args(file=["a.mp4"], video_note=True, voice=True),
            _args(file=["a.mp4"], video_note=True, as_document=True),
            _args(text="hi", video_note=True),
            _args(file=["a.mp4", "a.mp4"], video_note=True),
            _args(text="hi", reply_to=0),
            _args(text="hi", reply_to=-5),
            _args(text="hi", reply_to=True),
            _args(text="hi", reply_to="12"),
        ]
        for a in cases:
            with self.subTest(a=a):
                with self.assertRaises(UserError):
                    validate_send(a, self.box)

    # ported from client/tests/test_send.py::Outbox.test_text_only_and_url_are_valid
    def test_text_only_and_url_are_valid(self) -> None:
        self.assertEqual(validate_send(_args(text="hi"), self.box), ([], None))
        self.assertEqual(
            validate_send(_args(url="https://example.com/a.mp4"), self.box),
            ([], None),
        )

    def test_video_note_and_reply_to_valid_with_debug_log(self) -> None:
        with self.assertLogs("telegram_user_mcp.files.services", level="DEBUG") as cm:
            files, thumb = validate_send(
                _args(file=["a.mp4"], video_note=True, reply_to=123), self.box
            )
        self.assertEqual(files, [(self.box / "a.mp4").resolve()])
        self.assertIsNone(thumb)
        self.assertTrue(
            any("send validated files=1 video_note=True reply_to=123" in m for m in cm.output)
        )


class RepeatRulesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.box = self.tmp / "outbox"
        self.box.mkdir()
        (self.box / "a.txt").write_bytes(b"hi")

    # ported from client/tests/test_schedule.py::RepeatRules.test_repeat_needs_time_and_single_message
    def test_repeat_requires_at_and_single_message(self) -> None:
        for bad in (
            _args(text="hi", repeat="daily"),
            _args(text="hi", at=messaging.WHEN_ONLINE, repeat="daily"),
            _args(file=["a.txt", "a.txt"], at=datetime(2030, 1, 1, tzinfo=timezone.utc), repeat="daily"),
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(UserError):
                    validate_send(bad, self.box)


class SendStatusTests(unittest.IsolatedAsyncioTestCase):
    async def test_failed_or_unknown_writes_receipt_and_reraises(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            private = tmp / "private"
            private.mkdir()
            outbox = tmp / "outbox"
            outbox.mkdir()
            gw = SimpleNamespace(
                resolve=AsyncMock(return_value=("peer", None, None)),
                get_entity=AsyncMock(
                    return_value=SimpleNamespace(
                        id=1, username="u", bot=False, first_name="A", last_name=None
                    )
                ),
                is_user=lambda _e: True,
                send_overrides=lambda _o: contextlib.nullcontext(),
                send_message=AsyncMock(side_effect=RuntimeError("boom")),
            )
            svc = SendService(gw, private=private, outbox=outbox)
            args = SimpleNamespace(
                target="@u",
                text="hi",
                url=None,
                execute=True,
                at=None,
                repeat=None,
                protect=False,
                silent=False,
                as_document=False,
                voice=False,
                delete_after=False,
            )
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                with self.assertRaises(RuntimeError):
                    await svc.send(args, [], None)
            payload = json.loads(buf.getvalue().strip())
            self.assertEqual(payload["status"], "failed_or_unknown")
            receipt = Path(payload["receipt"])
            self.assertTrue(receipt.exists())
            self.assertEqual(json.loads(receipt.read_text())["error"], "RuntimeError")

    async def _send_with_schedule(self, sent_ids: list[int], requested_protect: bool | None) -> dict:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            private = tmp / "private"
            private.mkdir()
            outbox = tmp / "outbox"
            outbox.mkdir()
            sent = [SimpleNamespace(id=i) for i in sent_ids]
            gw = SimpleNamespace(
                resolve=AsyncMock(return_value=("peer", None, None)),
                get_entity=AsyncMock(
                    return_value=SimpleNamespace(
                        id=1, username="u", bot=False, first_name="A", last_name=None
                    )
                ),
                is_user=lambda _e: True,
                send_overrides=lambda _o: contextlib.nullcontext(),
                send_message=AsyncMock(
                    return_value=SimpleNamespace(
                        id=sent_ids[0] if sent_ids else None,
                        noforwards=requested_protect,
                    )
                ),
                scheduled=AsyncMock(return_value=[SimpleNamespace(id=i) for i in sent_ids]),
                schedule_arg=lambda v: 0x7FFFFFFE if v == "online" else v,
                schedule_label=lambda v: "when online" if v == 0x7FFFFFFE else str(v),
            )
            svc = SendService(gw, private=private, outbox=outbox)
            args = SimpleNamespace(
                target="@u",
                text="hi",
                url=None,
                execute=True,
                at="online",
                repeat=None,
                protect=True,
                silent=False,
                as_document=False,
                voice=False,
                delete_after=False,
            )
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                await svc.send(args, [], None)
            return json.loads(buf.getvalue().strip())

    # ported from client/tests/test_qa_fixes.py::SendStatus.test_online_delivered_at_once_is_reported
    async def test_online_delivered_at_once_is_reported(self) -> None:
        self.assertEqual((await self._send_with_schedule([], True))["status"], "sent_now")
        self.assertEqual((await self._send_with_schedule([77], True))["status"], "scheduled")

    # ported from client/tests/test_qa_fixes.py::SendStatus.test_dropped_protection_is_reported
    async def test_dropped_protection_is_reported(self) -> None:
        res_dropped = await self._send_with_schedule([77], None)
        self.assertIn("forwarding protection", res_dropped["warning"])
        res_kept = await self._send_with_schedule([77], True)
        self.assertNotIn("warning", res_kept)

    def _make_gateway(self, send_message_ret=None, send_file_ret=None) -> SimpleNamespace:
        return SimpleNamespace(
            resolve=AsyncMock(return_value=("peer", None, None)),
            get_entity=AsyncMock(
                return_value=SimpleNamespace(
                    id=1, username="u", bot=False, first_name="A", last_name=None
                )
            ),
            is_user=lambda _e: True,
            send_overrides=lambda _o: contextlib.nullcontext(),
            send_message=AsyncMock(return_value=send_message_ret),
            send_file=AsyncMock(return_value=send_file_ret),
        )

    async def test_dry_run_includes_video_note_and_reply_to(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            private = tmp / "private"
            private.mkdir()
            outbox = tmp / "outbox"
            outbox.mkdir()
            video = outbox / "circle.mp4"
            video.write_bytes(b"mp4")
            gw = self._make_gateway()
            svc = SendService(gw, private=private, outbox=outbox)
            args = SimpleNamespace(
                target="@u",
                text=None,
                url=None,
                execute=False,
                at=None,
                repeat=None,
                protect=False,
                silent=False,
                as_document=False,
                voice=False,
                video_note=True,
                reply_to=42,
                delete_after=False,
            )
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                await svc.send(args, [video], None)
            payload = json.loads(buf.getvalue().strip())
            self.assertTrue(payload["dry_run"])
            self.assertTrue(payload["video_note"])
            self.assertEqual(payload["reply_to"], 42)
            gw.send_file.assert_not_called()

    async def test_video_note_send_passes_flags_reports_kind_and_logs(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            private = tmp / "private"
            private.mkdir()
            outbox = tmp / "outbox"
            outbox.mkdir()
            video = outbox / "circle.mp4"
            video.write_bytes(b"mp4")
            sent_msg = SimpleNamespace(
                id=101,
                chat_id=1,
                date=None,
                voice=None,
                video_note=True,
                video=True,
                gif=None,
                photo=None,
                document=True,
                file=SimpleNamespace(
                    name="circle.mp4", size=3, mime_type="video/mp4", duration=5
                ),
            )
            gw = self._make_gateway(send_file_ret=sent_msg)
            svc = SendService(gw, private=private, outbox=outbox)
            secret_caption = "TOP_SECRET_CAPTION_TEXT"
            args = SimpleNamespace(
                target="@u",
                text=secret_caption,
                url=None,
                execute=True,
                at=None,
                repeat=None,
                protect=False,
                silent=False,
                as_document=False,
                voice=False,
                video_note=True,
                reply_to=55,
                delete_after=False,
            )
            buf = io.StringIO()
            with self.assertLogs("telegram_user_mcp.files.services", level="INFO") as cm:
                with contextlib.redirect_stdout(buf):
                    await svc.send(args, [video], None)
            payload = json.loads(buf.getvalue().strip())
            self.assertEqual(payload["status"], "verified")
            self.assertTrue(payload["video_note"])
            self.assertEqual(payload["reply_to"], 55)
            self.assertEqual(payload["messages"][0]["kind"], "video_note")
            receipt_data = json.loads(Path(payload["receipt"]).read_text())
            self.assertTrue(receipt_data["video_note"])
            self.assertEqual(receipt_data["reply_to"], 55)
            gw.send_file.assert_awaited_once_with(
                "peer",
                str(video),
                caption=secret_caption,
                force_document=False,
                supports_streaming=True,
                thumb=None,
                voice_note=False,
                video_note=True,
                reply_to=55,
                silent=None,
                schedule=None,
                attributes=None,
            )
            self.assertTrue(
                any(
                    "send executed status=verified messages=1 files=1 video_note=True" in m
                    for m in cm.output
                )
            )
            self.assertFalse(any(secret_caption in m for m in cm.output))

    async def test_reply_to_passed_for_text_and_album_sends(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            private = tmp / "private"
            private.mkdir()
            outbox = tmp / "outbox"
            outbox.mkdir()
            f1 = outbox / "a.jpg"
            f2 = outbox / "b.jpg"
            f1.write_bytes(b"1")
            f2.write_bytes(b"2")

            gw_text = self._make_gateway(send_message_ret=SimpleNamespace(id=201, file=None))
            svc_text = SendService(gw_text, private=private, outbox=outbox)
            args_text = SimpleNamespace(
                target="@u",
                text="hello",
                url=None,
                execute=True,
                at=None,
                repeat=None,
                protect=False,
                silent=False,
                as_document=False,
                voice=False,
                video_note=False,
                reply_to=77,
                delete_after=False,
            )
            with contextlib.redirect_stdout(io.StringIO()):
                await svc_text.send(args_text, [], None)
            gw_text.send_message.assert_awaited_once_with(
                "peer", "hello", reply_to=77, silent=None, schedule=None
            )

            gw_album = self._make_gateway(
                send_file_ret=[
                    SimpleNamespace(id=301, file=None, photo=True),
                    SimpleNamespace(id=302, file=None, photo=True),
                ]
            )
            svc_album = SendService(gw_album, private=private, outbox=outbox)
            args_album = SimpleNamespace(
                target="@u",
                text="cap",
                url=None,
                execute=True,
                at=None,
                repeat=None,
                protect=False,
                silent=False,
                as_document=False,
                voice=False,
                video_note=False,
                reply_to=88,
                delete_after=False,
            )
            with contextlib.redirect_stdout(io.StringIO()):
                await svc_album.send(args_album, [f1, f2], None)
            gw_album.send_file.assert_awaited_once_with(
                "peer",
                [str(f1), str(f2)],
                caption=["cap", ""],
                force_document=False,
                supports_streaming=True,
                reply_to=88,
                silent=None,
                schedule=None,
            )

    async def test_send_allows_group_or_channel_with_title(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            private = tmp / "private"
            private.mkdir()
            outbox = tmp / "outbox"
            outbox.mkdir()
            group = SimpleNamespace(id=-1002772055472, title="Management", username=None)
            gw = SimpleNamespace(
                resolve=AsyncMock(return_value=("group_peer", None, None)),
                get_entity=AsyncMock(return_value=group),
                send_overrides=lambda _o: contextlib.nullcontext(),
                send_message=AsyncMock(return_value=SimpleNamespace(id=501, file=None)),
            )
            svc = SendService(gw, private=private, outbox=outbox)
            args = SimpleNamespace(
                target="-1002772055472",
                text="Report ready",
                url=None,
                execute=False,
                at=None,
                repeat=None,
                protect=False,
                silent=False,
                as_document=False,
                voice=False,
                video_note=False,
                reply_to=None,
                delete_after=False,
            )
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                await svc.send(args, [], None)
            preview = json.loads(buf.getvalue().strip())
            self.assertTrue(preview["dry_run"])
            self.assertEqual(preview["recipient"]["id"], -1002772055472)
            self.assertEqual(preview["recipient"]["name"], "Management")
            self.assertFalse(preview["recipient"]["bot"])
            gw.send_message.assert_not_called()

            args.execute = True
            buf2 = io.StringIO()
            with contextlib.redirect_stdout(buf2):
                await svc.send(args, [], None)
            sent = json.loads(buf2.getvalue().strip())
            self.assertEqual(sent["status"], "verified")
            self.assertEqual(sent["recipient"]["name"], "Management")
            gw.send_message.assert_awaited_once_with(
                "group_peer", "Report ready", reply_to=None, silent=None, schedule=None
            )


class DownloadServiceTests(unittest.IsolatedAsyncioTestCase):
    # ported from client/tests/test_tg.py::Selection.test_download_never_trusts_filename_or_overwrites
    async def test_download_record_unique_dirs_and_size_check(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            out = Path(d)
            m = SimpleNamespace(
                id=42,
                chat_id=-100123,
                date=datetime(2026, 9, 1, tzinfo=timezone.utc),
                sender_id=1,
                sender=None,
                raw_text="test",
                text="test",
                file=SimpleNamespace(ext=".pdf", size=4, name="../../outside.pdf", mime_type="application/pdf"),
                photo=None,
                video=None,
                voice=None,
                audio=None,
                document=True,
                gif=None,
                sticker=None,
                media=None,
                reply_to_msg_id=None,
                grouped_id=None,
                fwd_from=None,
                edit_date=None,
                views=None,
                forwards=None,
                rich_message=None,
            )

            async def fake_download(_target, file):
                p = Path(file)
                p.write_bytes(b"test")
                return str(p)

            svc = DownloadService(
                SimpleNamespace(download_media=fake_download),
                SimpleNamespace(),
                SimpleNamespace(),
            )
            first = await svc.download_record(m, out)
            second = await svc.download_record(m, out)
            a, b = Path(first["downloaded_to"]), Path(second["downloaded_to"])
            self.assertNotEqual(a, b)
            self.assertEqual(a.read_bytes(), b"test")
            self.assertTrue(a.is_relative_to(out))
            self.assertEqual(a.name, "media.pdf")
            self.assertTrue((a.parent / "message.json").exists())

            m.file.size = 10
            with self.assertRaises(UserError):
                await svc.download_record(m, out)
            self.assertEqual(len(list(out.glob("*/media.pdf"))), 2)
            self.assertEqual(len(list(out.glob("*/*.partial"))), 1)


if __name__ == "__main__":
    unittest.main()
