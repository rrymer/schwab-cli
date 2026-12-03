"""Dispatch CLI commands to their handlers."""
from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from tradeplans import conf
from .errors import CommandError
from .parser import build_parser
from .commands import init
from .commands import database
from .commands import auth
from .commands import positions
from .commands import monitor
from .commands import analytics
from .commands import options
from .commands import strategy

_HANDLERS = {
    "init": init.run,
    "db": database.run,
    "auth": auth.run,
    "positions": positions.run,
    "monitor": monitor.run,
    "analytics": analytics.run,
    "options": options.run,
    "strategy": strategy.run,
}


def dispatch(args: argparse.Namespace) -> int:
    handler = _HANDLERS.get(args.command)
    if handler is None:
        raise CommandError("Unknown command")
    return handler(args)


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    from tradeplans.brokers.schwab.api import SchwabAPIError
    from tradeplans.brokers.schwab.auth import AuthError
    from tradeplans.integrations.provider import EmailDeliveryError
    from tradeplans.store.database import DatabaseError
    from sqlite3 import Error as SQLiteError
    try:
        if args.command not in ("init", "strategy"):
            conf.ensure_config_file()
        return dispatch(args)
    except (CommandError, ValueError, OSError, SchwabAPIError, AuthError, EmailDeliveryError, DatabaseError, SQLiteError) as exc:
        print(f"{parser.prog}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
