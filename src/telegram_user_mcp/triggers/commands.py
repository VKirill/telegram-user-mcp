"""CLI entry point for incoming-message triggers."""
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
from .services import fire, load_rules, matching, run_listener

log = logging.getLogger("tg-triggers")


def main(
    argv: Sequence[str] | None = None,
    launcher_dir: str | Path | None = None,
) -> int:
    """Parse trigger CLI arguments and run either --simulate or the live listener."""
    ap = argparse.ArgumentParser(description="Telegram incoming-message triggers")
    ap.add_argument(
        "--simulate",
        nargs=2,
        metavar=("SENDER_ID", "TEXT"),
        help="match a private message from SENDER_ID with TEXT, without Telegram",
    )
    ap.add_argument(
        "--fire",
        action="store_true",
        help="with --simulate: also run the matched actions",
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
    rules = load_rules(paths.rules_file)

    if args.simulate:
        sender = int(args.simulate[0])
        hits = list(matching(rules, sender, sender, True, args.simulate[1]))
        print(json.dumps({"matched": [r.name for r in hits]}))
        if args.fire:

            async def run_all() -> None:
                await asyncio.gather(
                    *(fire(r, paths.action_timeout, sender, sender, 0) for r in hits)
                )

            asyncio.run(run_all())
        return 0

    try:
        return asyncio.run(run_listener(paths, rules))
    except UserError as exc:
        log.error("account %s is not logged in: %s", paths.account, exc)
        return 1
