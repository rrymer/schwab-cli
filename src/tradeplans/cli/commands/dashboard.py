"""First-class terminal account dashboard."""
import argparse

from tradeplans.cli.tasks import Task, TaskGroup
from tradeplans.monitoring.positions import position_task


def build_task(args: argparse.Namespace) -> Task:
    if getattr(args, "journal", None) is not None:
        from tradeplans.monitoring.simulation import journal_dashboard_task
        if args.include_ids or args.technicals:
            from tradeplans.cli.errors import CommandError
            raise CommandError("Account IDs and technicals are not available in a simulation dashboard")
        return journal_dashboard_task(args.journal, interval=args.interval, once=args.once,
                                      in_place=args.in_place)
    return position_task(interval=args.interval, once=args.once,
                         include_ids=args.include_ids, in_place=args.in_place,
                         show_technicals=args.technicals)


def companion_task(*, interval: float, once: bool = False) -> Task:
    # Preserve strategy logs: never clear the shared terminal.
    return position_task(interval=interval, once=once, in_place=False)


def run(args: argparse.Namespace) -> int:
    TaskGroup([build_task(args)]).run()
    return 0
