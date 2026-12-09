"""CLI argument validators and command dispatch metadata."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

DONE = object()


@dataclass(frozen=True)
class CommandSpec:
    """Declarative specification for a client CLI subcommand."""

    name: str
    flow: str
    run: Callable[..., Any]
    prepare: Callable[..., Any] | None = None
    lock: bool = True
    receive_updates: bool = False


def date_arg(value: str) -> datetime:
    """Parse an ISO date or timestamp into a UTC-aware datetime."""
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return (
            result.replace(tzinfo=timezone.utc)
            if result.tzinfo is None
            else result.astimezone(timezone.utc)
        )
    except ValueError:
        raise argparse.ArgumentTypeError(
            "Use ISO date or timestamp, e.g. 2026-09-01T00:00:00+02:00"
        )


def positive(value: str) -> int:
    """Parse a positive integer (>= 1)."""
    n = int(value)
    if n < 1:
        raise argparse.ArgumentTypeError("Limit must be positive")
    return n


def position_arg(value: str) -> tuple[int, int]:
    """Parse a 'row,column' button position."""
    parts = value.split(",")
    if len(parts) != 2 or not all(p.strip().isdigit() for p in parts):
        raise argparse.ArgumentTypeError("expected row,column, for example 0,1")
    return int(parts[0]), int(parts[1])


def wait_arg(value: str) -> float:
    """Parse a wait duration in seconds between 0 and 30 inclusive."""
    seconds = float(value)
    if not 0 <= seconds <= 30:
        raise argparse.ArgumentTypeError("wait must be between 0 and 30 seconds")
    return seconds
