import asyncio
import importlib.util
import json
import tempfile
import unittest
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

spec = importlib.util.spec_from_file_location('tg', Path(__file__).resolve().parents[1] / 'tg.py')
tg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tg)


def msg(id, text='', kind=None, size=10, name=None, day=1):
    flags = {k: None for k in ('gif', 'video_note', 'voice', 'sticker', 'video', 'audio', 'photo', 'document')}
    media = None
    file = None
    if kind == 'webpage':
        media = tg.types.MessageMediaWebPage(webpage=tg.types.WebPageEmpty(id=1))
        flags['photo'] = object()  # Telethon exposes a preview photo; it must not be downloaded
    elif kind:
        media = object()
        flags[kind] = object()
        if kind != 'photo':
            flags['document'] = object()
        file = SimpleNamespace(name=name, size=size, mime_type='application/x-test', ext='.bin', duration=None)
    return SimpleNamespace(id=id, date=datetime(2026, 1, day, tzinfo=timezone.utc), edit_date=None,
                           sender_id=7, sender=None, raw_text=text, reply_to_msg_id=None, grouped_id=None,
                           views=None, forwards=None, action=None, entities=None, fwd_from=None,
                           media=media, file=file, **flags)


class FakeClient:
    messages = []
    fail_ids = set()
    cancel_after = None

    def __init__(self, *a, **kw):
        self.kw = kw

    async def connect(self):
        pass

    async def disconnect(self):
        pass

    async def is_user_authorized(self):
        return True

    async def get_entity(self, peer):
        return SimpleNamespace(id=42, title='Test chat', username='test')

    async def iter_messages(self, peer, **kw):
        assert kw.get('reverse') is True
        for m in self.messages:
            if kw.get('offset_date') and m.date < kw['offset_date']:
                continue
            if self.cancel_after is not None and m.id > self.cancel_after:
                tg._cancelled = True
            yield m

    async def download_media(self, m, file):
        if m.id in self.fail_ids:
            raise ConnectionError('boom')
        Path(file).write_bytes(b'x' * m.file.size)
        return file


class Export(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        tg._cancelled = False
        FakeClient.messages = [
            msg(1, 'hello'),
            msg(2, 'photo', 'photo', size=5),
            msg(3, 'link preview', 'webpage'),
            msg(4, 'doc', 'document', size=7, name='Отчёт 2026.pdf'),
            msg(5, 'big video', 'video', size=3 * 1024 * 1024, day=2),
            msg(6, 'broken', 'document', size=4, name='bad.bin', day=3),
        ]
        FakeClient.fail_ids = {6}
        FakeClient.cancel_after = None
        self.saved = (tg.Client, tg.memory_session, tg.api_credentials, tg.resolve, tg.utils.get_peer_id,
                      tg.utils.get_display_name)
        tg.Client = FakeClient
        tg.memory_session = lambda: None
        tg.api_credentials = lambda: (1, 'a' * 32)

        async def resolve(client, target):
            return 'peer', None, None
        tg.resolve = resolve
        tg.utils.get_peer_id = lambda e: -1000042
        tg.utils.get_display_name = lambda e: getattr(e, 'title', None)

    def tearDown(self):
        (tg.Client, tg.memory_session, tg.api_credentials, tg.resolve, tg.utils.get_peer_id,
         tg.utils.get_display_name) = self.saved
        tg._cancelled = False

    def run_export(self, **kw):
        args = dict(target='@test', job_dir=str(self.tmp / 'job'), media=tg.media_filter('all'),
                    max_file_mb=2, after=None, before=None, archive=True, keep_files=False, transcribe=False)
        args.update(kw)
        try:
            asyncio.run(tg.run_export(SimpleNamespace(**args)))
        except tg.UserError:
            pass
        job = self.tmp / 'job'
        return job, json.loads((job / 'progress.json').read_text())

    def test_full_export_with_files_and_zip(self):
        job, state = self.run_export()
        self.assertEqual(state['status'], 'done')
        self.assertEqual((state['messages'], state['files'], state['files_skipped'], state['file_errors']), (6, 2, 1, 1))
        self.assertEqual(state['archive'], 'export.zip')
        self.assertFalse((job / 'files').exists())  # packed into the zip
        result = json.loads((job / 'result.json').read_text())
        self.assertEqual(result['format'], tg.EXPORT_FORMAT)
        self.assertEqual(result['chat']['title'], 'Test chat')
        self.assertEqual([m['id'] for m in result['messages']], [1, 2, 3, 4, 5, 6])
        self.assertTrue(result['summary']['complete'])
        by_id = {m['id']: m for m in result['messages']}
        self.assertEqual(by_id[3]['media_type'], 'webpage')
        self.assertNotIn('file', by_id[3])
        self.assertEqual(by_id[4]['file']['path'], 'files/document/4_Отчёт_2026.pdf')
        self.assertEqual(by_id[5]['file']['skipped'], 'too_large')
        self.assertEqual(by_id[6]['file']['error'], 'ConnectionError')
        with zipfile.ZipFile(job / 'export.zip') as z:
            names = set(z.namelist())
        self.assertEqual(names, {'result.json', 'files/photo/2_photo.bin', 'files/document/4_Отчёт_2026.pdf'})
        self.assertFalse(list(job.rglob('*.partial')))

    def test_no_media_no_archive_period(self):
        job, state = self.run_export(media=tg.media_filter('none'), archive=False,
                                     after=datetime(2026, 1, 2, tzinfo=timezone.utc),
                                     before=datetime(2026, 1, 3, tzinfo=timezone.utc))
        self.assertEqual(state['status'], 'done')
        self.assertIsNone(state.get('archive'))
        result = json.loads((job / 'result.json').read_text())
        self.assertEqual([m['id'] for m in result['messages']], [5])
        self.assertIsNone(result['messages'][0]['file']['path'])

    def test_cancel_leaves_valid_json(self):
        FakeClient.cancel_after = 2
        job, state = self.run_export()
        self.assertEqual(state['status'], 'cancelled')
        self.assertIsNone(state.get('archive'))
        result = json.loads((job / 'result.json').read_text())
        self.assertEqual([m['id'] for m in result['messages']], [1, 2])
        self.assertFalse(result['summary']['complete'])

    def test_transcribe_voice_messages(self):
        FakeClient.messages = [msg(1, 'hi'), msg(2, '', 'voice', size=3), msg(3, '', 'voice', size=3)]
        calls = []

        async def fake_transcribe(client, peer, msg_id, wait=90):
            calls.append(msg_id)
            if msg_id == 3:
                raise tg.UserError('PREMIUM_ACCOUNT_REQUIRED: needs Telegram Premium')
            return dict(message_id=msg_id, text='привет', pending=False, trial_remains=1, trial_resets_at=None)
        saved = tg.transcribe_message
        tg.transcribe_message = fake_transcribe
        try:
            job, state = self.run_export(transcribe=True, archive=False)
        finally:
            tg.transcribe_message = saved
        result = json.loads((job / 'result.json').read_text())
        by_id = {m['id']: m for m in result['messages']}
        self.assertEqual(by_id[2]['transcription'], 'привет')
        self.assertIn('PREMIUM_ACCOUNT_REQUIRED', by_id[3]['transcription_error'])
        self.assertEqual(result['summary']['transcribed'], 1)
        self.assertIn('PREMIUM', result['summary']['transcription_stopped'])
        self.assertEqual(calls, [2, 3])

    def test_media_filter(self):
        self.assertEqual(tg.media_filter('none'), set())
        self.assertEqual(tg.media_filter('photo, video'), {'photo', 'video'})
        with self.assertRaises(Exception):
            tg.media_filter('photo,exe')

    def test_media_kind(self):
        self.assertIsNone(tg.media_kind(msg(1)))
        self.assertEqual(tg.media_kind(msg(1, kind='webpage')), 'webpage')
        self.assertEqual(tg.media_kind(msg(1, kind='voice')), 'voice')
        self.assertEqual(tg.media_kind(msg(1, kind='photo')), 'photo')


if __name__ == '__main__':
    unittest.main()
