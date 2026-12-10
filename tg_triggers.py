#!/usr/bin/env python3
"""Thin incoming-message triggers launcher."""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = str(HERE / "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from telegram_user_mcp.triggers.commands import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(launcher_dir=HERE))
