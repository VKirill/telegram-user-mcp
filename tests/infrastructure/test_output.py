import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from telegram_user_mcp.infrastructure.output import emit


class TestOutput(unittest.TestCase):
    def test_emit_preserves_utf8_and_stringifies_unknown_types(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            emit({"text": "Привет", "path": Path("/tmp/a.txt")})
        line = buf.getvalue().strip()
        self.assertIn("Привет", line)
        parsed = json.loads(line)
        self.assertEqual(parsed, {"text": "Привет", "path": "/tmp/a.txt"})


if __name__ == "__main__":
    unittest.main()
