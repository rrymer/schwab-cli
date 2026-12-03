"""init command handlers."""
from __future__ import annotations

import argparse
from tradeplans import conf
from tradeplans.cli.errors import CommandError


def run(args: argparse.Namespace) -> int:
    if args.command == "init":
        created = conf.ensure_config_file()
        action = "Created" if created else "Already exists (unchanged)"
        print(f"{action}: {conf.CONFIG_PATH}")
        from tradeplans.store import database

        version = database.initialize()
        print(f"Database initialized: {database.default_db_path()} (schema {version})")
        return 0
    raise CommandError("Unknown command")
