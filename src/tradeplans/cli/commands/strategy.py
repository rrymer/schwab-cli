"""Strategy authoring and diagnostic execution commands."""
import argparse
import json

from tradeplans.cli.errors import CommandError
from tradeplans.cli.tasks import Task, TaskGroup
from tradeplans.execution.runner import StrategyRunner
from tradeplans.strategy.scaffold import initialize_strategy
from tradeplans.strategy.utils import get_loader


class DiagnosticRunner(StrategyRunner):
    """Execute local control flow; stop rather than invent an order outcome."""

    def process_order(self, action):
        self.suspend(f"Diagnostic mode reached {action.verb} {action.target}")
        raise CommandError(
            f"Diagnostic run stopped at {action.verb} {action.target}; "
            "no order submitted and no step advanced. Live execution is disabled."
        )

    def process_log(self, action):
        print(json.dumps({"mode": "diagnostic", "plan": self.strategy.id,
                          "action": "LOG", "message": action.message}), flush=True)


def run_task(args: argparse.Namespace) -> Task:
    if args.submit:
        raise CommandError("Live strategy execution is not enabled")
    plan = get_loader(args.path).load()
    runner = DiagnosticRunner(plan, poll_seconds=args.interval)
    print(f"Diagnostic strategy run: {plan.id}; no live orders or durable activation. "
          "Position observations are account totals, not strategy ownership.", flush=True)

    def update() -> bool:
        finished = runner.update()
        print(json.dumps({"mode": "diagnostic", "plan": plan.id,
                          "step": runner.active_step_key,
                          "finished": finished}), flush=True)
        return finished or args.once

    return Task(update, args.interval)


def run_group(args: argparse.Namespace, *, primary: Task | None = None) -> None:
    """Dashboard is a companion task, never an independent process lifetime."""
    if args.submit:
        raise CommandError("Live strategy execution is not enabled")
    if args.dashboard:
        from tradeplans.cli.commands.dashboard import companion_task
        companion = companion_task(interval=args.dashboard_interval, once=args.once)
        primary = primary if primary is not None else run_task(args)
        # Initial dashboard snapshot even for --once / terminal plans.
        TaskGroup([companion, primary], until=primary).run()
    else:
        TaskGroup([primary if primary is not None else run_task(args)]).run()


def run(args: argparse.Namespace) -> int:
    if args.strategy_command == "init":
        target = initialize_strategy(args.path)
        print(f"Created strategy definition: {target}")
        print("Edit the example values before use. No strategy instance activated.")
        return 0
    if args.strategy_command == "run":
        run_group(args)
        return 0
    raise CommandError("Unknown strategy command")
