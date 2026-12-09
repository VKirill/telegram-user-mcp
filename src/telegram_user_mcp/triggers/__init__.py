"""Triggers feature module public API."""
from __future__ import annotations

from typing import Any

__all__ = [
    "TriggerRule",
    "load_rules",
    "matching",
]

_EXPORTS = set(__all__)


def __getattr__(name: str) -> Any:
    if name == "TriggerRule":
        from .models import TriggerRule

        return TriggerRule
    if name in ("load_rules", "matching"):
        from . import services

        return getattr(services, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
