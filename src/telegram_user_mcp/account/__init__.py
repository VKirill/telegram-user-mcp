"""Account feature module public API."""
from __future__ import annotations

from typing import Any

__all__ = [
    "api_credentials",
    "credentials_from_file",
    "load_credentials",
    "require_api_credentials",
]

_EXPORTS = set(__all__)


def __getattr__(name: str) -> Any:
    if name in _EXPORTS:
        from . import services

        return getattr(services, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
