"""Dispatch CLI commands to their handlers."""
from __future__ import annotations

import argparse
import sys
from .tasks import TaskGroup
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


def build_task(args: argparse.Namespace):
    """Convert supported monitoring commands to finite cooperative tasks."""
    if args.command == "strategy" and args.strategy_command == "run":
        return strategy.run_task(args)
    if args.command == "monitor" and args.monitor_command == "plan":
        return monitor.plan_task(args)
    if args.command == "monitor" and args.monitor_command == "alert":
        from tradeplans.monitoring.alerts import alert_task
        return alert_task(symbol=args.symbol, position_id=args.position_id,
                          metric=args.metric, above=args.above, below=args.below,
                          interval=args.interval, once=args.once, exit_on_trigger=True,
                          stdout=args.stdout, notify=args.notify, gmail_notify=args.gmail_notify)
    if args.command == "positions" and args.positions_command == "monitor":
        from tradeplans.monitoring.positions import position_task
        return position_task(position_id=args.position_id, interval=args.interval,
                             once=args.once, include_ids=args.include_ids,
                             in_place=args.in_place, show_technicals=args.technicals)
    return None


def _is_task(args):
    return (args.command == "monitor"
            or (args.command == "positions" and args.positions_command == "monitor")
            or (args.command == "strategy" and args.strategy_command == "run"))


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    tokens = list(sys.argv[1:] if argv is None else argv)
    grouped = bool(tokens and tokens[0] == "group")
    if grouped:
        if tokens[1:] in (["--help"], ["-h"]):
            print("usage: tradeplans group COMMAND [ARGS] --next COMMAND [ARGS] ...")
            print("Only monitoring and diagnostic strategy run commands are supported in a group.")
            return 0
        segments = [[]]
        for token in tokens[1:]:
            if token == "--next":
                segments.append([])
            else:
                segments[-1].append(token)
        if any(not segment for segment in segments):
            parser.error("group requires nonempty commands separated by --next")
        commands = [parser.parse_args(segment) for segment in segments]
        if not all(_is_task(command) for command in commands):
            parser.error("group accepts monitoring and diagnostic strategy run commands only")
        if len(commands) > 1 and any(getattr(command, "in_place", False) for command in commands):
            parser.error("--in-place cannot share a terminal with other group tasks")
    else:
        commands = [parser.parse_args(tokens)]
    args = commands[0]
    from tradeplans.brokers.schwab.api import SchwabAPIError
    from tradeplans.brokers.schwab.auth import AuthError
    from tradeplans.integrations.provider import EmailDeliveryError
    from tradeplans.store.database import DatabaseError
    from sqlite3 import Error as SQLiteError
    try:
        if any(command.command == "strategy" and command.strategy_command == "run"
               and command.submit for command in commands):
            raise CommandError("Live strategy execution is not enabled")
        if args.command not in ("init", "strategy") or _is_task(args):
            conf.ensure_config_file()
        if grouped or _is_task(args):
            TaskGroup(build_task(command) for command in commands).run()
            return 0
        return dispatch(args)
    except KeyboardInterrupt:
        if grouped or _is_task(args):
            print("\nMonitoring stopped.")
            return 0
        raise
    except (CommandError, ValueError, OSError, SchwabAPIError, AuthError, EmailDeliveryError, DatabaseError, SQLiteError) as exc:
        print(f"{parser.prog}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
