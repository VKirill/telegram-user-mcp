"""Background export job handling in tg_mcp, with a fake client script instead of Telegram."""
import json
import os
import sys
import tempfile
import textwrap
import time
import unittest

TMP = tempfile.mkdtemp()
os.environ.setdefault("TG_OUTBOX", os.path.join(TMP, "outbox"))

import tg_mcp  # noqa: E402

FAKE_OK = textwrap.dedent('''
    import json, os, sys
    job = sys.argv[sys.argv.index("--job-dir") + 1]
    open(os.path.join(job, "result.json"), "w").write('{"messages": []}')
    json.dump({"job": os.path.basename(job), "status": "done", "pid": os.getpid(), "messages": 3,
               "result": "result.json", "archive": "export.zip", "argv": sys.argv[1:]},
              open(os.path.join(job, "progress.json"), "w"))
''')
FAKE_FAIL = 'import sys; print("{\\"error\\": \\"UserError\\", \\"detail\\": \\"No such chat\\"}"); sys.exit(1)'


class ExportJobs(unittest.TestCase):
    def setUp(self):
        self.saved = tg_mcp.SCRIPT, tg_mcp.PYTHON
        tg_mcp.PYTHON = sys.executable

    def tearDown(self):
        tg_mcp.SCRIPT, tg_mcp.PYTHON = self.saved

    def fake(self, code):
        path = os.path.join(TMP, f"fake_{time.time_ns()}.py")
        with open(path, "w") as f:
            f.write(code)
        tg_mcp.SCRIPT = path

    def test_start_then_status_gives_urls(self):
        self.fake(FAKE_OK)
        started = json.loads(tg_mcp.call_tool("telegram_export", {"target": "@chat", "media": "photo,video",
                                                                  "max_file_mb": 50, "after": "2026-01-01"}))
        job = started["job"]
        self.assertRegex(job, tg_mcp.JOB_RE.pattern)
        for _ in range(20):
            state = json.loads(tg_mcp.call_tool("telegram_export_status", {"job": job}))
            if state["status"] == "done":
                break
            time.sleep(0.1)
        self.assertEqual(state["status"], "done")
        self.assertNotIn("pid", state)
        self.assertTrue(state["archive_url"].endswith(f"/files/exports/{job}/export.zip"))
        self.assertTrue(state["result_url"].endswith(f"/files/exports/{job}/result.json"))
        self.assertEqual(state["argv"][:2], ["export", "@chat"])
        self.assertIn("--max-file-mb", state["argv"])
        listing = json.loads(tg_mcp.call_tool("telegram_export_status", {}))
        self.assertIn(job, [j["job"] for j in listing["jobs"]])

    def test_quick_failure_is_reported(self):
        self.fake(FAKE_FAIL)
        res = json.loads(tg_mcp.call_tool("telegram_export", {"target": "@nope"}))
        self.assertEqual(res["status"], "failed")
        self.assertIn("No such chat", res["error"])

    def test_dead_running_job_is_interrupted(self):
        job = "20260101-000000-abcdef"
        d = os.path.join(tg_mcp.EXPORTS_DIR, job)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "progress.json"), "w") as f:
            json.dump({"job": job, "status": "running", "pid": 2 ** 22 + 12345}, f)
        state = json.loads(tg_mcp.call_tool("telegram_export_status", {"job": job}))
        self.assertEqual(state["status"], "interrupted")

    def test_bad_job_ids(self):
        for job in ("../../etc", "x", "", None):
            with self.subTest(job=job):
                self.assertIn("error", json.loads(tg_mcp.call_tool("telegram_export_cancel", {"job": job})))
                if job:
                    self.assertIn("error", json.loads(tg_mcp.call_tool("telegram_export_status", {"job": job})))

    def test_missing_target(self):
        self.assertIn("Missing required", tg_mcp.call_tool("telegram_export", {}))


if __name__ == "__main__":
    unittest.main()
