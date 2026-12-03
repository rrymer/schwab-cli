"""monitor command handlers."""
from __future__ import annotations

import argparse
from tradeplans import conf
from tradeplans.cli.errors import CommandError


def run(args: argparse.Namespace) -> int:
    if args.command == "monitor" and args.monitor_command == "plan":
        import json
        import time
        from tradeplans.strategy import get_loader
        from tradeplans.monitoring.strategy import observe_step, schwab_snapshot

        if not 0.1 <= args.interval <= 3600:
            raise CommandError("--interval must be between 0.1 and 3600 seconds")
        plan = get_loader(args.plan).load()
        while True:
            context = schwab_snapshot(plan)
            observation = observe_step(plan, context, step_name=args.step)
            print(json.dumps({
                "plan": observation.plan_id, "step": observation.step,
                "triggered": observation.triggered, "action": observation.action,
                "next_step": observation.next_step,
            }), flush=True)
            if args.once:
                return 0
            time.sleep(args.interval)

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
