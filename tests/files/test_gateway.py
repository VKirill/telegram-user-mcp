"""Tests for files.gateway."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from telethon import types

from telegram_user_mcp.files.gateway import (
    FilesGateway,
    media_ext,
    ogg_opus_duration,
    rich_media,
    voice_attributes,
)


def _fake_ogg_opus(seconds: float) -> bytes:
    pre_skip = 312
    granule = pre_skip + round(seconds * 48000)
    head = b"OggS" + b"\x00" * 22 + b"OpusHead" + b"\x01\x01" + pre_skip.to_bytes(2, "little")
    tail = b"OggS" + b"\x00\x04" + granule.to_bytes(8, "little", signed=True)
    return head + b"\x00" * 64 + tail


class FilesGatewayTests(unittest.IsolatedAsyncioTestCase):
    # ported from client/tests/test_qa_fixes.py::Voice.test_ogg_opus_duration
    def test_ogg_opus_duration_and_voice_attributes(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "voice.ogg"
            p.write_bytes(_fake_ogg_opus(12.5))
            self.assertAlmostEqual(ogg_opus_duration(p), 12.5, places=3)
            attrs = voice_attributes(p)
            self.assertIsNotNone(attrs)
            self.assertEqual(attrs[0].duration, 12)
            self.assertTrue(attrs[0].voice)

            other = Path(d) / "not_opus.bin"
            other.write_bytes(b"RIFF....WAVE")
            self.assertIsNone(ogg_opus_duration(other))
            self.assertIsNone(voice_attributes(other))

    def test_rich_media_and_media_ext(self) -> None:
        photo = types.Photo(
            id=1,
            access_hash=2,
            file_reference=b"",
            date=0,
            sizes=[],
            dc_id=1,
        )
        doc_voice = types.Document(
            id=2,
            access_hash=3,
            file_reference=b"",
            date=0,
            mime_type="audio/ogg",
            size=100,
            dc_id=1,
            attributes=[types.DocumentAttributeAudio(duration=5, voice=True)],
        )
        doc_video = types.Document(
            id=3,
            access_hash=4,
            file_reference=b"",
            date=0,
            mime_type="video/mp4",
            size=200,
            dc_id=1,
            attributes=[types.DocumentAttributeVideo(duration=10, w=640, h=480)],
        )
        doc_video_note = types.Document(
            id=4,
            access_hash=5,
            file_reference=b"",
            date=0,
            mime_type="video/mp4",
            size=150,
            dc_id=1,
            attributes=[types.DocumentAttributeVideo(duration=5, w=384, h=384, round_message=True)],
        )
        msg = SimpleNamespace(
            rich_message=SimpleNamespace(
                photos=[photo], documents=[doc_voice, doc_video, doc_video_note]
            )
        )
        items = rich_media(msg)
        self.assertEqual([k for k, _ in items], ["photo", "voice", "video", "video_note"])
        self.assertEqual(media_ext("photo", photo), ".jpg")
        self.assertIn(media_ext("voice", doc_voice), {".oga", ".ogg"})
        self.assertEqual(media_ext("video", doc_video), ".mp4")
        self.assertEqual(media_ext("video_note", doc_video_note), ".mp4")
        self.assertEqual(rich_media(SimpleNamespace()), [])

    async def test_files_gateway_download_media(self) -> None:
        client = SimpleNamespace(download_media=AsyncMock(return_value="/tmp/out.bin"))
        gw = FilesGateway(client)
        res = await gw.download_media("msg", file="/tmp/out.bin.partial")
        self.assertEqual(res, "/tmp/out.bin")
        client.download_media.assert_awaited_once_with("msg", file="/tmp/out.bin.partial")


if __name__ == "__main__":
    unittest.main()
