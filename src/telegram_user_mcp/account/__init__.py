"""Account feature module public API."""
from __future__ import annotations

import importlib
from typing import Any

_EXPORTS: dict[str, tuple[str, str]] = {
    "AccountGateway": (".gateway", "AccountGateway"),
    "FoldersService": (".services", "FoldersService"),
    "api_credentials": (".services", "api_credentials"),
    "credentials_from_file": (".services", "credentials_from_file"),
    "load_credentials": (".services", "load_credentials"),
    "require_api_credentials": (".services", "require_api_credentials"),
}

__all__ = sorted(_EXPORTS)


def __getattr__(name: str) -> Any:
    if name not in _EXPORTS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = _EXPORTS[name]
    module = importlib.import_module(module_name, __name__)
    return getattr(module, attr_name)
