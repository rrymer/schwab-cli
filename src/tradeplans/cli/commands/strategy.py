"""Strategy authoring commands."""
import argparse

from tradeplans.cli.errors import CommandError
from tradeplans.strategy.scaffold import initialize_strategy


def run(args: argparse.Namespace) -> int:
    if args.strategy_command == "init":
        target = initialize_strategy(args.path)
        print(f"Created strategy definition: {target}")
        print("Edit the example values before use. No strategy instance activated.")
        return 0
    raise CommandError("Unknown strategy command")
