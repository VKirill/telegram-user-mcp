"""CLI entry point for incoming-message triggers, webhook dispatch, and scheduled jobs."""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path
from typing import Sequence

from ..infrastructure.config import trigger_paths
from ..infrastructure.errors import UserError
from ..infrastructure.logging import configure_logging
from .models import TriggerEvent, VALID_EVENTS
from .services import (
    RuleEngine,
    load_rules_document,
    load_rules_snapshot,
    run_listener,
    run_schedule_command,
)

log = logging.getLogger("tg-triggers")


def main(
    argv: Sequence[str] | None = None,
    launcher_dir: str | Path | None = None,
) -> int:
    """Parse trigger CLI arguments and run --validate, --simulate, --run-schedule, or the live listener."""
    ap = argparse.ArgumentParser(description="Telegram incoming-message triggers")
    ap.add_argument(
        "--simulate",
        nargs=2,
        metavar=("SENDER_ID", "TEXT"),
        help="match a private event from SENDER_ID with TEXT, without Telegram",
    )
    ap.add_argument(
        "--event",
        default="message",
        choices=sorted(VALID_EVENTS),
        help="event type used with --simulate (default: message)",
    )
    ap.add_argument(
        "--fire",
        action="store_true",
        help="with --simulate: also run the matched actions",
    )
    ap.add_argument(
        "--run-schedule",
        metavar="NAME",
        help="run one named scheduled digest/export job once and exit",
    )
    ap.add_argument(
        "--validate",
        action="store_true",
        help="validate the configured triggers rules file offline and exit",
    )
    args = ap.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        stream=sys.stdout,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    configure_logging()
    logging.getLogger("telethon").setLevel(logging.WARNING)

    paths = trigger_paths(launcher_dir)

    if args.validate:
        try:
            doc = load_rules_document(paths.rules_file)
        except (OSError, json.JSONDecodeError, ValueError, TypeError, KeyError) as exc:
            log.error("invalid rules file %s: %s", paths.rules_file, exc)
            print(json.dumps({"valid": False, "error": str(exc)}), file=sys.stderr)
            return 1
        print(
            json.dumps(
                {
                    "valid": True,
                    "rules": len(doc.rules),
                    "schedules": len(doc.schedules),
                }
            )
        )
        return 0

    doc, version = load_rules_snapshot(paths.rules_file)

    if args.simulate:
        sender = int(args.simulate[0])
        event = TriggerEvent(
            event_type=args.event,
            chat_id=sender,
            sender_id=sender,
            is_private=True,
            text=args.simulate[1],
        )
        engine = RuleEngine(doc, paths)
        hits = engine.match_event(event)
        print(json.dumps({"matched": [r.name for r in hits]}))
        if args.fire and hits:

            async def run_all() -> None:
                await asyncio.gather(*(engine.dispatch_rule(r, event) for r in hits))

            asyncio.run(run_all())
        return 0

    if args.run_schedule:
        try:
            result = asyncio.run(run_schedule_command(paths, doc, args.run_schedule))
        except (UserError, RuntimeError, ValueError, OSError) as exc:
            log.error("schedule %s failed: %s", args.run_schedule, exc)
            print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
            return 1
        print(json.dumps(result, default=str))
        return 0

    try:
        return asyncio.run(run_listener(paths, doc, version))
    except UserError as exc:
        log.error("account %s is not logged in: %s", paths.account, exc)
        return 1
