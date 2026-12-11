"""File versions for polling owner-managed configuration."""
from __future__ import annotations

import os
from pathlib import Path

FileVersion = tuple[int, int, int, int, int]


def _version(stat: os.stat_result) -> FileVersion:
    return stat.st_dev, stat.st_ino, stat.st_ctime_ns, stat.st_mtime_ns, stat.st_size


def file_version(path: Path) -> FileVersion | None:
    try:
        return _version(path.stat())
    except OSError:
        return None


def read_versioned_text(path: Path) -> tuple[str, FileVersion]:
    with path.open(encoding="utf-8") as handle:
        # Stat the open file before reading: a concurrent replacement or edit
        # must not label these bytes with the newer file's version.
        version = _version(os.fstat(handle.fileno()))
        return handle.read(), version
