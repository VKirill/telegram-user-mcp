"""Centralized logging configuration writing to stderr."""
from __future__ import annotations

import logging
import os
import sys
from typing import IO, Mapping

_PACKAGE_LOGGER_NAME = "telegram_user_mcp"
_VALID_LEVELS = ("CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG")


def _resolve_level(name: str) -> int | None:
    upper = name.strip().upper()
    if upper not in _VALID_LEVELS:
        return None
    return getattr(logging, upper)


def configure_logging(
    default_level: str = "WARNING",
    stream: IO[str] | None = None,
    environ: Mapping[str, str] | None = None,
) -> logging.Logger:
    """Configure the package logger on stderr without duplicating handlers."""
    env = os.environ if environ is None else environ
    target_stream = sys.stderr if stream is None else stream

    fallback_level = _resolve_level(default_level)
    if fallback_level is None:
        fallback_level = logging.WARNING

    raw_env_level = env.get("TG_LOG_LEVEL")
    invalid_env_level = False
    if raw_env_level is not None and raw_env_level.strip() != "":
        resolved = _resolve_level(raw_env_level)
        if resolved is None:
            level = fallback_level
            invalid_env_level = True
        else:
            level = resolved
    else:
        level = fallback_level

    logger = logging.getLogger(_PACKAGE_LOGGER_NAME)
    logger.setLevel(level)
    logger.propagate = False

    for existing in list(logger.handlers):
        logger.removeHandler(existing)

    handler = logging.StreamHandler(target_stream)
    handler.setLevel(level)
    handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    logger.addHandler(handler)

    logging.getLogger("telethon").setLevel(logging.WARNING)

    if invalid_env_level:
        logger.warning("invalid TG_LOG_LEVEL")

    return logger


def get_logger(name: str) -> logging.Logger:
    """Return a logger by name."""
    return logging.getLogger(name)
