import asyncio
import importlib.util
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

spec = importlib.util.spec_from_file_location('tg', Path(__file__).resolve().parents[1] / 'tg.py')
tg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tg)
from telethon import errors  # noqa: E402
from telethon.sessions import MemorySession  # noqa: E402
from telethon.tl import functions, types  # noqa: E402


class ScheduleArg(unittest.TestCase):
    def test_forms(self):
        self.assertEqual(tg.schedule_arg('online'), tg.WHEN_ONLINE)
        at = tg.schedule_arg('+2h')
        self.assertAlmostEqual((at - datetime.now(timezone.utc)).total_seconds(), 7200, delta=5)
        future = (datetime.now(timezone.utc) + timedelta(days=3)).replace(microsecond=0)
        self.assertEqual(tg.schedule_arg(future.isoformat()), future)
        naive = (datetime.now(timezone.utc) + timedelta(days=1)).replace(tzinfo=None, microsecond=0)
        self.assertEqual(tg.schedule_arg(naive.isoformat()), naive.replace(tzinfo=timezone.utc))

    def test_rejects(self):
        past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        for bad in (past, '+10s', 'tomorrow', '+400d'):
            with self.subTest(bad=bad):
                with self.assertRaises(Exception):
                    tg.schedule_arg(bad)


class RepeatRules(unittest.TestCase):
    def setUp(self):
        box = Path(tempfile.mkdtemp())
        tg.OUTBOX = box
        (box / 'a.mp4').write_bytes(b'v')

    def args(self, **kw):
        base = dict(target='@user', file=[], url=None, thumb=None, text='hi', at=None, repeat=None)
        base.update(kw)
        return SimpleNamespace(**base)

    def test_repeat_needs_time_and_single_message(self):
        at = tg.schedule_arg('+1d')
        for bad in (self.args(repeat='daily'), self.args(repeat='daily', at=tg.WHEN_ONLINE),
                    self.args(repeat='weekly', at=at, file=['a.mp4', 'a.mp4'])):
            with self.subTest(bad=bad):
                with self.assertRaises(tg.UserError):
                    tg.validate_send(bad)
        self.assertEqual(tg.validate_send(self.args(repeat='monthly', at=at, file=['a.mp4']))[0][0].name, 'a.mp4')

    def test_periods_match_telegram(self):
        self.assertEqual(sorted(tg.REPEAT_PERIODS.values()),
                         [86400, 604800, 1209600, 2592000, 7862400, 15724800, 31536000])


class SendOverrides(unittest.TestCase):
    def test_fields_are_set_on_send_requests_only(self):
        seen = []

        async def fake_call(self, request, ordered=False, flood_sleep_threshold=None):
            seen.append(request)
        saved = tg.TelegramClient.__call__
        tg.TelegramClient.__call__ = fake_call
        try:
            client = tg.Client(MemorySession(), 1, 'a' * 32)
            client.send_overrides = {'noforwards': True, 'schedule_repeat_period': 86400}
            send = functions.messages.SendMediaRequest(peer=types.InputPeerSelf(), media=types.InputMediaEmpty(),
                                                       message='x', random_id=1)
            other = functions.messages.GetScheduledHistoryRequest(peer=types.InputPeerSelf(), hash=0)
            album = functions.messages.SendMultiMediaRequest(peer=types.InputPeerSelf(), multi_media=[])
            for r in (send, other, album):
                asyncio.run(client(r))
        finally:
            tg.TelegramClient.__call__ = saved
        self.assertTrue(send.noforwards)
        self.assertEqual(send.schedule_repeat_period, 86400)
        self.assertTrue(album.noforwards)
        self.assertFalse(hasattr(other, 'noforwards'))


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
                    await h(types.UpdateTranscribedAudio(peer=types.PeerUser(1), msg_id=request.msg_id,
                                                         transcription_id=99, text='other', pending=False))
                    await h(types.UpdateTranscribedAudio(peer=types.PeerUser(1), msg_id=request.msg_id,
                                                         transcription_id=5, text=self.final, pending=False))
            asyncio.get_running_loop().create_task(push())
        return self.first


class Transcribe(unittest.TestCase):
    def run_t(self, client, wait=2):
        return asyncio.run(tg.transcribe_message(client, 'peer', 7, wait=wait))

    def test_immediate(self):
        r = self.run_t(FakeTranscriber(types.messages.TranscribedAudio(
            transcription_id=5, text='готово', trial_remains_num=2, trial_remains_until_date=1800000000)))
        self.assertEqual((r['text'], r['pending'], r['trial_remains']), ('готово', False, 2))
        self.assertEqual(r['trial_resets_at'].year, 2027)

    def test_pending_then_update(self):
        client = FakeTranscriber(types.messages.TranscribedAudio(transcription_id=5, text='гот', pending=True),
                                 final='готово целиком')
        r = self.run_t(client)
        self.assertEqual((r['text'], r['pending']), ('готово целиком', False))
        self.assertEqual(client.handlers, [])

    def test_pending_timeout(self):
        client = FakeTranscriber(types.messages.TranscribedAudio(transcription_id=5, text='гот', pending=True))
        r = self.run_t(client, wait=1)
        self.assertEqual((r['text'], r['pending']), ('гот', True))

    def test_premium_error_is_explained(self):
        client = FakeTranscriber(None, error=errors.PremiumAccountRequiredError(request=None))
        with self.assertRaises(tg.UserError) as ctx:
            self.run_t(client)
        self.assertTrue(str(ctx.exception).startswith('PREMIUM_ACCOUNT_REQUIRED'))


if __name__ == '__main__':
    unittest.main()
