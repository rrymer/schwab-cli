"""First-class terminal account dashboard."""
import argparse

from tradeplans.cli.tasks import Task, TaskGroup
from tradeplans.monitoring.positions import position_task


def build_task(args: argparse.Namespace) -> Task:
    return position_task(interval=args.interval, once=args.once,
                         include_ids=args.include_ids, in_place=args.in_place,
                         show_technicals=args.technicals)


def companion_task(*, interval: float, once: bool = False) -> Task:
    # Preserve strategy logs: never clear the shared terminal.
    return position_task(interval=interval, once=once, in_place=False)


def run(args: argparse.Namespace) -> int:
    TaskGroup([build_task(args)]).run()
    return 0
