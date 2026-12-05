"""Diagnostic immediate-fill simulation, isolated from broker write interfaces."""
from tradeplans.brokers.schwab.order import build_payload
from tradeplans.execution.runner import StrategyRunner
from tradeplans.execution.state import EventKind, StdoutJournal, StrategyEvent, append_checked
from tradeplans.monitoring.strategy import schwab_snapshot
from tradeplans.strategy.core import Buy, Sell, Open, Close, Cancel, OrderOutcome


class Simulation:
    """Non-live instruction executor with its own synthetic position projection."""

    def __init__(self, journal, identity):
        if type(journal) is not StdoutJournal or journal.durable:
            raise ValueError("Simulation requires a non-durable stdout journal")
        self.journal = journal
        self.identity = identity
        self.positions = {}
        self.step_key = identity.active_step_key

    def record(self, kind, data):
        append_checked(self.journal, StrategyEvent(
            kind=kind, instance_id=self.identity.instance_id,
            definition_hash=self.identity.definition_hash,
            step_key=self.step_key, data=data,
        ))

    def log(self, message):
        self.record(EventKind.LOG_EMITTED, {"message": message, "simulated": True})

    def execute(self, instruction):
        action = instruction.action
        current = self.positions.get(action.target, 0)
        if isinstance(action, Cancel):
            self.record(EventKind.SIMULATED_ORDER, {"simulated": True, "action": action.verb,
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
        self.record(EventKind.SIMULATED_ORDER, {
            "simulated": True, "action": action.verb, "target": action.target,
            "payload": payload, "outcome": "FILLED", "fill_model": "immediate_assumed",
            "quantity_before": current, "quantity_after": updated,
        })
        self.positions[action.target] = updated
        return OrderOutcome.SUCCEEDED


class SimulatedRunner(StrategyRunner):
    """Compatibility shell for playback; order behavior belongs to Simulation."""

    def __init__(self, strategy, *, journal, rule_recovery, **kwargs):
        if kwargs.get("order_factory") is not None:
            raise ValueError("Simulation cannot accept a broker order factory")
        self.simulation = Simulation(journal, rule_recovery)
        self.simulated_positions = self.simulation.positions
        super().__init__(strategy, journal=journal, rule_recovery=rule_recovery,
                         observations=lambda: schwab_snapshot(strategy, simulated_positions=self.simulated_positions),
                         order_executor=self.simulation.execute, log_sink=self.simulation.log,
                         **kwargs)

    def act(self, action):
        self.simulation.step_key = self.active_step_key
        outcome = super().act(action)
        if self._context is not None:
            context = dict(self._context)
            for alias in self.strategy.positions:
                quantity = self.simulated_positions.get(alias, 0)
                context[f"positions.{alias}.quantity"] = quantity
                context[f"positions.{alias}.is_flat"] = quantity == 0
            self._context = context
        return outcome
