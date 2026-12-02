"""Linear StrategyRunner orchestration using Monitor predicate semantics.

Broker execution is intentionally blocked until the SQLite journal can
reserve each action before any external side effect.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from ..tradeplans.contracts import ConditionEvaluator
from ..tradeplans.core import Action, Advance, Rule, Strategy, StrategyStep
from ..tradeplans.monitor import PlanConditionError, SnapshotConditionEvaluator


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
        self.observations = observations
        self.evaluator = evaluator or SnapshotConditionEvaluator()
        self._context: Mapping[str, Any] | None = None

    def get_step(self) -> StrategyStep:
        """Return the active step, restored by startup or explicitly selected."""
        return self.strategy.steps[self.active_step_key]

    @property
    def step(self) -> StrategyStep:
        """Current step, including its terminal status."""
        return self.get_step()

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
        """Execute one action once durable reservation is implemented.

        Never silently simulate successful broker execution, logging, or
        ADVANCE. A future implementation must consult persisted eligibility
        and safely reconcile previous actions before dispatch.
        """
        raise NotImplementedError(
            f"Cannot execute {action.verb}: SQLite reservations, repeat "
            "eligibility and broker reconciliation are not implemented"
        )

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
        """Perform one linear pass; True means the strategy has completed."""
        if self.step.is_terminal:
            return True

        if context is None:
            if self.observations is None:
                raise ValueError("update requires context or an observation provider")
            context = self.observations()
        if not isinstance(context, Mapping):
            raise TypeError("observation context must be a mapping")
        self._context = context
        try:
            step = self.get_step()
            rule = self.evaluate_rules(step)
            if rule is not None:
                actions = self.get_actions(rule)
                for action in actions:
                    if isinstance(action, Advance):
                        self.advance_step()
                    else:
                        self.act(action)
            return self.step.is_terminal
        finally:
            self._context = None
