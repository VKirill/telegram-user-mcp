"""JSON stdout output helper."""
from __future__ import annotations

import json
from typing import Any


def emit(value: Any) -> None:
    """Print value as a single flushed UTF-8 JSON line to stdout."""
    print(json.dumps(value, ensure_ascii=False, default=str), flush=True)
