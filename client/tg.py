#!/usr/bin/env python3
"""Thin Telegram client CLI launcher."""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC_ROOT = next(
    (
        parent / "src"
        for parent in (HERE, *HERE.parents[:3])
        if (parent / "src" / "telegram_user_mcp" / "__init__.py").is_file()
    ),
    None,
)
if SRC_ROOT is None:
    print(
        json.dumps(
            {
                "error": "InstallError",
                "detail": f"Cannot locate src/telegram_user_mcp relative to {HERE}",
            }
        )
    )
    sys.exit(1)

if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from telegram_user_mcp.client_main import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(launcher_dir=HERE))
