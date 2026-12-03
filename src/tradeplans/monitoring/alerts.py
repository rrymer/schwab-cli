"""Polling-based alerts with a metric registry and edge-triggered rules.

Notifications are emitted as OSC 9 terminal sequences. The terminal emulator,
not Python, decides whether to publish a macOS Notification Center notification.
"""
from __future__ import annotations

import math
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from tradeplans import conf
from tradeplans.brokers.schwab.api import get_positions
from tradeplans.integrations.provider import EmailDeliveryError, Provider, gmail_provider, send_email
from tradeplans.brokers.schwab.market_data import _symbol
from tradeplans.brokers.schwab.quotes import get_quotes, quote_price
from tradeplans.store.positions import PositionStore


@dataclass(frozen=True)
class AlertTarget:
    symbol: str | None = None
    position_id: str | None = None

    def __post_init__(self):
        if bool(self.symbol) == bool(self.position_id):
            raise ValueError("Select exactly one of --symbol and --position-id")


def _position_instrument(position_id: str) -> dict[str, Any]:
    """Resolve an active position UUID, never interpreting it as a ticker."""
    accounts = get_positions()
    if len(accounts) != 1:
        raise ValueError("Expected exactly one account snapshot")
    positions = accounts[0]["securitiesAccount"].get("positions") or []
    with PositionStore() as store:
        ids = store.reconcile(positions)
    for position in positions:
        instrument = position.get("instrument") or {}
        if ids[PositionStore.key(instrument)] == position_id:
            return instrument
    raise ValueError(f"Position UUID has no active holding: {position_id}")


def price_metric(target: AlertTarget) -> float | None:
    """Latest quoted price for a symbol or the instrument of an active UUID."""
    instrument = (_position_instrument(target.position_id)
                  if target.position_id else {"symbol": _symbol(target.symbol)})
    symbol = _symbol(instrument["symbol"])
    quotes = get_quotes([symbol])
    entry = quotes.get(symbol)
    is_option = (instrument.get("assetType", "").upper() == "OPTION"
                 or (entry or {}).get("assetMainType") == "OPTION")
    return quote_price(entry, option=is_option)


# Add future indicator evaluators here without changing polling or delivery.
MetricEvaluator = Callable[[AlertTarget], float | None]
METRICS: dict[str, MetricEvaluator] = {"price": price_metric}


@dataclass
class ThresholdRule:
    direction: str
    threshold: float
    active: bool = False

    def __post_init__(self):
        if self.direction not in {"above", "below"}:
            raise ValueError("Alert direction must be above or below")
        if not math.isfinite(self.threshold):
            raise ValueError("Alert threshold must be finite")

    def update(self, value: float | None) -> bool:
        """Fire once on entering the condition; rearm when it becomes false."""
        if value is None:
            return False  # A missing quote must not accidentally reset the rule.
        if not math.isfinite(value):
            raise ValueError("Alert metric must be finite")
        satisfied = (value >= self.threshold if self.direction == "above"
                     else value <= self.threshold)
        fired = satisfied and not self.active
        self.active = satisfied
        return fired


def notify_terminal(message: str, *, stream=None) -> None:
    """Request a terminal-owned system notification using OSC 9."""
    stream = stream or sys.stdout
    # A terminal message is untrusted output; never allow embedded control
    # characters to terminate or forge additional OSC sequences.
    safe = "".join(ch if ch.isprintable() and ch not in "\x1b\x07" else " "
                   for ch in message).strip()
    stream.write(f"\x1b]9;{safe}\x07")
    stream.flush()


def alert_task(
    *, symbol: str | None = None, position_id: str | None = None,
    metric: str = conf.DEFAULT_ALERT_METRIC, above: float | None = None,
    below: float | None = None, interval: float = conf.ALERT_POLL_SECONDS,
    once: bool = False, stdout: bool = False, notify: bool = False,
    exit_on_trigger: bool = False,
    gmail_notify: bool = False,
    email_provider: Provider | None = None,
    metric_evaluators: dict[str, MetricEvaluator] | None = None,
    notifier: Callable[[str], None] | None = None,
):
    """Construct one stateful finite alert update."""
    from tradeplans.cli.tasks import Task
    if not (stdout or notify or gmail_notify or email_provider is not None):
        raise ValueError("Select at least one alert output: --stdout, --notify or --gmail-notify")
    target = AlertTarget(symbol=symbol, position_id=position_id)
    if interval <= 0 or not math.isfinite(interval):
        raise ValueError("Alert interval must be positive and finite")
    if (above is None) == (below is None):
        raise ValueError("Specify exactly one of --above and --below")
    threshold = above if above is not None else below
    rule = ThresholdRule("above" if above is not None else "below", threshold)
    evaluators = METRICS if metric_evaluators is None else metric_evaluators
    if metric not in evaluators:
        raise ValueError(f"Unknown alert metric: {metric}")
    evaluator = evaluators[metric]
    # Resolve settings and credentials once, before starting the polling loop.
    if gmail_notify and email_provider is None:
        email_provider = gmail_provider()
    publish = notify_terminal if notifier is None else notifier
    label = target.symbol or f"position {target.position_id}"
    def update() -> bool:
        value = evaluator(target)
        if rule.update(value):
            message = (f"Schwab alert: {label} {metric} {value:g} "
                       f"{rule.direction} {rule.threshold:g}")
            if stdout:
                print(message, flush=True)
            if notify:
                publish(message)
            if email_provider is not None:
                try:
                    send_email(message, message, provider=email_provider)
                except EmailDeliveryError:
                    # Delivery is not part of the threshold state machine.
                    # Do not retry an ambiguous SMTP submission or rearm here.
                    print("schwab: alert email failed or submission outcome unknown", file=sys.stderr, flush=True)
            if exit_on_trigger:
                return True
        return once

    return Task(update, interval)


def alert(
    *, symbol: str | None = None, position_id: str | None = None,
    metric: str = conf.DEFAULT_ALERT_METRIC, above: float | None = None,
    below: float | None = None, interval: float = conf.ALERT_POLL_SECONDS,
    once: bool = False, stdout: bool = False, notify: bool = False,
    exit_on_trigger: bool = False,
    gmail_notify: bool = False,
    email_provider: Provider | None = None,
    metric_evaluators: dict[str, MetricEvaluator] | None = None,
    notifier: Callable[[str], None] | None = None,
) -> None:
    task = alert_task(symbol=symbol, position_id=position_id, metric=metric,
                      above=above, below=below, interval=interval, once=once,
                      stdout=stdout, notify=notify, exit_on_trigger=exit_on_trigger,
                      gmail_notify=gmail_notify, email_provider=email_provider,
                      metric_evaluators=metric_evaluators, notifier=notifier)
    try:
        while not task.update():
            time.sleep(task.interval)
    except KeyboardInterrupt:
        return
