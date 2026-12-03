"""Diagnostic immediate-fill simulation, isolated from broker write interfaces."""
from tradeplans.brokers.schwab.order import build_payload
from tradeplans.execution.runner import StrategyRunner
from tradeplans.execution.state import EventKind, StdoutJournal
from tradeplans.monitoring.strategy import schwab_snapshot
from tradeplans.strategy.core import Buy, Sell, Open, Close, Cancel, OrderOutcome


class SimulatedRunner(StrategyRunner):
    """Exercise rule flow and payload validation, not realistic market fills."""

    def __init__(self, strategy, *, journal, rule_recovery, **kwargs):
        if type(journal) is not StdoutJournal or journal.durable:
            raise ValueError("Simulation requires a non-durable stdout journal")
        if kwargs.get("order_factory") is not None:
            raise ValueError("Simulation cannot accept a broker order factory")
        self.simulated_positions = {}
        super().__init__(strategy, journal=journal, rule_recovery=rule_recovery,
                         observations=lambda: schwab_snapshot(strategy, simulated_positions=self.simulated_positions),
                         **kwargs)

    def process_log(self, action):
        self._record(EventKind.LOG_EMITTED, data={"message": action.message, "simulated": True})

    def process_order(self, action):
        instruction = self.resolve_instruction(action)
        current = self.simulated_positions.get(action.target, 0)
        if isinstance(action, Cancel):
            self._record(EventKind.SIMULATED_ORDER, data={"simulated": True, "action": action.verb,
                         "target": action.target, "outcome": "NO_TARGET"})
            return OrderOutcome.NO_TARGET
        payload = build_payload(instruction, owned=current if isinstance(action, Close) else None)
        quantity = instruction.quantity
        if isinstance(action, Close):
            quantity = abs(current) if quantity is None else quantity
            updated = current - quantity if current > 0 else current + quantity
        elif isinstance(action, (Buy, Sell, Open)):
            updated = current + (-quantity if isinstance(action, Sell) else quantity)
        else:
            raise ValueError("Unsupported simulated action")
        self._record(EventKind.SIMULATED_ORDER, data={
            "simulated": True, "action": action.verb, "target": action.target,
            "payload": payload, "outcome": "FILLED", "fill_model": "immediate_assumed",
            "quantity_before": current, "quantity_after": updated,
        })
        self.simulated_positions[action.target] = updated
        # Refresh position references for later actions in the same rule.
        if self._context is not None:
            context = dict(self._context)
            context[f"positions.{action.target}.quantity"] = updated
            context[f"positions.{action.target}.is_flat"] = updated == 0
            self._context = context
        return OrderOutcome.SUCCEEDED
