"""Application entry point; future command dispatch is not implemented.

The installed `schwab` command continues to delegate to the existing CLI.
The execution loop is deliberately not wired to live trading until the
StrategyRunner and journal contracts are implemented.
"""

from __future__ import annotations

from collections.abc import Sequence


def main(argv: Sequence[str] | None = None) -> int:
    """Preserve the existing CLI while the execution runner is developed."""
    from tradeplans.cli.dispatcher import main as cli_main

    return cli_main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
