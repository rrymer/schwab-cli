"""auth command handlers."""
from __future__ import annotations

import argparse
from tradeplans import conf
from tradeplans.cli.errors import CommandError


def run(args: argparse.Namespace) -> int:
    if args.command == "auth":
        if args.auth_command == "login":
            from tradeplans.brokers.schwab.auth import login
            login()
            print("Schwab authorization successful.")
            return 0

        if args.auth_command == "status":
            from tradeplans.brokers.schwab.auth import status
            for key, value in status().items():
                print(f"{key}: {value}")
            return 0

        if args.auth_command == "refresh":
            from tradeplans.brokers.schwab.auth import refresh_access_token, status

            refresh_access_token()
            remaining = status()["access_token_seconds_remaining"]

            print("Schwab access token refreshed successfully.")
            print(f"Expires in: {remaining} seconds")
            return 0
    raise CommandError("Unknown command")
