"""Linear StrategyRunner orchestration using Monitor predicate semantics.

Broker execution is intentionally blocked until the SQLite journal can
reserve each action before any external side effect.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
import logging
from typing import Any

from ..tradeplans.contracts import ConditionEvaluator
from ..tradeplans.core import Action, Advance, Cancel, Log, Rule, Strategy, StrategyStep, Trade
from ..tradeplans.monitor import PlanConditionError, SnapshotConditionEvaluator, schwab_snapshot


class StrategyRunner:
    """One synchronous, stateful strategy instance.

    Startup supplies the recovered active step. The update flow mirrors the
    declarative strategy: step -> rule -> actions -> act. Subclasses may
    override act() for offline testing. The base implementation fails closed
    because durable reservations and broker reconciliation are not yet wired.
    """

    def __init__(
        self,
        strategy: Strategy,
        *,
        observations: Callable[[], Mapping[str, Any]] | None = None,
        evaluator: ConditionEvaluator | None = None,
        active_step_key: str | None = None,
    ) -> None:
        if not isinstance(strategy, Strategy):
            raise TypeError("strategy must be a Strategy")
        strategy.validate_rules(check_style=False).raise_for_errors()
        resolved_step = strategy.entry.key if active_step_key is None else active_step_key
        if resolved_step not in strategy.steps:
            raise ValueError(f"Unknown active step: {resolved_step}")
        self.strategy = strategy
        self.active_step_key = resolved_step
        self._observation_source = observations or (lambda: schwab_snapshot(self.strategy))
        self.evaluator = evaluator or SnapshotConditionEvaluator()
        self._context: Mapping[str, Any] | None = None

    def update_stream(self) -> None:
        """Refresh this runner's observation context before rule evaluation.

        Uses the shared read-only Monitor snapshot adapter until a richer
        execution observation source is implemented. This alone does not
        establish broker order or position ownership for live trading.
        """
        context = self._observation_source()
        if not isinstance(context, Mapping):
            raise TypeError("observation context must be a mapping")
        self._context = context

    def get_step(self) -> StrategyStep:
        """Return the active step, restored by startup or explicitly selected."""
        return self.strategy.steps[self.active_step_key]

    def evaluate_rules(self, step: StrategyStep) -> Rule | None:
        """Find first true rule, but evaluate all predicates for ON_FALSE later.

        This first slice cannot yet consult repeat eligibility, so the
        selected rule is only a predicate match, not execution authorization.
        """
        if self._context is None:
            raise RuntimeError("evaluate_rules requires an active update snapshot")
        first: Rule | None = None
        for index, rule in enumerate(step.rules):
            outcome = self.evaluator.evaluate(rule.condition, self._context)
            if type(outcome) is not bool:
                raise PlanConditionError(
                    f"WHEN in {step.key} rule[{index}] did not evaluate to a boolean"
                )
            if outcome and first is None:
                first = rule
        return first

    def get_actions(self, rule: Rule) -> tuple[Action, ...]:
        """Return ordered definitions; repeat eligibility is not wired yet."""
        return rule.actions

    def act(self, action: Action) -> None:
        """Dispatch an action; keep order handling out of the strategy loop."""
        if isinstance(action, (Trade, Cancel)):
            self.process_order(action)
        elif isinstance(action, Log):
            self.process_log(action)
        else:
            raise TypeError(f"Unsupported strategy action: {type(action).__name__}")

    def process_order(self, action: Trade | Cancel) -> None:
        """Manage an order or cancellation once durable execution is available.

        The eventual blocking order lifecycle belongs here: build, commit
        reservation, submit, reconcile status, then resolve or suspend.
        Never send a broker request before a SQLite reservation is committed.
        """
        raise NotImplementedError(
            f"Cannot execute {action.verb}: SQLite reservations, repeat "
            "eligibility and broker reconciliation are not implemented"
        )

    def process_log(self, action: Log) -> None:
        """Emit a log action (repeat eligibility is not implemented yet)."""
        logging.getLogger(__name__).info("%s: %s", self.strategy.id, action.message)

    def advance_step(self) -> None:
        """Move to the active step's declared destination in memory.

        This is only an in-memory transition while trading is disabled.
        Before live execution, the transition must be reconciled and
        STEP_ADVANCED durably committed prior to changing this pointer.
        """
        step = self.get_step()
        destination = step.destination
        if destination is None:
            raise ValueError(f"Step {step.key!r} has no destination")
        if destination not in self.strategy.steps:
            raise ValueError(f"Unknown destination step: {destination!r}")
        self.active_step_key = destination

    def update(self, context: Mapping[str, Any] | None = None) -> bool:
        """Run one sequential pass. Return True if already at a terminal step.

        `context` is an optional test-only override; normal operation obtains
        fresh observations through update_stream().
        """
        step = self.get_step()
        if step.is_terminal:
            return True
        self._context = None
        try:
            if context is None:
                self.update_stream()
            else:
                if not isinstance(context, Mapping):
                    raise TypeError("observation context must be a mapping")
                self._context = context

            rule = self.evaluate_rules(step)
            if rule is not None:
                actions = self.get_actions(rule)
                for action in actions:
                    if isinstance(action, Advance):
                        self.advance_step()
                    else:
                        self.act(action)
        finally:
            self._context = None
        # An ADVANCE to a terminal step is observed on the next update().
        return False
