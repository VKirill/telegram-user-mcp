import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

spec = importlib.util.spec_from_file_location('tg', Path(__file__).resolve().parents[1] / 'tg.py')
tg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tg)


def args(**kw):
    base = dict(target='@user', file=[], url=None, thumb=None, text=None)
    base.update(kw)
    return SimpleNamespace(**base)


class Outbox(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.box = self.tmp / 'outbox'
        tg.OUTBOX = self.box
        self.box.mkdir()
        (self.box / 'a.mp4').write_bytes(b'video')
        (self.box / 'thumb.jpg').write_bytes(b'jpg')
        (self.tmp / 'account.session').write_bytes(b'secret')

    def test_files_resolve_inside_outbox(self):
        files, thumb = tg.validate_send(args(file=['a.mp4'], thumb='thumb.jpg'))
        self.assertEqual(files, [(self.box / 'a.mp4').resolve()])
        self.assertEqual(thumb, (self.box / 'thumb.jpg').resolve())
        self.assertEqual(tg.validate_send(args(file=[str(self.box / 'a.mp4')]))[0], files)

    def test_private_files_cannot_be_attached(self):
        os.symlink(self.tmp / 'account.session', self.box / 'link.session')
        for bad in ('../account.session', str(self.tmp / 'account.session'), 'link.session', '.', 'missing.mp4'):
            with self.subTest(bad=bad):
                with self.assertRaises(tg.UserError):
                    tg.validate_send(args(file=[bad]))

    def test_limits(self):
        (self.box / 'empty.txt').write_bytes(b'')
        cases = [args(file=['empty.txt']), args(), args(text='  '), args(file=['a.mp4'] * 11),
                 args(file=['a.mp4', 'a.mp4'], thumb='thumb.jpg'), args(url='file:///etc/passwd'),
                 args(target='https://t.me/x/5', text='hi'), args(file=['a.mp4', 'a.mp4'], voice=True)]
        for a in cases:
            with self.subTest(a=a):
                with self.assertRaises(tg.UserError):
                    tg.validate_send(a)

    def test_text_only_and_url_are_valid(self):
        self.assertEqual(tg.validate_send(args(text='hi')), ([], None))
        self.assertEqual(tg.validate_send(args(url='https://example.com/a.mp4')), ([], None))


if __name__ == '__main__':
    unittest.main()
