"""Unit tests for messaging services."""
from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from telegram_user_mcp.infrastructure.errors import UserError
from telegram_user_mcp.messaging.services import (
    ButtonService,
    EditService,
    ReadService,
    RichService,
    ScheduleService,
    SearchService,
    TranscribeService,
)


def _utc_date(s: str) -> datetime:
    return datetime.fromisoformat(s).replace(tzinfo=timezone.utc)


class _TextPlain:
    def __init__(self, text: str) -> None:
        self.text = text

    def to_dict(self) -> dict:
        return {"_": "TextPlain", "text": self.text}


class _PageBlock:
    def __init__(self, text: str) -> None:
        self._text = _TextPlain(text)

    def to_dict(self) -> dict:
        return {"_": "PageBlockParagraph", "text": self._text.to_dict()}


class _RichMessage:
    def __init__(self, blocks: list, part: bool = False) -> None:
        self.blocks = blocks
        self.photos = []
        self.documents = []
        self.part = part
        self.rtl = False


class NoTelethonImportTest(unittest.TestCase):
    def test_services_do_not_import_telethon(self):
        import subprocess
        from pathlib import Path

        root = Path(__file__).resolve().parents[2]
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys; sys.path.insert(0, 'src'); import telegram_user_mcp.messaging.services; assert 'telethon' not in sys.modules",
            ],
            cwd=root,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)


class CaptionEditsTest(unittest.IsolatedAsyncioTestCase):
    def _photo_message(self, **kw):
        base = dict(
            id=5,
            chat_id=-100,
            out=True,
            raw_text="old caption",
            rich_message=None,
            media=object(),
            gif=None,
            video_note=None,
            voice=None,
            sticker=None,
            video=None,
            audio=None,
            photo=True,
            document=None,
        )
        base.update(kw)
        return SimpleNamespace(**base)

    # ported from client/tests/test_qa_fixes.py::CaptionEdits.test_rich_edit_refuses_a_message_with_a_picture
    async def test_rich_edit_refuses_a_message_with_a_picture(self):
        gateway = SimpleNamespace(
            resolve=AsyncMock(return_value=("peer", None, None)),
            get_messages=AsyncMock(return_value=self._photo_message()),
            edit_rich=AsyncMock(),
            has_attachment=lambda m: getattr(m, "media", None) is not None,
        )
        args = SimpleNamespace(command="rich-edit", target="@chat", message_id=5)
        with tempfile.TemporaryDirectory() as d:
            service = RichService(gateway, Path(d))
            with self.assertRaises(UserError) as e:
                await service.write(args, object())
        self.assertIn("caption", str(e.exception))
        gateway.edit_rich.assert_not_called()

    # ported from client/tests/test_qa_fixes.py::CaptionEdits.test_edit_caption_keeps_the_picture
    async def test_edit_caption_keeps_the_picture(self):
        gateway = SimpleNamespace(
            resolve=AsyncMock(return_value=("peer", None, None)),
            get_messages=AsyncMock(
                side_effect=[self._photo_message(), self._photo_message(raw_text="new caption")]
            ),
            edit_message=AsyncMock(),
            has_attachment=lambda m: getattr(m, "media", None) is not None,
            media_kind=lambda _m: "photo",
            buttons_of=lambda _m: None,
        )
        args = SimpleNamespace(target="@chat", message_id=5, text="**new** caption", execute=True)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            await EditService(gateway).edit(args)
        result = json.loads(out.getvalue())
        self.assertEqual(
            (result["edits"], result["status"], result["attachment_kept"]),
            ("caption", "verified", True),
        )
        gateway.edit_message.assert_awaited_once_with("peer", 5, "**new** caption", link_preview=False)

    # ported from client/tests/test_qa_fixes.py::CaptionEdits.test_edit_refuses_foreign_and_rich_messages
    async def test_edit_refuses_foreign_and_rich_messages(self):
        for m in (
            self._photo_message(out=False),
            self._photo_message(media=None, photo=None, rich_message=object()),
        ):
            gateway = SimpleNamespace(
                resolve=AsyncMock(return_value=("peer", None, None)),
                get_messages=AsyncMock(return_value=m),
                edit_message=AsyncMock(),
            )
            with self.assertRaises(UserError):
                await EditService(gateway).edit(
                    SimpleNamespace(target="@c", message_id=5, text="x", execute=True)
                )
            gateway.edit_message.assert_not_called()


class RichReceiptsTest(unittest.IsolatedAsyncioTestCase):
    def _args(self, **kw):
        base = dict(
            command="rich-send",
            target="me",
            format="markdown",
            silent=False,
            reply_to=None,
            random_id=123456,
            message_id=None,
        )
        base.update(kw)
        return SimpleNamespace(**base)

    def test_prepare_dry_run_offline(self):
        result = RichService.prepare(self._args(markdown_stdin=True, stdin_text="# Hello"))
        self.assertTrue(result["dry_run"])
        self.assertEqual(result["input_type"], "InputRichMessageMarkdown")

    # ported from client/tests/test_rich.py::Rich.test_stdin_source
    def test_stdin_source(self):
        with patch("sys.stdin", io.StringIO("# From stdin")):
            md = RichService.prepare(self._args(markdown_stdin=True))
        self.assertEqual(md["input_type"], "InputRichMessageMarkdown")
        with patch("sys.stdin", io.StringIO("<b>x</b>")):
            html = RichService.prepare(self._args(html_stdin=True))
        self.assertEqual(html["input_type"], "InputRichMessageHTML")
        with patch("sys.stdin", io.StringIO("   ")), self.assertRaises(UserError):
            RichService.prepare(self._args(markdown_stdin=True))

    # ported from client/tests/test_rich.py::Rich.test_html_and_wrong_target
    def test_html_and_wrong_target(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "post.html"
            p.write_text("<h1>Test</h1>", encoding="utf-8")
            result = RichService.prepare(self._args(html_file=str(p)))
            self.assertEqual(result["input_type"], "InputRichMessageHTML")
        for target in ("https://t.me/example/42", "https://t.me/+invite"):
            with self.assertRaises(UserError):
                RichService.prepare(self._args(target=target, markdown_stdin=True, stdin_text="# ok"))

    # ported from client/tests/test_rich.py::Rich.test_long_message_is_read_in_full
    async def test_long_message_is_read_in_full(self):
        heading = _PageBlock("Title")
        body = _PageBlock("word " * 2000)
        full_rich = _RichMessage(blocks=[heading, body], part=False)
        part_rich = _RichMessage(blocks=[heading], part=True)

        async def complete_rich(_peer, msg):
            msg.rich_message = full_rich

        gateway = SimpleNamespace(
            resolve=AsyncMock(return_value=("me", None, None)),
            send_rich=AsyncMock(return_value=object()),
            sent_ids=lambda _res: [42],
            get_messages=AsyncMock(
                return_value=SimpleNamespace(
                    id=42, chat_id=1, sender_id=1, via_bot_id=None, rich_message=part_rich
                )
            ),
            complete_rich=complete_rich,
        )
        with tempfile.TemporaryDirectory() as d:
            with contextlib.redirect_stdout(io.StringIO()) as out:
                await RichService(gateway, Path(d)).write(self._args(), object())
            result = json.loads(out.getvalue())
            self.assertEqual(result["status"], "verified")
            self.assertTrue(result["messages"][0]["collapsed"])
            self.assertEqual(result["messages"][0]["text_chars"], len("Title\n" + "word " * 2000))
            self.assertIn("Show more", result["note"])

    # ported from client/tests/test_rich.py::Rich.test_native_send_and_edit_readback
    async def test_native_send_and_edit_readback(self):
        for command in ("rich-send", "rich-edit"):
            with tempfile.TemporaryDirectory() as d:
                args = self._args(command=command, message_id=42)
                rich = _RichMessage(blocks=[_PageBlock("Test")])
                gateway = SimpleNamespace(
                    resolve=AsyncMock(return_value=("me", None, None)),
                    send_rich=AsyncMock(return_value=object()),
                    edit_rich=AsyncMock(return_value=object()),
                    sent_ids=lambda _res: [42],
                    get_messages=AsyncMock(
                        return_value=SimpleNamespace(
                            id=42, chat_id=123, sender_id=123, via_bot_id=None, rich_message=rich
                        )
                    ),
                    complete_rich=AsyncMock(),
                    has_attachment=lambda m: getattr(m, "media", None) is not None,
                    message_record=lambda m: dict(id=m.id, chat_id=m.chat_id),
                )
                content = object()
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    await RichService(gateway, Path(d)).write(args, content)
                if command == "rich-send":
                    gateway.send_rich.assert_awaited_once()
                else:
                    gateway.edit_rich.assert_awaited_once()
                result = json.loads(out.getvalue())
                self.assertEqual(result["status"], "verified")
                self.assertEqual(result["message_ids"], [42])
                receipt = Path(result["receipt"]).read_text()
                self.assertNotIn("# Test", receipt)
                if command == "rich-send":
                    self.assertEqual(json.loads(receipt)["random_id"], 123456)

    # ported from client/tests/test_rich.py::Rich.test_accepted_but_readback_failed_is_not_a_send_failure
    async def test_accepted_but_readback_failed_is_not_a_send_failure(self):
        with tempfile.TemporaryDirectory() as d:
            gateway = SimpleNamespace(
                resolve=AsyncMock(return_value=("me", None, None)),
                send_rich=AsyncMock(return_value=object()),
                sent_ids=lambda _res: [42],
                get_messages=AsyncMock(side_effect=OSError("synthetic disconnect")),
            )
            with contextlib.redirect_stdout(io.StringIO()) as out:
                await RichService(gateway, Path(d)).write(self._args(), object())
            self.assertEqual(json.loads(out.getvalue())["status"], "accepted_unverified")
            gateway.send_rich.assert_awaited_once()


class SelectionTest(unittest.IsolatedAsyncioTestCase):
    # ported from client/tests/test_tg.py::Selection.test_post_does_not_export_channel
    async def test_post_does_not_export_channel(self):
        gateway = SimpleNamespace(resolve=AsyncMock(return_value=("peer", 42, None)))
        args = SimpleNamespace(command="history", target="https://t.me/example/42")
        with self.assertRaises(UserError):
            _ = [m async for m in ReadService(gateway).select(args)]

    # ported from client/tests/test_tg.py::Selection.test_album_excludes_other_messages
    async def test_album_excludes_other_messages(self):
        chosen = SimpleNamespace(id=42, grouped_id=7)
        sibling = SimpleNamespace(id=41, grouped_id=7)
        unrelated = SimpleNamespace(id=43, grouped_id=8)
        gateway = SimpleNamespace(
            resolve=AsyncMock(return_value=("peer", 42, None)),
            get_messages=AsyncMock(side_effect=[chosen, [None, unrelated, chosen, sibling]]),
        )
        args = SimpleNamespace(command="post", target="https://t.me/example/42", album=True)
        result = [m.id async for m in ReadService(gateway).select(args)]
        self.assertEqual(result, [41, 42])

    # ported from client/tests/test_tg.py::Selection.test_period_boundaries
    async def test_period_boundaries(self):
        async def messages(peer, **kwargs):
            self.assertEqual(kwargs["offset_date"], _utc_date("2026-09-01"))
            for day in ("2026-08-20", "2026-08-01", "2026-07-31"):
                yield SimpleNamespace(date=_utc_date(day))

        gateway = SimpleNamespace(
            resolve=AsyncMock(return_value=("peer", None, None)),
            iter_messages=messages,
        )
        args = SimpleNamespace(
            command="history",
            target="@example",
            limit=100,
            search=None,
            after=_utc_date("2026-08-01"),
            before=_utc_date("2026-09-01"),
        )
        self.assertEqual(len([m async for m in ReadService(gateway).select(args)]), 2)


class ScheduleAndButtonSafetyTest(unittest.IsolatedAsyncioTestCase):
    async def test_schedule_change_dry_run_and_private_only(self):
        msg = SimpleNamespace(
            id=10,
            chat_id=1,
            date=_utc_date("2026-12-01T10:00:00"),
            sender_id=1,
            raw_text="hi",
            grouped_id=None,
            reply_to_msg_id=None,
            file=None,
            views=None,
            forwards=None,
        )
        gateway = SimpleNamespace(
            resolve=AsyncMock(return_value=("peer", None, None)),
            get_entity=AsyncMock(return_value=object()),
            is_user=lambda _e: False,
            scheduled=AsyncMock(return_value=[msg]),
            send_scheduled_now=AsyncMock(),
            delete_scheduled=AsyncMock(),
            scheduled_record=lambda m: dict(id=m.id, chat_id=m.chat_id),
        )
        args = SimpleNamespace(target="@chan", id=[10], send_now=False, execute=False)
        with self.assertRaises(UserError):
            await ScheduleService(gateway).change(args)

        gateway.is_user = lambda _e: True
        with contextlib.redirect_stdout(io.StringIO()) as out:
            await ScheduleService(gateway).change(args)
        result = json.loads(out.getvalue())
        self.assertTrue(result["dry_run"])
        self.assertEqual(result["operation"], "cancel")
        gateway.delete_scheduled.assert_not_called()
        gateway.send_scheduled_now.assert_not_called()

    async def test_button_click_dry_run(self):
        btn = SimpleNamespace(text="Confirm", type=SimpleNamespace())
        msg = SimpleNamespace(
            id=7,
            chat_id=1,
            reply_markup=SimpleNamespace(rows=[SimpleNamespace(buttons=[btn])]),
        )
        gateway = SimpleNamespace(
            resolve=AsyncMock(return_value=("peer", None, None)),
            get_messages=AsyncMock(return_value=msg),
            bot_callback=AsyncMock(),
            send_message=AsyncMock(),
            send_requested_peer=AsyncMock(),
            button_record=lambda b: dict(text=b.text, kind="callback"),
            buttons_of=lambda _m: None,
        )
        args = SimpleNamespace(
            target="@bot", message_id=7, text="Confirm", position=None, execute=False
        )
        with contextlib.redirect_stdout(io.StringIO()) as out:
            await ButtonService(gateway).click(args)
        result = json.loads(out.getvalue())
        self.assertTrue(result["dry_run"])
        self.assertEqual(result["button"]["text"], "Confirm")
        gateway.bot_callback.assert_not_called()
        gateway.send_message.assert_not_called()
        gateway.send_requested_peer.assert_not_called()


if __name__ == "__main__":
    unittest.main()
