"""Tests for messaging CLI subcommands and lazy public API."""
from __future__ import annotations

import unittest
from datetime import datetime, timezone

import telegram_user_mcp.messaging as messaging
from telegram_user_mcp.client_main import build_parser


class MessagingPublicApiTests(unittest.TestCase):
    def test_lazy_exports(self) -> None:
        expected = [
            "parse_target",
            "schedule_arg",
            "schedule_label",
            "username_of",
            "message_text",
            "rich_text",
            "REPEAT_PERIODS",
            "WHEN_ONLINE",
            "MessagesGateway",
            "message_record",
            "media_kind",
            "has_attachment",
            "ReadService",
            "ChatActionsService",
            "DraftsService",
            "ReactionsService",
            "PollsService",
            "WebAppService",
            "parse_message_ids",
            "validate_message_ids",
            "validate_reaction",
            "validate_poll",
            "resolve_poll_vote_options",
            "validate_draft",
            "validate_webapp_request",
        ]
        for name in expected:
            self.assertTrue(hasattr(messaging, name), f"missing export: {name}")
        with self.assertRaises(AttributeError):
            getattr(messaging, "nonexistent_symbol")


class MessagingCommandsParserTests(unittest.TestCase):
    def setUp(self) -> None:
        self.parser = build_parser()

    def test_rich_send_and_rich_edit(self) -> None:
        args = self.parser.parse_args(
            [
                "rich-send",
                "@alice",
                "--markdown-stdin",
                "--rtl",
                "--silent",
                "--reply-to",
                "42",
                "--random-id",
                "999",
                "--execute",
            ]
        )
        self.assertEqual(args.command, "rich-send")
        self.assertEqual(args.target, "@alice")
        self.assertTrue(args.markdown_stdin)
        self.assertTrue(args.rtl)
        self.assertTrue(args.silent)
        self.assertEqual(args.reply_to, 42)
        self.assertEqual(args.random_id, 999)
        self.assertTrue(args.execute)
        self.assertIsNotNone(args.command_spec.prepare)
        self.assertFalse(args.command_spec.receive_updates)

        edit_args = self.parser.parse_args(
            ["rich-edit", "@alice", "--html-file", "msg.html", "--message-id", "7"]
        )
        self.assertEqual(edit_args.command, "rich-edit")
        self.assertEqual(edit_args.html_file, "msg.html")
        self.assertEqual(edit_args.message_id, 7)
        self.assertFalse(edit_args.execute)
        self.assertIsNotNone(edit_args.command_spec.prepare)

    def test_edit_and_click(self) -> None:
        edit_args = self.parser.parse_args(
            ["edit", "me", "--message-id", "10", "--text", "updated", "--execute"]
        )
        self.assertEqual(edit_args.command, "edit")
        self.assertEqual(edit_args.target, "me")
        self.assertEqual(edit_args.message_id, 10)
        self.assertEqual(edit_args.text, "updated")
        self.assertTrue(edit_args.execute)
        self.assertIsNone(edit_args.command_spec.prepare)

        click_args = self.parser.parse_args(
            [
                "click",
                "@bot",
                "--message-id",
                "5",
                "--position",
                "1,2",
                "--share",
                "@group",
                "--wait",
                "3.5",
                "--limit",
                "4",
            ]
        )
        self.assertEqual(click_args.command, "click")
        self.assertEqual(click_args.position, (1, 2))
        self.assertEqual(click_args.share, "@group")
        self.assertEqual(click_args.wait, 3.5)
        self.assertEqual(click_args.limit, 4)
        self.assertFalse(click_args.execute)

    def test_scheduled_unschedule_and_transcribe(self) -> None:
        sched = self.parser.parse_args(["scheduled", "@alice"])
        self.assertEqual(sched.command, "scheduled")
        self.assertEqual(sched.target, "@alice")

        unsched = self.parser.parse_args(
            ["unschedule", "@alice", "--id", "1", "--id", "2", "--send-now", "--execute"]
        )
        self.assertEqual(unsched.command, "unschedule")
        self.assertEqual(unsched.id, [1, 2])
        self.assertTrue(unsched.send_now)
        self.assertTrue(unsched.execute)

        transcribe = self.parser.parse_args(
            ["transcribe", "@alice", "--message-id", "12", "--wait", "30"]
        )
        self.assertEqual(transcribe.command, "transcribe")
        self.assertEqual(transcribe.message_id, 12)
        self.assertEqual(transcribe.wait, 30)
        self.assertTrue(transcribe.command_spec.receive_updates)

    def test_search_post_and_history(self) -> None:
        search = self.parser.parse_args(
            ["search", "hello", "--limit", "15", "--only-private", "--snippet", "120"]
        )
        self.assertEqual(search.command, "search")
        self.assertEqual(search.query, "hello")
        self.assertEqual(search.limit, 15)
        self.assertTrue(search.only_private)
        self.assertEqual(search.snippet, 120)

        post = self.parser.parse_args(["post", "https://t.me/c/123/4", "--album"])
        self.assertEqual(post.command, "post")
        self.assertTrue(post.album)

        history = self.parser.parse_args(
            [
                "history",
                "@chan",
                "--limit",
                "25",
                "--search",
                "foo",
                "--after",
                "2026-01-01",
                "--before",
                "2026-01-02",
            ]
        )
        self.assertEqual(history.command, "history")
        self.assertEqual(history.limit, 25)
        self.assertEqual(history.search, "foo")
        self.assertEqual(history.after, datetime(2026, 1, 1, tzinfo=timezone.utc))
        self.assertEqual(history.before, datetime(2026, 1, 2, tzinfo=timezone.utc))

    def test_chat_actions_and_drafts_commands(self) -> None:
        fwd = self.parser.parse_args(
            [
                "forward",
                "@src",
                "@dst",
                "--message-ids",
                "10,20,10",
                "--silent",
                "--drop-author",
                "--drop-media-captions",
                "--noforwards",
                "--execute",
            ]
        )
        self.assertEqual(fwd.command, "forward")
        self.assertEqual(fwd.message_ids, [10, 20])
        self.assertTrue(fwd.silent)
        self.assertTrue(fwd.drop_author)
        self.assertTrue(fwd.drop_media_captions)
        self.assertTrue(fwd.noforwards)
        self.assertTrue(fwd.execute)

        dele = self.parser.parse_args(
            ["delete", "@chat", "--message-ids", "5,6", "--no-revoke"]
        )
        self.assertEqual(dele.command, "delete")
        self.assertEqual(dele.message_ids, [5, 6])
        self.assertFalse(dele.revoke)
        self.assertFalse(dele.execute)

        pin = self.parser.parse_args(
            ["pin", "@chat", "--message-id", "7", "--unpin", "--notify", "--pm-oneside"]
        )
        self.assertEqual(pin.command, "pin")
        self.assertEqual(pin.message_id, 7)
        self.assertTrue(pin.unpin)
        self.assertTrue(pin.notify)
        self.assertTrue(pin.pm_oneside)

        mr = self.parser.parse_args(
            ["mark-read", "@chat", "--max-id", "99", "--clear-mentions", "--clear-reactions"]
        )
        self.assertEqual(mr.command, "mark-read")
        self.assertEqual(mr.max_id, 99)
        self.assertTrue(mr.clear_mentions)
        self.assertTrue(mr.clear_reactions)

        drafts = self.parser.parse_args(["drafts"])
        self.assertEqual(drafts.command, "drafts")

        ds = self.parser.parse_args(
            ["draft-save", "@chat", "--text", "hi", "--reply-to", "3", "--no-webpage"]
        )
        self.assertEqual(ds.command, "draft-save")
        self.assertEqual(ds.text, "hi")
        self.assertEqual(ds.reply_to, 3)
        self.assertTrue(ds.no_webpage)

    def test_reactions_polls_and_webapp_commands(self) -> None:
        react = self.parser.parse_args(
            ["react", "@chat", "--message-id", "4", "--emoji", "🔥", "--big", "--execute"]
        )
        self.assertEqual((react.command, react.message_id, react.emoji, react.big, react.execute), ("react", 4, "🔥", True, True))

        rlist = self.parser.parse_args(
            ["reactions", "@chat", "--message-id", "4", "--emoji", "👍", "--limit", "15"]
        )
        self.assertEqual((rlist.command, rlist.message_id, rlist.emoji, rlist.limit), ("reactions", 4, "👍", 15))

        pc = self.parser.parse_args(
            [
                "poll-create",
                "@chat",
                "--question",
                "Q?",
                "--option",
                "A",
                "--option",
                "B",
                "--quiz",
                "--correct-option",
                "1",
                "--public-voters",
                "--silent",
            ]
        )
        self.assertEqual((pc.command, pc.question, pc.options, pc.quiz, pc.correct_option), ("poll-create", "Q?", ["A", "B"], True, 1))

        pv = self.parser.parse_args(
            ["poll-vote", "@chat", "--message-id", "8", "--option-index", "0", "--option-text", "A"]
        )
        self.assertEqual((pv.command, pv.option_indices, pv.option_texts), ("poll-vote", [0], ["A"]))

        pr = self.parser.parse_args(["poll-results", "@chat", "--message-id", "8"])
        self.assertEqual((pr.command, pr.message_id), ("poll-results", 8))

        wa = self.parser.parse_args(
            [
                "open-webapp",
                "--mode",
                "app",
                "--bot",
                "@mybot",
                "--peer",
                "@chat",
                "--short-name",
                "mini",
                "--start-param",
                "ref",
                "--platform",
                "macos",
                "--compact",
                "--execute",
            ]
        )
        self.assertEqual(
            (wa.command, wa.mode, wa.bot, wa.peer, wa.short_name, wa.start_param, wa.platform, wa.compact, wa.execute),
            ("open-webapp", "app", "@mybot", "@chat", "mini", "ref", "macos", True, True),
        )


if __name__ == "__main__":
    unittest.main()
