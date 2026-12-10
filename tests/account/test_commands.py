"""Unit tests for account CLI subcommand registration."""
from __future__ import annotations

import unittest

from telegram_user_mcp.client_main import build_parser


class AccountCommandsTests(unittest.TestCase):
    def test_custom_flow_commands_registered(self) -> None:
        parser = build_parser()
        for cmd in ("status", "login-start", "login-code", "login-password", "login"):
            args = parser.parse_args([cmd])
            self.assertEqual(args.command, cmd)
            self.assertEqual(args.command_spec.flow, "custom")

    def test_authorized_flow_commands_registered(self) -> None:
        parser = build_parser()
        dialogs_args = parser.parse_args(["dialogs", "--limit", "15"])
        self.assertEqual(dialogs_args.command_spec.flow, "authorized")
        self.assertEqual(dialogs_args.limit, 15)

        info_args = parser.parse_args(["info", "@durov"])
        self.assertEqual(info_args.command_spec.flow, "authorized")
        self.assertEqual(info_args.target, "@durov")

        folders_args = parser.parse_args(["folders"])
        self.assertEqual(folders_args.command_spec.flow, "authorized")
        self.assertEqual(folders_args.command, "folders")

        topics_args = parser.parse_args(["topics", "@myforum", "--query", "bugs", "--limit", "25"])
        self.assertEqual(topics_args.command_spec.flow, "authorized")
        self.assertEqual(topics_args.target, "@myforum")
        self.assertEqual(topics_args.query, "bugs")
        self.assertEqual(topics_args.limit, 25)

        topics_default_args = parser.parse_args(["topics", "@myforum"])
        self.assertIsNone(topics_default_args.query)
        self.assertEqual(topics_default_args.limit, 50)
