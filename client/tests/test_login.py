"""Interactive login (tg.py login): prompts, retries, two-step password."""
import contextlib
import importlib.util
import io
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

spec = importlib.util.spec_from_file_location('tg', Path(__file__).resolve().parents[1] / 'tg.py')
tg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tg)


def client(sign_in_effects):
    c = AsyncMock()
    c.is_user_authorized.return_value = False
    c.send_code_request.return_value = SimpleNamespace(type=tg.types.auth.SentCodeTypeApp(length=5),
                                                       phone_code_hash='h')
    c.sign_in.side_effect = sign_in_effects
    c.get_me.return_value = SimpleNamespace(id=1, username='me')
    return c


class Login(unittest.IsolatedAsyncioTestCase):
    async def run_login(self, c, answer='y', secrets=()):
        with patch('builtins.input', return_value=answer), patch('getpass.getpass', side_effect=list(secrets)), \
                contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()):
            await tg.interactive_login(c, '+79991234567')
        return out.getvalue()

    async def test_refusal_sends_nothing(self):
        c = client([])
        with self.assertRaises(tg.UserError):
            await self.run_login(c, answer='n')
        c.send_code_request.assert_not_called()

    async def test_wrong_code_then_right(self):
        c = client([tg.errors.PhoneCodeInvalidError(None), None])
        self.assertIn('"authorized": true', await self.run_login(c, secrets=['111', '12-345']))
        self.assertEqual(c.sign_in.call_args.kwargs['code'], '12345')

    async def test_two_step_password_with_one_mistake(self):
        c = client([tg.errors.SessionPasswordNeededError(None), tg.errors.PasswordHashInvalidError(None), None])
        await self.run_login(c, secrets=['12345', 'wrong', 'right'])
        self.assertEqual(c.sign_in.call_args.kwargs, {'password': 'right'})

    async def test_three_wrong_codes_stop(self):
        c = client([tg.errors.PhoneCodeInvalidError(None)] * 3)
        with self.assertRaises(tg.UserError):
            await self.run_login(c, secrets=['1', '2', '3'])

    def test_mask_and_credentials_file(self):
        self.assertEqual(tg.mask_phone('+7 999 123-45-67'), '+7********67')
        with tempfile.TemporaryDirectory() as d, patch.object(tg, 'PRIVATE', Path(d)), \
                patch.dict('os.environ', {}, clear=True), \
                patch('builtins.input', side_effect=['x', '123', '+7 999 1234567']), \
                patch('getpass.getpass', side_effect=['short', 'a' * 32]), \
                contextlib.redirect_stderr(io.StringIO()):
            tg.ask_credentials()
            path = Path(d) / 'credentials.env'
            self.assertEqual(path.read_text(), f'TG_API_ID=123\nTG_API_HASH={"a" * 32}\nTG_PHONE=+79991234567\n')
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)



class Credentials(unittest.IsolatedAsyncioTestCase):
    def test_file_wins_over_environment(self):
        with tempfile.TemporaryDirectory() as d, patch.object(tg, 'PRIVATE', Path(d)), \
                patch.dict('os.environ', {'TG_API_ID': '999', 'TG_API_HASH': 'e' * 32, 'TG_PHONE': '+111'}, clear=True):
            (Path(d) / 'credentials.env').write_text('TG_API_ID=123\nTG_PHONE=+79990000000\n')
            values, sources = tg.load_credentials()
            self.assertEqual(values, {'TG_API_ID': '123', 'TG_API_HASH': 'e' * 32, 'TG_PHONE': '+79990000000'})
            self.assertEqual(sources, {'TG_API_ID': 'file', 'TG_API_HASH': 'environment', 'TG_PHONE': 'file'})

    def test_login_ignores_environment(self):
        with tempfile.TemporaryDirectory() as d, patch.object(tg, 'PRIVATE', Path(d)), \
                patch.dict('os.environ', {'TG_API_ID': '999', 'TG_API_HASH': 'e' * 32, 'TG_PHONE': '+111'}, clear=True), \
                patch('builtins.input', side_effect=['123', '+79991234567']), \
                patch('getpass.getpass', side_effect=['a' * 32]), contextlib.redirect_stderr(io.StringIO()):
            tg.ask_credentials()
            self.assertIn('TG_API_ID=123', (Path(d) / 'credentials.env').read_text())

    async def test_status_before_login_stays_offline(self):
        with tempfile.TemporaryDirectory() as d, patch.object(tg, 'PRIVATE', Path(d)), \
                patch.dict('os.environ', {}, clear=True), patch.object(tg, 'Client') as client, \
                contextlib.redirect_stdout(io.StringIO()) as out:
            (Path(d) / 'credentials.env').write_text(f'TG_API_ID=123\nTG_API_HASH={"a" * 32}\n')
            await tg.run(SimpleNamespace(command='status'))
        client.assert_not_called()
        self.assertIn('"authorized": false', out.getvalue())
        self.assertIn('"credentials_source": ["file"]', out.getvalue())


if __name__ == '__main__':
    unittest.main()
