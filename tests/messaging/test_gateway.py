"""Unit tests for messaging.gateway (MessagesGateway and Telethon mappers)."""

import asyncio
from datetime import datetime, timezone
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


class ChatActionsGatewayTest(unittest.IsolatedAsyncioTestCase):
    async def test_send_wrappers_forward_reply_to(self):
        client = SimpleNamespace(
            send_message=AsyncMock(return_value='sent_msg'),
            send_file=AsyncMock(return_value='sent_file'),
        )
        gw = MessagesGateway(client)
        await gw.send_message('peer', 'hello', reply_to=77)
        client.send_message.assert_awaited_once_with('peer', 'hello', reply_to=77)
        await gw.send_file('peer', '/tmp/a.txt', reply_to=88, caption='cap')
        client.send_file.assert_awaited_once_with('peer', '/tmp/a.txt', caption='cap', reply_to=88)

    async def test_forward_delete_pin_unpin_and_mark_read(self):
        client = AsyncMock(return_value='ok')
        client.get_messages = AsyncMock(
            return_value=[SimpleNamespace(id=5), SimpleNamespace(id=6)]
        )
        client.delete_messages = AsyncMock(return_value='deleted')
        client.send_read_acknowledge = AsyncMock(return_value=True)
        gw = MessagesGateway(client)

        from_peer = types.InputPeerUser(1, 2)
        to_peer = types.InputPeerSelf()
        await gw.forward_messages(
            to_peer,
            from_peer,
            [10, 11],
            silent=True,
            drop_author=True,
            drop_media_captions=True,
            noforwards=True,
        )
        fwd_req = client.call_args.args[0]
        self.assertIsInstance(fwd_req, functions.messages.ForwardMessagesRequest)
        self.assertEqual(fwd_req.from_peer, from_peer)
        self.assertEqual(fwd_req.to_peer, to_peer)
        self.assertEqual(fwd_req.id, [10, 11])
        self.assertTrue(fwd_req.silent)
        self.assertTrue(fwd_req.drop_author)
        self.assertTrue(fwd_req.drop_media_captions)
        self.assertTrue(fwd_req.noforwards)

        await gw.delete_messages(to_peer, [5, 6], revoke=False)
        client.get_messages.assert_awaited_once_with(to_peer, ids=[5, 6])
        client.delete_messages.assert_awaited_once_with(to_peer, [5, 6], revoke=False)

        await gw.pin_message(to_peer, 9, notify=True, pm_oneside=True)
        pin_req = client.call_args.args[0]
        self.assertIsInstance(pin_req, functions.messages.UpdatePinnedMessageRequest)
        self.assertEqual((pin_req.id, pin_req.silent, pin_req.unpin, pin_req.pm_oneside), (9, None, None, True))

        await gw.unpin_message(to_peer, 9, notify=False)
        unpin_req = client.call_args.args[0]
        self.assertIsInstance(unpin_req, functions.messages.UpdatePinnedMessageRequest)
        self.assertEqual((unpin_req.id, unpin_req.silent, unpin_req.unpin), (9, True, True))

        ok = await gw.mark_read(to_peer, max_id=42, clear_mentions=True, clear_reactions=True)
        self.assertTrue(ok)
        client.send_read_acknowledge.assert_awaited_once_with(
            to_peer, max_id=42, clear_mentions=True, clear_reactions=True
        )

    async def test_delete_messages_verifies_ownership_and_rejects_channel_no_revoke(self):
        user_peer = types.InputPeerUser(100, 200)
        chat_peer = types.InputPeerChat(300)
        chan_peer = types.InputPeerChannel(400, 500)

        # Missing message (None returned by Telethon when ID belongs to another dialog)
        client = AsyncMock()
        client.get_messages = AsyncMock(return_value=[SimpleNamespace(id=5, chat_id=100), None])
        client.delete_messages = AsyncMock()
        gw = MessagesGateway(client)
        with self.assertRaises(UserError):
            await gw.delete_messages(user_peer, [5, 6], revoke=True)
        client.delete_messages.assert_not_called()

        # Message with foreign chat_id returned
        client.get_messages = AsyncMock(
            return_value=[SimpleNamespace(id=5, chat_id=100), SimpleNamespace(id=6, chat_id=999)]
        )
        with self.assertRaises(UserError):
            await gw.delete_messages(user_peer, [5, 6], revoke=True)
        client.delete_messages.assert_not_called()

        # Basic group: wrong chat_id rejected before delete
        client.get_messages = AsyncMock(return_value=[SimpleNamespace(id=7, chat_id=-999)])
        with self.assertRaises(UserError):
            await gw.delete_messages(chat_peer, [7], revoke=True)
        client.delete_messages.assert_not_called()

        # Channel / supergroup: revoke=False rejected before any delete
        client.get_messages = AsyncMock(return_value=[SimpleNamespace(id=8, chat_id=-1000000000400)])
        with self.assertRaises(UserError):
            await gw.delete_messages(chan_peer, [8], revoke=False)
        client.delete_messages.assert_not_called()

        # Channel / supergroup: revoke=True with valid message succeeds
        await gw.delete_messages(chan_peer, [8], revoke=True)
        client.delete_messages.assert_awaited_once_with(chan_peer, [8], revoke=True)


class DraftsReactionsPollsWebAppGatewayTest(unittest.IsolatedAsyncioTestCase):
    async def test_drafts_get_and_save(self):
        now = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
        drafts_resp = types.Updates(
            updates=[
                types.UpdateDraftMessage(
                    peer=types.PeerUser(123),
                    draft=types.DraftMessage(
                        message='unfinished text',
                        date=now,
                        no_webpage=True,
                        reply_to=types.InputReplyToMessage(reply_to_msg_id=55),
                    ),
                ),
                types.UpdateDraftMessage(
                    peer=types.PeerUser(456),
                    draft=types.DraftMessageEmpty(date=now),
                ),
            ],
            users=[],
            chats=[],
            date=now,
            seq=1,
        )
        client = AsyncMock(side_effect=[drafts_resp, True])
        gw = MessagesGateway(client)
        drafts = await gw.get_all_drafts()
        self.assertIsInstance(client.call_args_list[0].args[0], functions.messages.GetAllDraftsRequest)
        self.assertEqual(
            drafts,
            [
                {
                    'chat_id': 123,
                    'text': 'unfinished text',
                    'date': now,
                    'reply_to_msg_id': 55,
                    'no_webpage': True,
                }
            ],
        )

        peer = types.InputPeerSelf()
        res = await gw.save_draft(peer, 'hello draft', reply_to=12, no_webpage=True)
        self.assertTrue(res)
        save_req = client.call_args_list[1].args[0]
        self.assertIsInstance(save_req, functions.messages.SaveDraftRequest)
        self.assertEqual(save_req.message, 'hello draft')
        self.assertTrue(save_req.no_webpage)
        self.assertIsInstance(save_req.reply_to, types.InputReplyToMessage)
        self.assertEqual(save_req.reply_to.reply_to_msg_id, 12)

    async def test_reactions_send_and_list(self):
        now = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
        react_list_resp = types.messages.MessageReactionsList(
            count=1,
            reactions=[
                types.MessagePeerReaction(
                    peer_id=types.PeerUser(7),
                    date=now,
                    reaction=types.ReactionEmoji(emoticon='👍'),
                    big=False,
                    unread=False,
                    my=True,
                )
            ],
            chats=[],
            users=[types.User(id=7, first_name='Alice', username='alice')],
            next_offset=None,
        )
        client = AsyncMock(side_effect=['ok1', 'ok2', react_list_resp])
        gw = MessagesGateway(client)
        peer = types.InputPeerSelf()

        await gw.send_reaction(peer, 10, emoji='🔥', big=True)
        req1 = client.call_args_list[0].args[0]
        self.assertIsInstance(req1, functions.messages.SendReactionRequest)
        self.assertTrue(req1.big)
        self.assertEqual([r.emoticon for r in req1.reaction], ['🔥'])

        await gw.send_reaction(peer, 10, remove=True)
        req2 = client.call_args_list[1].args[0]
        self.assertEqual(req2.reaction, [])

        listed = await gw.get_reactions_list(peer, 10, emoji='👍', limit=25)
        req3 = client.call_args_list[2].args[0]
        self.assertIsInstance(req3, functions.messages.GetMessageReactionsListRequest)
        self.assertEqual(req3.limit, 25)
        self.assertEqual(req3.reaction.emoticon, '👍')
        self.assertEqual(listed['count'], 1)
        self.assertEqual(listed['reactions'][0]['reaction'], '👍')
        self.assertEqual(listed['reactions'][0]['sender']['username'], 'alice')
        self.assertTrue(listed['reactions'][0]['my'])

    async def test_poll_create_vote_and_results(self):
        poll_upd = types.UpdateMessagePoll(
            poll_id=999,
            results=types.PollResults(
                total_voters=3,
                results=[
                    types.PollAnswerVoters(option=b'0', voters=1, chosen=False),
                    types.PollAnswerVoters(option=b'1', voters=2, chosen=True, correct=True),
                ],
                solution='Because',
            ),
        )
        updates = types.Updates(updates=[poll_upd], users=[], chats=[], date=None, seq=1)
        client = AsyncMock(side_effect=[updates, updates])
        client.send_file = AsyncMock(return_value=SimpleNamespace(id=55))
        gw = MessagesGateway(client)
        peer = types.InputPeerSelf()

        sent = await gw.create_poll(
            peer,
            'Best?',
            ['One', 'Two'],
            quiz=True,
            correct_option=1,
            public_voters=True,
            silent=True,
        )
        self.assertEqual(sent.id, 55)
        media = client.send_file.call_args.args[1]
        self.assertIsInstance(media, types.InputMediaPoll)
        self.assertEqual(media.correct_answers, [1])
        self.assertIsInstance(media.poll.question, types.TextWithEntities)
        self.assertEqual(media.poll.question.text, 'Best?')
        self.assertEqual([a.option for a in media.poll.answers], [b'0', b'1'])
        self.assertEqual([a.text.text for a in media.poll.answers], ['One', 'Two'])
        self.assertTrue(media.poll.quiz)
        self.assertTrue(media.poll.public_voters)
        self.assertTrue(client.send_file.call_args.kwargs['silent'])

        voted = await gw.vote_poll(peer, 55, [b'1'])
        vote_req = client.call_args_list[0].args[0]
        self.assertIsInstance(vote_req, functions.messages.SendVoteRequest)
        self.assertEqual(vote_req.options, [b'1'])
        self.assertEqual(voted['total_voters'], 3)
        self.assertEqual(voted['results'][1]['option'], '1')
        self.assertTrue(voted['results'][1]['chosen'])

        results = await gw.get_poll_results(peer, 55, poll_hash=123)
        res_req = client.call_args_list[1].args[0]
        self.assertIsInstance(res_req, functions.messages.GetPollResultsRequest)
        self.assertEqual(res_req.poll_hash, 123)
        self.assertEqual(results['solution'], 'Because')

    async def test_open_webapp_all_four_modes(self):
        bot_peer = types.InputPeerUser(777, 888)
        chat_peer = types.InputPeerSelf()
        res = types.WebViewResultUrl(
            url='https://miniapp.example/#tgWebAppData=secret',
            query_id=4242,
            fullsize=True,
        )
        client = AsyncMock(return_value=res)
        client.get_input_entity = AsyncMock(return_value=bot_peer)
        gw = MessagesGateway(client)

        out_btn = await gw.open_webapp(
            mode='button',
            bot='@bot',
            peer=chat_peer,
            url='https://miniapp.example/',
            start_param='go',
            platform='macos',
            compact=True,
        )
        req_btn = client.call_args_list[0].args[0]
        self.assertIsInstance(req_btn, functions.messages.RequestWebViewRequest)
        self.assertEqual(req_btn.url, 'https://miniapp.example/')
        self.assertEqual(req_btn.platform, 'macos')
        self.assertTrue(req_btn.compact)
        self.assertEqual(out_btn['query_id'], 4242)

        await gw.open_webapp(mode='main', bot='@bot', peer=chat_peer, platform='web')
        req_main = client.call_args_list[1].args[0]
        self.assertIsInstance(req_main, functions.messages.RequestMainWebViewRequest)

        await gw.open_webapp(mode='app', bot='@bot', peer=chat_peer, short_name='mini', platform='ios')
        req_app = client.call_args_list[2].args[0]
        self.assertIsInstance(req_app, functions.messages.RequestAppWebViewRequest)
        self.assertIsInstance(req_app.app, types.InputBotAppShortName)
        self.assertIsInstance(req_app.app.bot_id, types.InputUser)
        self.assertEqual(req_app.app.short_name, 'mini')

        await gw.open_webapp(mode='simple', bot='@bot', url='https://miniapp.example/', platform='tdesktop')
        req_simple = client.call_args_list[3].args[0]
        self.assertIsInstance(req_simple, functions.messages.RequestSimpleWebViewRequest)
        self.assertEqual(req_simple.url, 'https://miniapp.example/')


if __name__ == '__main__':
    unittest.main()
