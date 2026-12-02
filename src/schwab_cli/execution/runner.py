"""Synchronous strategy evaluation core, shared with read-only monitoring.

This first runner slice deliberately has no broker or persistence integration.
An eligible candidate is NOT authorization to submit an order.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from ..tradeplans.contracts import ConditionEvaluator
from ..tradeplans.core import Action, Strategy
from ..tradeplans.monitor import PlanConditionError, SnapshotConditionEvaluator


@dataclass(frozen=True)
class RunnerDecision:
    """Read-only candidate selected from the active step."""

    strategy_id: str
    step_key: str
    rule_index: int | None
    actions: tuple[Action, ...] = ()
    destination: str | None = None

    @property
    def triggered(self) -> bool:
        return self.rule_index is not None


class StrategyRunner:
    """One stateful, synchronous strategy evaluator.

    update() is one finite, side-effect-free observation pass. It uses the
    monitor's exact predicate semantics but makes no claim about action
    eligibility: journal-backed repeat policy, broker order state, and owned
    position reconciliation are not implemented yet.

    The owner (eventually the main loop) retains this object and its active
    step pointer for as long as the strategy is active.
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
        self.strategy = strategy
        resolved_step = strategy.entry.key if active_step_key is None else active_step_key
        if resolved_step not in strategy.steps:
            raise ValueError(f"Unknown active step: {resolved_step}")
        self.active_step_key = resolved_step
        self.observations = observations
        self.evaluator = evaluator or SnapshotConditionEvaluator()
        self.last_decision: RunnerDecision | None = None

    def update(self, context: Mapping[str, Any] | None = None) -> RunnerDecision:
        """Evaluate all predicates; select first true rule, never execute.

        Unlike a future live runner, this phase cannot filter by ONCE,
        ON_FALSE, or working orders. It is a candidate decision only.
        """
        if context is None:
            if self.observations is None:
                raise ValueError("update requires context or an observation provider")
            context = self.observations()

        step = self.strategy.steps[self.active_step_key]
        first_match: int | None = None

        # Evaluate every predicate, including lower-priority rules. Later this
        # will allow ON_FALSE rearming without missing false observations.
        for index, rule in enumerate(step.rules):
            outcome = self.evaluator.evaluate(rule.condition, context)
            if type(outcome) is not bool:
                raise PlanConditionError(
                    f"WHEN in {step.key} rule[{index}] did not evaluate to a boolean"
                )
            if outcome and first_match is None:
                first_match = index

        if first_match is None:
            decision = RunnerDecision(self.strategy.id, step.key, None)
        else:
            rule = step.rules[first_match]
            destination = (
                step.destination
                if any(action.verb == "ADVANCE" for action in rule.actions)
                else None
            )
            decision = RunnerDecision(
                self.strategy.id, step.key, first_match, rule.actions, destination
            )
        self.last_decision = decision
        return decision
