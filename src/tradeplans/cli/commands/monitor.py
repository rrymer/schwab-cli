"""monitor command handlers."""
from __future__ import annotations

import argparse
from tradeplans import conf
from tradeplans.cli.errors import CommandError


def plan_task(args: argparse.Namespace):
    if args.command == "monitor" and args.monitor_command == "plan":
        import json
        from tradeplans.cli.tasks import Task
        from tradeplans.strategy import get_loader
        from tradeplans.monitoring.strategy import observe_step, schwab_snapshot

        if not 0.1 <= args.interval <= 3600:
            raise CommandError("--interval must be between 0.1 and 3600 seconds")
        plan = get_loader(args.plan).load()
        def update() -> bool:
            context = schwab_snapshot(plan)
            observation = observe_step(plan, context, step_name=args.step)
            print(json.dumps({
                "plan": observation.plan_id, "step": observation.step,
                "triggered": observation.triggered, "action": observation.action,
                "next_step": observation.next_step,
            }), flush=True)
            return args.once

        return Task(update, args.interval)

     raise CommandError("Unknown plan command")


def run(args: argparse.Namespace) -> int:
    if args.command == "monitor" and args.monitor_command == "plan":
        from tradeplans.cli.tasks import TaskGroup
        TaskGroup([plan_task(args)]).run()
        return 0
    if args.command == "monitor" and args.monitor_command == "alert":
        from tradeplans.monitoring.alerts import alert

        alert(
            symbol=args.symbol, position_id=args.position_id,
            metric=args.metric, above=args.above, below=args.below,
            interval=args.interval, once=args.once, exit_on_trigger=True,
            stdout=args.stdout, notify=args.notify, gmail_notify=args.gmail_notify,
        )
        return 0
    raise CommandError("Unknown command")
