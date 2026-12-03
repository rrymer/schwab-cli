"""Application entry point for both TradePlans and the legacy schwab executable."""

from __future__ import annotations

from collections.abc import Sequence


def main(argv: Sequence[str] | None = None) -> int:
    """Preserve the existing CLI while the execution runner is developed."""
    from tradeplans.cli.dispatcher import main as cli_main

    return cli_main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
