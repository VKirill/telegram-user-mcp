import json
import os
import tempfile
import unittest

TMP = tempfile.mkdtemp()
os.environ.setdefault("TG_OUTBOX", os.path.join(TMP, "outbox"))
os.environ["TG_MCP_PUBLIC_URL"] = "http://server:12020"

import tg_mcp  # noqa: E402

tg_mcp.FILES_URL = "http://server:12020/files"


def argv(name, **args):
    return tg_mcp.BY_NAME[name]["argv"](args)


class Tools(unittest.TestCase):
    def test_tool_names(self):
        names = {t["name"] for t in tg_mcp.tool_list()}
        self.assertEqual(names, {"telegram_status", "telegram_dialogs", "telegram_search", "telegram_history",
                                 "telegram_info", "telegram_download", "telegram_post", "telegram_send_file",
                                 "telegram_export", "telegram_export_status", "telegram_export_cancel",
                                 "telegram_scheduled", "telegram_unschedule", "telegram_transcribe",
                                 "telegram_rich_send", "telegram_rich_edit", "telegram_edit",
                                 "telegram_click"})

    def test_click_argv(self):
        self.assertEqual(argv("telegram_click", target="@bot", message_id=9, text="➕ Канал"),
                         ["click", "@bot", "--message-id", "9", "--text", "➕ Канал"])
        self.assertEqual(argv("telegram_click", target="@bot", message_id=9, position=[1, 0], share="@ch",
                              wait=3, execute=True),
                         ["click", "@bot", "--message-id", "9", "--position", "1,0", "--share", "@ch",
                          "--wait", "3.0", "--execute"])
        for bad in ({"target": "@bot", "message_id": 9},
                    {"target": "@bot", "message_id": 9, "text": "a", "position": [0, 0]}):
            self.assertTrue(tg_mcp.call_tool("telegram_click", bad).startswith("Error: Pass exactly one"))

    def test_rich_tools_pass_body_on_stdin(self):
        send = tg_mcp.BY_NAME["telegram_rich_send"]
        a = dict(target="me", markdown="# Hi\n\n| a | b |", reply_to=7, silent=True, execute=True)
        self.assertEqual(send["argv"](a), ["rich-send", "me", "--markdown-stdin", "--reply-to", "7",
                                           "--silent", "--execute"])
        self.assertEqual(send["stdin"](a), "# Hi\n\n| a | b |")
        edit = tg_mcp.BY_NAME["telegram_rich_edit"]
        b = dict(target="@x", html="<h1>Hi</h1>", message_id=5)
        self.assertEqual(edit["argv"](b), ["rich-edit", "@x", "--html-stdin", "--message-id", "5"])
        self.assertEqual(edit["stdin"](b), "<h1>Hi</h1>")
        for bad in ({"target": "me"}, {"target": "me", "markdown": "a", "html": "b"}):
            self.assertTrue(tg_mcp.call_tool("telegram_rich_send", bad).startswith("Error: Pass exactly one"))

    def test_initialize_has_instructions(self):
        r = tg_mcp.handle({"method": "initialize", "id": 1})["result"]
        self.assertIn("telegram_rich_send", r["instructions"])
        self.assertEqual(r["serverInfo"]["version"], tg_mcp.VERSION)

    def test_history_passes_period_and_search(self):
        self.assertEqual(argv("telegram_history", target="@x", limit=5, search="договор",
                              after="2026-08-01T00:00:00+03:00", before="2026-09-01"),
                         ["history", "@x", "--limit", "5", "--search", "договор",
                          "--after", "2026-08-01T00:00:00+03:00", "--before", "2026-09-01"])
        self.assertEqual(argv("telegram_history", target="@x"), ["history", "@x", "--limit", "100"])

    def test_download_uses_output_inside_outbox(self):
        a = argv("telegram_download", target="https://t.me/x/5", album=True)
        self.assertEqual(a[:3], ["download", "https://t.me/x/5", "--output"])
        self.assertTrue(a[3].startswith(os.path.join(tg_mcp.OUTBOX, "downloads") + os.sep))
        self.assertIn("--album", a)
        self.assertNotIn("--dest", a)
        self.assertNotEqual(a[3], argv("telegram_download", target="@x")[3])

    def test_post_maps_to_send(self):
        self.assertEqual(argv("telegram_post", target="me", text="hi"), ["send", "me", "--text", "hi"])
        self.assertEqual(argv("telegram_post", target="me", text="hi", execute=True)[-1], "--execute")

    def test_send_file_argv(self):
        self.assertEqual(argv("telegram_send_file", target="@v", files=["a.mp4", "b.mp4"], caption="c",
                              delete_after=True, execute=True),
                         ["send", "@v", "--file", "a.mp4", "--file", "b.mp4", "--text", "c",
                          "--delete-after", "--execute"])

    def test_schedule_protect_options(self):
        self.assertEqual(argv("telegram_send_file", target="@v", files=["a.mp4"], at="online", protect=True),
                         ["send", "@v", "--file", "a.mp4", "--at", "online", "--protect"])
        self.assertEqual(argv("telegram_post", target="me", text="t", at="+1d", repeat="weekly", execute=True),
                         ["send", "me", "--text", "t", "--at", "+1d", "--repeat", "weekly", "--execute"])

    def test_scheduled_tools(self):
        self.assertEqual(argv("telegram_scheduled", target="me"), ["scheduled", "me"])
        self.assertEqual(argv("telegram_unschedule", target="me", ids=[5, "6"], send_now=True),
                         ["unschedule", "me", "--id", "5", "--id", "6", "--send-now"])
        self.assertEqual(argv("telegram_transcribe", target="@v", message_id=12),
                         ["transcribe", "@v", "--message-id", "12"])

    def test_download_urls_only_inside_outbox(self):
        inside = os.path.join(tg_mcp.OUTBOX, "downloads", "j", "d", "media.mp4")
        os.makedirs(os.path.dirname(inside))
        text = "\n".join([json.dumps({"id": 1, "downloaded_to": inside}),
                          json.dumps({"id": 2, "downloaded_to": "/etc/passwd"}),
                          "not json"])
        out = tg_mcp.with_download_urls(text).splitlines()
        self.assertEqual(json.loads(out[0])["download_url"], "http://server:12020/files/downloads/j/d/media.mp4")
        self.assertNotIn("download_url", json.loads(out[1]))
        self.assertEqual(out[2], "not json")

    def test_missing_param_and_unknown_tool(self):
        self.assertIn("Missing required", tg_mcp.call_tool("telegram_info", {}))
        self.assertIsNone(tg_mcp.call_tool("nope", {}))
        r = tg_mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "nope"}})
        self.assertEqual(r["error"]["code"], -32601)

    def test_notifications_get_no_reply(self):
        self.assertIsNone(tg_mcp.handle({"method": "notifications/initialized"}))
        self.assertIsNone(tg_mcp.handle({"method": "notifications/cancelled"}))


class ClientEnv(unittest.TestCase):
    def test_shared_client_gets_account_private_dir_and_outbox(self):
        env = tg_mcp.client_env()
        self.assertEqual(env["TG_OUTBOX"], os.environ.get("TG_OUTBOX", tg_mcp.OUTBOX))
        if tg_mcp.SCRIPT.endswith(os.path.join("client", "tg.py")):
            self.assertTrue(env["TG_PRIVATE_DIR"].endswith(os.path.join("accounts", tg_mcp.ACCOUNT, "private")))


if __name__ == "__main__":
    unittest.main()


class LocalMode(unittest.TestCase):
    def test_stdio_switches_files_to_local_paths(self):
        import copy
        saved = {n: copy.deepcopy(t["description"]) for n, t in tg_mcp.BY_NAME.items()}
        try:
            tg_mcp.use_local_files()
            self.assertTrue(os.path.isdir(tg_mcp.OUTBOX))
            send = tg_mcp.BY_NAME["telegram_send_file"]["description"]
            self.assertIn("copy the file into the outbox folder " + tg_mcp.OUTBOX, send)
            self.assertNotIn("curl", send + tg_mcp.BY_NAME["telegram_download"]["description"])
            self.assertIn("Files (local install)", tg_mcp.handle({"method": "initialize", "id": 1})["result"]["instructions"])
            line = json.dumps({"downloaded_to": os.path.join(tg_mcp.OUTBOX, "a.jpg")})
            self.assertEqual(tg_mcp.with_download_urls(line), line)
        finally:
            tg_mcp.LOCAL = False
            tg_mcp.INSTRUCTIONS = tg_mcp.INSTRUCTIONS_HTTP
            for n, d in saved.items():
                tg_mcp.BY_NAME[n]["description"] = d
