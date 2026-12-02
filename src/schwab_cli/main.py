"""Application entry point and future synchronous strategy-runner host.

The installed `schwab` command continues to delegate to the existing CLI.
The execution loop is deliberately not wired to live trading until the
StrategyRunner and journal contracts are implemented.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Protocol


class TickRunner(Protocol):
    """Minimal interface for the future sequential strategy runner."""

    def tick(self) -> None: ...


def run_loop(runner: TickRunner, *, should_stop: Callable[[], bool]) -> None:
    """Run finite ticks sequentially; the caller owns polling and shutdown.

    Holding `runner` for the duration of the call keeps its in-memory state
    alive. No background tasks, message queues or broker calls are started here.
    """
    while not should_stop():
        runner.tick()


def main(argv: Sequence[str] | None = None) -> int:
    """Preserve the existing CLI while the execution runner is developed."""
    from .cli import main as cli_main

    return cli_main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
