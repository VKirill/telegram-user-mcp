"""Unit tests for messaging.gateway (MessagesGateway and Telethon mappers)."""

import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from telethon import errors, functions, types

from telegram_user_mcp.infrastructure.errors import UserError
from telegram_user_mcp.messaging.gateway import (
    MessagesGateway,
    has_attachment,
    media_kind,
)


class FakeTranscriber:
    def __init__(self, first, final=None, error=None):
        self.first, self.final, self.error, self.handlers = first, final, error, []

    def add_event_handler(self, handler, event):
        self.handlers.append(handler)

    def remove_event_handler(self, handler):
        self.handlers.remove(handler)

    async def __call__(self, request):
        if self.error:
            raise self.error
        if self.final:
            async def push():
                await asyncio.sleep(0.01)
                for h in list(self.handlers):
                    # an unrelated transcription first: it must be ignored
                    await h(
                        types.UpdateTranscribedAudio(
                            peer=types.PeerUser(1),
                            msg_id=request.msg_id,
                            transcription_id=99,
                            text='other',
                            pending=False,
                        )
                    )
                    await h(
                        types.UpdateTranscribedAudio(
                            peer=types.PeerUser(1),
                            msg_id=request.msg_id,
                            transcription_id=5,
                            text=self.final,
                            pending=False,
                        )
                    )

            asyncio.get_running_loop().create_task(push())
        return self.first


class RichGatewayTest(unittest.IsolatedAsyncioTestCase):
    async def test_send_and_edit_rich_requests(self):
        response = types.Updates(
            updates=[types.UpdateMessageID(id=42, random_id=123456)],
            users=[],
            chats=[],
            date=None,
            seq=1,
        )
        client = AsyncMock(return_value=response)
        gw = MessagesGateway(client)
        peer = types.InputPeerSelf()
        content = types.InputRichMessageMarkdown('# Test')

        res_send = await gw.send_rich(peer, content, silent=False, reply_to=None, random_id=123456)
        req_send = client.call_args.args[0]
        self.assertIsInstance(req_send, functions.messages.SendMessageRequest)
        self.assertIs(req_send.rich_message, content)
        self.assertEqual(req_send.random_id, 123456)
        self.assertEqual(gw.sent_ids(res_send), [42])

        res_edit = await gw.edit_rich(peer, 42, content)
        req_edit = client.call_args.args[0]
        self.assertIsInstance(req_edit, functions.messages.EditMessageRequest)
        self.assertIs(req_edit.rich_message, content)
        self.assertEqual(req_edit.id, 42)
        self.assertEqual(gw.sent_ids(res_edit), [42])

    async def test_complete_rich_expands_partial_message(self):
        heading = types.PageBlockHeading1(text=types.TextPlain('Title'))
        body = types.PageBlockParagraph(text=types.TextPlain('word ' * 2000))
        full = SimpleNamespace(
            id=42,
            rich_message=types.RichMessage(blocks=[heading, body], photos=[], documents=[]),
        )

        async def call(request):
            self.assertIsInstance(request, functions.messages.GetRichMessageRequest)
            self.assertEqual(request.id, 42)
            return SimpleNamespace(messages=[full])

        gw = MessagesGateway(AsyncMock(side_effect=call))
        msg = SimpleNamespace(
            id=42,
            rich_message=types.RichMessage(blocks=[heading], photos=[], documents=[], part=True),
        )
        completed = await gw.complete_rich(types.InputPeerSelf(), msg)
        self.assertFalse(completed.rich_message.part)
        self.assertEqual(len(completed.rich_message.blocks), 2)


class TranscribeGatewayTest(unittest.TestCase):
    def run_t(self, client, wait=2):
        return asyncio.run(MessagesGateway(client).transcribe('peer', 7, wait=wait))

    # ported from client/tests/test_schedule.py::Transcribe.test_immediate
    def test_immediate(self):
        r = self.run_t(
            FakeTranscriber(
                types.messages.TranscribedAudio(
                    transcription_id=5,
                    text='готово',
                    trial_remains_num=2,
                    trial_remains_until_date=1800000000,
                )
            )
        )
        self.assertEqual((r['text'], r['pending'], r['trial_remains']), ('готово', False, 2))
        self.assertEqual(r['trial_resets_at'].year, 2027)

    # ported from client/tests/test_schedule.py::Transcribe.test_pending_then_update
    def test_pending_then_update(self):
        client = FakeTranscriber(
            types.messages.TranscribedAudio(transcription_id=5, text='гот', pending=True),
            final='готово целиком',
        )
        r = self.run_t(client)
        self.assertEqual((r['text'], r['pending']), ('готово целиком', False))
        self.assertEqual(client.handlers, [])

    # ported from client/tests/test_schedule.py::Transcribe.test_pending_timeout
    def test_pending_timeout(self):
        client = FakeTranscriber(
            types.messages.TranscribedAudio(transcription_id=5, text='гот', pending=True)
        )
        r = self.run_t(client, wait=1)
        self.assertEqual((r['text'], r['pending']), ('гот', True))
        self.assertEqual(client.handlers, [])

    # ported from client/tests/test_schedule.py::Transcribe.test_premium_error_is_explained
    def test_premium_error_is_explained(self):
        client = FakeTranscriber(None, error=errors.PremiumAccountRequiredError(request=None))
        with self.assertRaises(UserError) as ctx:
            self.run_t(client)
        self.assertTrue(str(ctx.exception).startswith('PREMIUM_ACCOUNT_REQUIRED'))


class MediaMappersTest(unittest.TestCase):
    def test_webpage_is_not_attachment_and_kind_is_webpage(self):
        webpage = types.MessageMediaWebPage(webpage=types.WebPageEmpty(id=1))
        msg = SimpleNamespace(media=webpage, document=None)
        self.assertFalse(has_attachment(msg))
        self.assertEqual(media_kind(msg), 'webpage')

    def test_photo_is_attachment_and_kind_is_photo(self):
        photo = types.MessageMediaPhoto(photo=types.PhotoEmpty(id=1))
        msg = SimpleNamespace(
            media=photo,
            gif=None,
            video_note=None,
            voice=None,
            sticker=None,
            video=None,
            audio=None,
            photo=True,
            document=None,
        )
        self.assertTrue(has_attachment(msg))
        self.assertEqual(media_kind(msg), 'photo')

    def test_rich_input_returns_telethon_types(self):
        gateway = MessagesGateway(SimpleNamespace())
        md = gateway.rich_input(True, '**hi**')
        html = gateway.rich_input(False, '<b>hi</b>')
        self.assertIsInstance(md, types.InputRichMessageMarkdown)
        self.assertIsInstance(html, types.InputRichMessageHTML)


if __name__ == '__main__':
    unittest.main()
