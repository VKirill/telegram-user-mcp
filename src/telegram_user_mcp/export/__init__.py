"""Export feature package with lazy public API."""
from __future__ import annotations

import importlib
from typing import Any

_EXPORTS: dict[str, tuple[str, str]] = {
    "EXPORT_FORMAT": (".models", "EXPORT_FORMAT"),
    "new_job_id": (".models", "new_job_id"),
    "media_filter": (".models", "media_filter"),
    "ExportJob": (".services", "ExportJob"),
    "run_incremental_export": (".services", "run_incremental_export"),
}

__all__ = sorted(_EXPORTS)


def __getattr__(name: str) -> Any:
    if name not in _EXPORTS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = _EXPORTS[name]
    module = importlib.import_module(module_name, __name__)
    return getattr(module, attr_name)
