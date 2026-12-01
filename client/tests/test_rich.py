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


class Rich(unittest.IsolatedAsyncioTestCase):
    def args(self, **kwargs):
        defaults = dict(command='rich-send', target='me', markdown_file=None, html_file=None,
                        rtl=False, execute=False, silent=True, random_id=123456, reply_to=None)
        return SimpleNamespace(**(defaults | kwargs))

    async def test_preview_does_not_connect(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'post.md'
            p.write_text('# Heading\n\nHello')
            args = self.args(markdown_file=str(p))
            with patch.object(tg, 'TelegramClient') as client, contextlib.redirect_stdout(io.StringIO()) as out:
                await tg.run(args)
            client.assert_not_called()
            self.assertTrue(json.loads(out.getvalue())['dry_run'])
            self.assertEqual(type(tg.rich_content(args)).__name__, 'InputRichMessageMarkdown')
            p.write_text('  ')
            with self.assertRaises(tg.UserError):
                tg.rich_content(args)

    async def test_stdin_source(self):
        md = self.args(markdown_stdin=True)
        with patch.object(tg.sys, 'stdin', io.StringIO('# From stdin')):
            content = tg.rich_content(md)
        self.assertEqual(type(content).__name__, 'InputRichMessageMarkdown')
        self.assertEqual(content.markdown, '# From stdin')
        html = self.args(html_stdin=True)
        with patch.object(tg.sys, 'stdin', io.StringIO('<b>x</b>')):
            self.assertEqual(type(tg.rich_content(html)).__name__, 'InputRichMessageHTML')
        with patch.object(tg.sys, 'stdin', io.StringIO('   ')), self.assertRaises(tg.UserError):
            tg.rich_content(self.args(markdown_stdin=True))

    async def test_html_and_wrong_target(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'post.html'
            p.write_text('<h1>Test</h1>')
            self.assertEqual(type(tg.rich_content(self.args(html_file=str(p)))).__name__, 'InputRichMessageHTML')
        for target in ('https://t.me/example/42', 'https://t.me/+invite'):
            with self.assertRaises(tg.UserError):
                tg.validate_rich_target(self.args(target=target))

    async def test_long_message_is_read_in_full(self):
        heading = tg.types.PageBlockHeading1(text=tg.types.TextPlain('Title'))
        body = tg.types.PageBlockParagraph(text=tg.types.TextPlain('word ' * 2000))
        full = SimpleNamespace(id=42, rich_message=tg.types.RichMessage(
            blocks=[heading, body], photos=[], documents=[]))

        async def call(request):
            if isinstance(request, tg.functions.messages.GetRichMessageRequest):
                self.assertEqual(request.id, 42)
                return SimpleNamespace(messages=[full])
            return tg.types.Updates(updates=[tg.types.UpdateMessageID(id=42, random_id=123456)],
                                    users=[], chats=[], date=None, seq=1)

        with tempfile.TemporaryDirectory() as d, patch.object(tg, 'PRIVATE', Path(d)):
            client = AsyncMock(side_effect=call)
            client.get_input_entity.return_value = tg.types.InputPeerSelf()
            client.get_messages.return_value = SimpleNamespace(
                id=42, chat_id=1, sender_id=1, via_bot_id=None,
                rich_message=tg.types.RichMessage(blocks=[heading], photos=[], documents=[], part=True))
            with contextlib.redirect_stdout(io.StringIO()) as out:
                await tg.write_rich(client, self.args(), tg.types.InputRichMessageMarkdown('# Title'))
            result = json.loads(out.getvalue())
            self.assertEqual(result['status'], 'verified')
            self.assertTrue(result['messages'][0]['collapsed'])
            self.assertEqual(result['messages'][0]['text_chars'], len('Title\n' + 'word ' * 2000))
            self.assertIn('Show more', result['note'])

    async def test_native_send_and_edit_readback(self):
        for command in ('rich-send', 'rich-edit'):
            with tempfile.TemporaryDirectory() as d, patch.object(tg, 'PRIVATE', Path(d)):
                args = self.args(command=command, message_id=42)
                response = tg.types.Updates(updates=[tg.types.UpdateMessageID(id=42, random_id=123456)],
                                            users=[], chats=[], date=None, seq=1)
                client = AsyncMock(return_value=response)
                client.get_input_entity.return_value = tg.types.InputPeerSelf()
                client.get_messages.return_value = SimpleNamespace(
                    chat_id=123, sender_id=123, via_bot_id=None,
                    rich_message=tg.types.RichMessage(blocks=[tg.types.PageBlockDivider()], photos=[], documents=[]))
                content = tg.types.InputRichMessageMarkdown('# Test')
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    await tg.write_rich(client, args, content)
                request = client.call_args.args[0]
                self.assertIs(request.rich_message, content)
                self.assertEqual(type(request).__name__, 'SendMessageRequest' if command == 'rich-send' else 'EditMessageRequest')
                result = json.loads(out.getvalue())
                self.assertEqual(result['status'], 'verified')
                self.assertEqual(result['message_ids'], [42])
                receipt = Path(result['receipt']).read_text()
                self.assertNotIn('# Test', receipt)
                if command == 'rich-send':
                    self.assertEqual(json.loads(receipt)['random_id'], 123456)

    async def test_accepted_but_readback_failed_is_not_a_send_failure(self):
        with tempfile.TemporaryDirectory() as d, patch.object(tg, 'PRIVATE', Path(d)):
            client = AsyncMock(return_value=tg.types.Updates(
                updates=[tg.types.UpdateMessageID(id=42, random_id=123456)], users=[], chats=[], date=None, seq=1))
            client.get_input_entity.return_value = tg.types.InputPeerSelf()
            client.get_messages.side_effect = OSError('synthetic disconnect')
            with contextlib.redirect_stdout(io.StringIO()) as out:
                await tg.write_rich(client, self.args(), tg.types.InputRichMessageMarkdown('# Test'))
            self.assertEqual(json.loads(out.getvalue())['status'], 'accepted_unverified')
            client.assert_awaited_once()


if __name__ == '__main__':
    unittest.main()
