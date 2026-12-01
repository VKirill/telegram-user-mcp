import importlib.util
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

spec = importlib.util.spec_from_file_location('tg', Path(__file__).resolve().parents[1] / 'tg.py')
tg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tg)


class Links(unittest.TestCase):
    def test_supported_links(self):
        cases = {
            'https://t.me/example/42': ('example', 42, None),
            't.me/s/example/42?single': ('example', 42, None),
            'https://t.me/c/123456/42': (-100123456, 42, None),
            'https://t.me/c/123456/9/42': (-100123456, 42, 9),
            'https://t.me/example/42?thread=9': ('example', 42, 9),
            '@example': ('@example', None, None),
            '-100123456': (-100123456, None, None),
            'me': ('me', None, None),
        }
        for raw, result in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(tg.parse_target(raw), result)

    def test_no_wrong_target_or_join(self):
        for raw in ('https://evil.test/example/42', 'https://t.me/+invite',
                    'https://t.me/joinchat/hash', 'https://t.me/example/42?comment=5',
                    'https://t.me/c/no/42', 'https://t.me/example/0',
                    'https://t.me/example/1/2/3', 'https://t.me/s'):
            with self.subTest(raw=raw), self.assertRaises(tg.UserError):
                tg.parse_target(raw)

    def test_consumed_login_file(self):
        old = tg.PRIVATE
        try:
            with tempfile.TemporaryDirectory() as d:
                tg.PRIVATE = Path(d)
                f = tg.PRIVATE / 'login.env'
                f.write_text('TG_LOGIN_CODE=synthetic-test-code\n')
                self.assertEqual(tg.consume_login_secret('TG_LOGIN_CODE'), 'synthetic-test-code')
                self.assertFalse(f.exists())
        finally:
            tg.PRIVATE = old


class Selection(unittest.IsolatedAsyncioTestCase):
    async def test_download_never_trusts_filename_or_overwrites(self):
        m = SimpleNamespace(id=42, chat_id=-100123, date=tg.date_arg('2026-09-01'),
                            sender_id=1, raw_text='test', grouped_id=None, reply_to_msg_id=None,
                            views=None, forwards=None,
                            file=SimpleNamespace(name='../../outside.pdf', ext='.pdf', size=4, mime_type='application/pdf'))
        async def download(message, file):
            Path(file).write_bytes(b'test')
            return file
        client = SimpleNamespace(download_media=download)
        with tempfile.TemporaryDirectory() as d:
            first = await tg.download_record(client, m, Path(d))
            second = await tg.download_record(client, m, Path(d))
            a, b = Path(first['downloaded_to']), Path(second['downloaded_to'])
            self.assertNotEqual(a, b)
            self.assertEqual(a.read_bytes(), b'test')
            self.assertTrue(a.is_relative_to(d))
            self.assertEqual(a.name, 'media.pdf')
            self.assertTrue((a.parent / 'message.json').exists())
            m.file.size = 10
            with self.assertRaises(tg.UserError):
                await tg.download_record(client, m, Path(d))
            self.assertEqual(len(list(Path(d).glob('*/media.pdf'))), 2)
            self.assertEqual(len(list(Path(d).glob('*/*.partial'))), 1)

    async def test_post_does_not_export_channel(self):
        client = SimpleNamespace(get_input_entity=AsyncMock(return_value='peer'))
        args = SimpleNamespace(command='history', target='https://t.me/example/42')
        with self.assertRaises(tg.UserError):
            _ = [m async for m in tg.selected_messages(client, args)]

    async def test_album_excludes_other_messages(self):
        chosen = SimpleNamespace(id=42, grouped_id=7)
        sibling = SimpleNamespace(id=41, grouped_id=7)
        unrelated = SimpleNamespace(id=43, grouped_id=8)
        client = SimpleNamespace(get_input_entity=AsyncMock(return_value='peer'),
                                 get_messages=AsyncMock(side_effect=[chosen, [None, unrelated, chosen, sibling]]))
        args = SimpleNamespace(command='post', target='https://t.me/example/42', album=True)
        result = [m.id async for m in tg.selected_messages(client, args)]
        self.assertEqual(result, [41, 42])

    async def test_period_boundaries(self):
        async def messages(peer, **kwargs):
            self.assertEqual(kwargs['offset_date'], tg.date_arg('2026-09-01'))
            for day in ('2026-08-20', '2026-08-01', '2026-07-31'):
                yield SimpleNamespace(date=tg.date_arg(day))
        client = SimpleNamespace(get_input_entity=AsyncMock(return_value='peer'), iter_messages=messages)
        args = SimpleNamespace(command='history', target='@example', limit=100, search=None,
                               after=tg.date_arg('2026-08-01'), before=tg.date_arg('2026-09-01'))
        self.assertEqual(len([m async for m in tg.selected_messages(client, args)]), 2)


if __name__ == '__main__':
    unittest.main()
