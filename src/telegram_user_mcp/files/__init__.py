"""Files feature package with lazy public API."""
from __future__ import annotations

import importlib
from typing import Any

_EXPORTS: dict[str, tuple[str, str]] = {
    "MAX_FILE_BYTES": (".models", "MAX_FILE_BYTES"),
    "safe_name": (".models", "safe_name"),
    "rich_media": (".gateway", "rich_media"),
    "media_ext": (".gateway", "media_ext"),
    "FilesGateway": (".gateway", "FilesGateway"),
    "validate_send": (".services", "validate_send"),
}

__all__ = sorted(_EXPORTS)


def __getattr__(name: str) -> Any:
    if name not in _EXPORTS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = _EXPORTS[name]
    module = importlib.import_module(module_name, __name__)
    return getattr(module, attr_name)
