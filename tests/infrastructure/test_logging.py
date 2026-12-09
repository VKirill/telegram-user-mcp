import io
import logging
import unittest
from contextlib import redirect_stdout

from telegram_user_mcp.infrastructure.logging import configure_logging, get_logger


class TestLogging(unittest.TestCase):
    def test_configure_logging_writes_to_stderr_not_stdout_and_no_duplicates(self):
        err = io.StringIO()
        out = io.StringIO()
        with redirect_stdout(out):
            logger = configure_logging(default_level="INFO", stream=err, environ={})
            logger.info("hello info")
            logger = configure_logging(default_level="INFO", stream=err, environ={"TG_LOG_LEVEL": "debug"})
            logger.debug("hello debug")

        self.assertEqual(out.getvalue(), "")
        self.assertIn("hello info", err.getvalue())
        self.assertIn("hello debug", err.getvalue())
        self.assertEqual(len(logger.handlers), 1)
        self.assertFalse(logger.propagate)
        self.assertEqual(logging.getLogger("telethon").level, logging.WARNING)

    def test_invalid_tg_log_level_warns_and_falls_back(self):
        err = io.StringIO()
        logger = configure_logging(
            default_level="WARNING",
            stream=err,
            environ={"TG_LOG_LEVEL": "NOT_A_LEVEL"},
        )
        self.assertEqual(logger.level, logging.WARNING)
        self.assertIn("invalid TG_LOG_LEVEL", err.getvalue())

    def test_get_logger_returns_named_logger(self):
        self.assertEqual(get_logger("telegram_user_mcp.test").name, "telegram_user_mcp.test")


if __name__ == "__main__":
    unittest.main()
