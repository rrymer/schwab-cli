"""Startup boundary for recovering a strategy before constructing its runner.

This is a contract-level slice, not a broker reconciliation implementation.
Only a concrete SQLite journal and Schwab reconciler can establish live safety.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from tradeplans.strategy.contracts import ConditionEvaluator
from tradeplans.strategy.core import Strategy
from tradeplans.execution.order import Order, OrderInstruction
from tradeplans.execution.runner import StrategyRunner
from tradeplans.execution.state import Journal


class StartupReconciliationError(RuntimeError):
    """Saved strategy state cannot safely be resumed."""


@dataclass(frozen=True)
class RecoveredInstance:
    """Journal-derived state. Never infer a missing instance as a fresh one."""

    instance_id: str
    definition_hash: str
    active_step_key: str
    last_sequence: int
    unresolved_invocations: tuple[str, ...] = ()
    invoked_rules: tuple[tuple[str, int], ...] = ()
    rearmed_rules: tuple[tuple[str, int], ...] = ()
    incomplete_rule: tuple[str, int] | None = None

    def __post_init__(self) -> None:
        if not self.instance_id or not self.definition_hash or not self.active_step_key:
            raise ValueError("Recovery identifiers and active step are required")
        if type(self.last_sequence) is not int or self.last_sequence < 0:
            raise ValueError("last_sequence must be nonnegative")
        object.__setattr__(self, "unresolved_invocations", tuple(self.unresolved_invocations))


class RecoveryJournal(Protocol):
    """Read-only projection/replay API, eventually provided by SQLite."""

    def recover(self, instance_id: str) -> RecoveredInstance | None: ...


class BrokerReconciler(Protocol):
    """Establish broker evidence against the full recovered journal history.

    Implementations must check ownership, known orders/fills, and pending
    reservations; they must fail or report discrepancies on incomplete data.
    """

    def reconcile(self, recovered: RecoveredInstance) -> tuple[str, ...]: ...


class StrategyRunnerStartup:
    """Build a read-only runner only after state recovery and reconciliation.

    This deliberately does NOT enable broker execution or reserve actions.
    """

    def __init__(
        self,
        journal: RecoveryJournal,
        broker: BrokerReconciler,
    ) -> None:
        self.journal = journal
        self.broker = broker

    def start(
        self,
        instance_id: str,
        *,
        strategy: Strategy,
        definition_hash: str,
        observations: Callable[[], Mapping[str, Any]] | None = None,
        evaluator: ConditionEvaluator | None = None,
        order_factory: Callable[[OrderInstruction, Journal], Order] | None = None,
        event_journal: Journal | None = None,
    ) -> StrategyRunner:
        """Start runner orchestration using the existing recovery boundary.

        Until durable activation is implemented, start() requires a previously
        recorded instance just like resume(). It must never silently create
        a new instance or bypass broker reconciliation.
        """
        return self.resume(
            instance_id,
            strategy=strategy,
            definition_hash=definition_hash,
            observations=observations,
            evaluator=evaluator,
            order_factory=order_factory,
            event_journal=event_journal,
        )

    def resume(
        self,
        instance_id: str,
        *,
        strategy: Strategy,
        definition_hash: str,
        observations: Callable[[], Mapping[str, Any]] | None = None,
        evaluator: ConditionEvaluator | None = None,
        order_factory: Callable[[OrderInstruction, Journal], Order] | None = None,
        event_journal: Journal | None = None,
    ) -> StrategyRunner:
        """Recover an existing instance; never implicitly create one.

        The caller must pin the same canonical strategy definition hash used
        by the journal. A separate explicit activation API will handle new
        strategy instances when SQLite persistence is implemented.
        """
        recovered = self.journal.recover(instance_id)
        if recovered is None:
            raise StartupReconciliationError(
                f"Strategy instance {instance_id!r} is not recorded; "
                "cannot resume as a new instance"
            )
        if recovered.instance_id != instance_id:
            raise StartupReconciliationError("Journal returned the wrong instance")
        if recovered.definition_hash != definition_hash:
            raise StartupReconciliationError(
                "Strategy definition differs from pinned journal version"
            )
        if recovered.active_step_key not in strategy.steps:
            raise StartupReconciliationError(
                f"Unknown persisted active step: {recovered.active_step_key!r}"
            )
        if recovered.unresolved_invocations:
            raise StartupReconciliationError(
                "Unresolved action submissions require broker discovery and "
                "explicit reconciliation before resume: "
                + ", ".join(recovered.unresolved_invocations)
            )
        if recovered.incomplete_rule is not None:
            raise StartupReconciliationError("Incomplete rule invocation requires explicit recovery")
        discrepancies = tuple(self.broker.reconcile(recovered))
        if discrepancies:
            raise StartupReconciliationError(
                "Broker and journal disagree: " + "; ".join(discrepancies)
            )
        return StrategyRunner(
            strategy,
            observations=observations,
            evaluator=evaluator,
            order_factory=order_factory,
            journal=event_journal,
            active_step_key=recovered.active_step_key,
            rule_recovery=recovered,
        )
