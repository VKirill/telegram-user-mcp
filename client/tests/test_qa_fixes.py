"""Fixes found by live QA against a real account (v1.3.1)."""
import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

spec = importlib.util.spec_from_file_location('tg', Path(__file__).resolve().parents[1] / 'tg.py')
tg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tg)

P = lambda t: {'_': 'TextPlain', 'text': t}  # noqa: E731

# Shapes taken from a real rich message readback.
BLOCKS = [
    {'_': 'PageBlockHeading1', 'text': P('Report')},
    {'_': 'PageBlockParagraph', 'text': {'_': 'TextConcat', 'texts': [
        P('Total '), {'_': 'TextBold', 'text': P('42')}, P(', '), {'_': 'TextMath', 'source': 'a^2'}]}},
    {'_': 'PageBlockList', 'items': [
        {'_': 'PageListItemText', 'text': P('Done'), 'checkbox': True, 'checked': True},
        {'_': 'PageListItemText', 'text': P('Plain'), 'checkbox': False, 'checked': False}]},
    {'_': 'PageBlockTable', 'rows': [{'_': 'PageTableRow', 'cells': [
        {'_': 'PageTableCell', 'text': P('A')}, {'_': 'PageTableCell', 'text': P('B')}]}]},
    {'_': 'PageBlockMath', 'source': 'E = mc^2'},
    {'_': 'PageBlockDetails', 'title': P('More'), 'blocks': [{'_': 'PageBlockParagraph', 'text': P('Hidden')}]},
    {'_': 'PageBlockVideo', 'video_id': 1, 'caption': {'_': 'PageCaption', 'text': P('Clip'),
                                                       'credit': {'_': 'TextEmpty'}}},
    {'_': 'PageBlockDivider'},
]


def ogg(pre_skip, granule):
    head = b'OggS' + bytes(10) + b'....' + b'OpusHead' + bytes([1, 1]) + pre_skip.to_bytes(2, 'little') + bytes(30)
    last = b'OggS' + bytes([0, 4]) + granule.to_bytes(8, 'little') + bytes(20)
    return head + bytes(500) + last


class RichText(unittest.TestCase):
    def test_plain_text_of_blocks(self):
        self.assertEqual(tg.rich_plain(BLOCKS),
                         'Report\nTotal 42, a^2\n[x] Done\n- Plain\nA | B\nE = mc^2\nMore\nHidden\nClip')

    def test_message_text_prefers_raw_text(self):
        rich = SimpleNamespace(blocks=[SimpleNamespace(to_dict=lambda: BLOCKS[0])])
        self.assertEqual(tg.message_text(SimpleNamespace(raw_text='', rich_message=rich)), 'Report')
        self.assertEqual(tg.message_text(SimpleNamespace(raw_text='hi', rich_message=rich)), 'hi')
        self.assertEqual(tg.message_text(SimpleNamespace(raw_text='', rich_message=None)), '')

    def test_username_of_collectible_names(self):
        u = SimpleNamespace(username=None, usernames=[SimpleNamespace(username='old', active=False),
                                                      SimpleNamespace(username='durov', active=True)])
        self.assertEqual(tg.username_of(u), 'durov')
        self.assertEqual(tg.username_of(SimpleNamespace(username='x')), 'x')
        self.assertIsNone(tg.username_of(SimpleNamespace()))


class Voice(unittest.TestCase):
    def test_ogg_opus_duration(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'v.ogg'
            p.write_bytes(ogg(312, 312 + 48000 * 4 + 35000))
            self.assertAlmostEqual(tg.ogg_opus_duration(p), 4.729, places=3)
            attr = tg.voice_attributes(p)[0]
            self.assertEqual((attr.duration, attr.voice), (5, True))
            p.write_bytes(b'ID3 not ogg')
            self.assertIsNone(tg.ogg_opus_duration(p))
            self.assertIsNone(tg.voice_attributes(p))


class SendStatus(unittest.IsolatedAsyncioTestCase):
    async def send(self, pending, noforwards, **kw):
        a = SimpleNamespace(target='me', text='hi', url=None, execute=True, protect=True, repeat=None,
                            at=tg.WHEN_ONLINE, silent=False, delete_after=False, as_document=False, voice=False)
        for k, v in kw.items():
            setattr(a, k, v)
        client = AsyncMock()
        client.get_entity.return_value = tg.types.User(id=1, first_name='Me')
        msg = SimpleNamespace(id=77, chat_id=1, date=None, file=None, voice=None, video=None, gif=None,
                              photo=None, document=None, noforwards=noforwards, schedule_repeat_period=None)
        client.send_message.return_value = msg
        client.get_messages.return_value = [SimpleNamespace(id=i) for i in pending]
        with tempfile.TemporaryDirectory() as d, patch.object(tg, 'PRIVATE', Path(d)), \
                patch.object(tg, 'resolve', AsyncMock(return_value=('peer', None, None))), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            await tg.send_messages(client, a, [], None)
        return json.loads(out.getvalue())

    async def test_online_delivered_at_once_is_reported(self):
        self.assertEqual((await self.send([], True))['status'], 'sent_now')
        self.assertEqual((await self.send([77], True))['status'], 'scheduled')

    async def test_dropped_protection_is_reported(self):
        self.assertIn('forwarding protection', (await self.send([77], None))['warning'])
        self.assertNotIn('warning', await self.send([77], True))



class CaptionEdits(unittest.IsolatedAsyncioTestCase):
    def photo_message(self, **kw):
        base = dict(id=5, chat_id=-100, out=True, raw_text='old caption', rich_message=None,
                    media=tg.types.MessageMediaPhoto(), gif=None, video_note=None, voice=None, sticker=None,
                    video=None, audio=None, photo=True, document=None)
        base.update(kw)
        return SimpleNamespace(**base)

    async def test_rich_edit_refuses_a_message_with_a_picture(self):
        client = AsyncMock()
        client.get_messages.return_value = self.photo_message()
        args = SimpleNamespace(command='rich-edit', target='@chat', message_id=5)
        with patch.object(tg, 'resolve', AsyncMock(return_value=('peer', None, None))):
            with self.assertRaises(tg.UserError) as e:
                await tg.write_rich(client, args, tg.types.InputRichMessageMarkdown('# x'))
        self.assertIn('caption', str(e.exception))
        client.assert_not_called()  # no edit request was sent

    async def test_edit_caption_keeps_the_picture(self):
        client = AsyncMock()
        client.get_messages.side_effect = [self.photo_message(), self.photo_message(raw_text='new caption')]
        args = SimpleNamespace(target='@chat', message_id=5, text='**new** caption', execute=True)
        with patch.object(tg, 'resolve', AsyncMock(return_value=('peer', None, None))), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            await tg.edit_text(client, args)
        result = json.loads(out.getvalue())
        self.assertEqual((result['edits'], result['status'], result['attachment_kept']), ('caption', 'verified', True))
        client.edit_message.assert_awaited_once_with('peer', 5, '**new** caption', link_preview=False)

    async def test_edit_refuses_foreign_and_rich_messages(self):
        for m in (self.photo_message(out=False), self.photo_message(media=None, rich_message=object())):
            client = AsyncMock()
            client.get_messages.return_value = m
            with patch.object(tg, 'resolve', AsyncMock(return_value=('peer', None, None))), \
                    self.assertRaises(tg.UserError):
                await tg.edit_text(client, SimpleNamespace(target='@c', message_id=5, text='x', execute=True))
            client.edit_message.assert_not_called()

if __name__ == '__main__':
    unittest.main()
