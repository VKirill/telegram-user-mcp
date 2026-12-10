#!/usr/bin/env python3
"""Thin stdio MCP server launcher."""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = str(HERE / "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from telegram_user_mcp.server_app import main_stdio  # noqa: E402

if __name__ == "__main__":
    main_stdio(launcher_dir=HERE)
