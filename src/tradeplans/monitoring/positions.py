"""Read-only terminal dashboard for Schwab positions."""
from __future__ import annotations

import sys
import time

from tradeplans import conf
from tradeplans.brokers.schwab.api import get_positions
from tradeplans.analytics.technicals import technicals_for_positions
from tradeplans.portfolio.positions import render_positions
from tradeplans.brokers.schwab.quotes import prices_for_positions
from tradeplans.store.positions import PositionStore


def position_task(
    *, position_id: str | None = None, interval: float = conf.POSITION_POLL_SECONDS,
    once: bool = False, include_ids: bool = False, in_place: bool = False,
    show_technicals: bool = False,
):
    """Construct a finite dashboard update without fetching a snapshot."""
    from tradeplans.cli.tasks import Task

    def update() -> bool:
        accounts = get_positions()
        if len(accounts) != 1:
            raise ValueError("Expected exactly one Schwab account")
        positions = accounts[0]["securitiesAccount"].get("positions") or []
        with PositionStore() as store:
            ids = store.reconcile(positions)
            unknown = None
            if position_id and position_id not in ids.values():
                pending = store.pending(position_id)
                if pending:
                    unknown = (f'{position_id}: order tracking ID, state={pending["state"]}; '
                               "no confirmed active position with this UUID")
                else:
                    unknown = (f"{position_id}: no active position found "
                               "(closed, unknown, or not yet visible)")
        selected = [
            pos for pos in positions
            if not position_id or ids[PositionStore.key(pos.get("instrument") or {})] == position_id
        ]
        quotes = prices_for_positions(selected)
        metrics = technicals_for_positions(selected) if show_technicals and not unknown else None
        display = (unknown or render_positions(
            accounts, ids, quotes, position_id=position_id, include_ids=include_ids,
            technicals=metrics,
        ))
        # Explicit opt-in: never guess terminal capabilities from isatty().
        # Keep --once useful for scripts and deterministic tests.
        # Clear first, then explicitly home the cursor. Emit the entire frame
        # together so terminal adapters do not receive a separate clear write.
        prefix = "\x1b[2J\x1b[H" if in_place and not once else ""
        sys.stdout.write(prefix + display + "\n")
        sys.stdout.flush()
        return once

    return Task(update, interval)


def monitor(
    *, position_id: str | None = None, interval: float = conf.POSITION_POLL_SECONDS,
    once: bool = False, include_ids: bool = False, in_place: bool = False,
    show_technicals: bool = False,
) -> None:
    task = position_task(position_id=position_id, interval=interval, once=once,
                         include_ids=include_ids, in_place=in_place,
                         show_technicals=show_technicals)
    try:
        while not task.update():
            time.sleep(task.interval)
    except KeyboardInterrupt:
        print("\nMonitoring stopped.")
