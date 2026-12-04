"""Linear StrategyRunner orchestration using Monitor predicate semantics.

Broker execution is intentionally blocked until the SQLite journal can
reserve each action before any external side effect.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
import logging
import math
import time
from uuid import uuid4
from decimal import Decimal
from typing import Any

from tradeplans.strategy.contracts import ConditionEvaluator, Expression
from tradeplans.strategy.core import Action, Adopt, Advance, Buy, Cancel, Close, EquityPosition, Log, Open, OptionsPosition, OnFailure, OrderOutcome, Repeat, Rule, Sell, Strategy, StrategyStep, Trade
from tradeplans.execution.order import Order, OrderInstruction, OrderStatus
from tradeplans.strategy.evaluator import PlanConditionError, SnapshotConditionEvaluator
from tradeplans.monitoring.strategy import schwab_snapshot
from tradeplans.execution.state import EventKind, Journal, StrategyEvent, append_checked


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
        order_factory: Callable[[OrderInstruction, Journal], Order] | None = None,
        journal: Journal | None = None,
        poll_seconds: float = 5.0,
        rule_recovery=None,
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
        self.order_factory = order_factory
        self.journal = journal
        if type(poll_seconds) not in (int, float) or not 0 < poll_seconds <= 3600:
            raise ValueError("poll_seconds must be between 0 and 3600")
        self.poll_seconds = float(poll_seconds)
        self.suspended = False
        self.suspend_reason: str | None = None
        # Diagnostic runners are transient; startup restores durable eligibility.
        self._invoked_rules: set[tuple[str, int]] = set()
        self._rearmed_rules: set[tuple[str, int]] = set()
        self._context: Mapping[str, Any] | None = None
        self.instance_id = None
        self.definition_hash = None
        self.active_rule: Rule | None = None
        self.active_action: Action | None = None
        self.active_order: Order | None = None
        # Compatibility for transient simulation constructors; startup uses explicit state.
        if rule_recovery is not None:
            if rule_recovery.active_step_key != resolved_step or rule_recovery.incomplete_rule is not None:
                raise ValueError("Cannot restore incomplete rule or mismatched step")
            self.initialize_execution(instance_id=rule_recovery.instance_id,
                                      definition_hash=rule_recovery.definition_hash,
                                      invoked_rules=rule_recovery.invoked_rules,
                                      rearmed_rules=rule_recovery.rearmed_rules)

    def initialize_execution(self, *, instance_id, definition_hash, invoked_rules=(), rearmed_rules=()):
        if self.instance_id is not None:
            raise ValueError("Execution identity already initialized")
        self.instance_id, self.definition_hash = instance_id, definition_hash
        self._invoked_rules.update(invoked_rules)
        self._rearmed_rules.update(rearmed_rules)
        for step_key, index in self._invoked_rules | self._rearmed_rules:
            if step_key not in self.strategy.steps or not 0 <= index < len(self.strategy.steps[step_key].rules):
                raise ValueError("Recovered rule is absent from pinned definition")
        if not self._rearmed_rules <= self._invoked_rules:
            raise ValueError("Recovered rearming lacks invocation")
        if any(self.strategy.steps[s].rules[i].repeat is not Repeat.ON_FALSE
               for s, i in self._rearmed_rules):
            raise ValueError("Recovered rearming conflicts with repeat policy")

    def _record(self, kind, *, step_key=None, data=None):
        if self.instance_id is None or self.journal is None:
            return
        self.emit_event(StrategyEvent(
            kind=kind, instance_id=self.instance_id,
            definition_hash=self.definition_hash,
            step_key=step_key or self.active_step_key, data=data or {},
        ))

    def _record_rule(self, kind, key, rule):
        self._record(kind, step_key=key[0],
                     data={"rule_index": key[1], "repeat": rule.repeat.value})


    def emit_event(self, event: StrategyEvent) -> StrategyEvent:
        """Emit through the journal shared with concrete order handles."""
        return append_checked(self.journal, event)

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
        """Return the first eligible true rule, evaluating every predicate.

        ONCE disarms after its first invocation; ON_FALSE requires a new
        observed false before rearming; ALWAYS may run on every true sample.
        A recovered runner commits eligibility changes before applying them.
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
            key = (step.key, index)
            if not outcome:
                if (rule.repeat is Repeat.ON_FALSE and key in self._invoked_rules
                        and key not in self._rearmed_rules):
                    self._record_rule(EventKind.CONDITION_FALSE_OBSERVED, key, rule)
                    self._rearmed_rules.add(key)
                continue
            eligible = (
                rule.repeat is Repeat.ALWAYS
                or key not in self._invoked_rules
                or (rule.repeat is Repeat.ON_FALSE and key in self._rearmed_rules)
            )
            if first is None and eligible:
                first = rule
        return first

    def get_actions(self, rule: Rule) -> tuple[Action, ...]:
        """Return ordered action definitions."""
        return rule.actions

    def act(self, action: Action) -> None:
        """Dispatch an action; keep order handling out of the strategy loop."""
        if isinstance(action, (Trade, Cancel)):
            # Diagnostic/simulation subclasses retain the legacy action hook.
            if self.order_factory is not None or self.active_order is not None:
                self.active_order = self.build_order(action)
                outcome = self.process_order(self.active_order)
                self.active_order = None  # Only after durable terminal resolution.
            else:
                outcome = self.process_order(action)
            if not outcome.succeeded:
                reason = f"{action.verb} {action.target}: {outcome.value}"
                if action.on_failure is OnFailure.SUSPEND:
                    self.suspend(reason)
                else:
                    logging.getLogger(__name__).warning("Accepted action failure: %s", reason)
        elif isinstance(action, Adopt):
            self.adopt_position(action)
        elif isinstance(action, Log):
            self.process_log(action)
        else:
            raise TypeError(f"Unsupported strategy action: {type(action).__name__}")

    def adopt_position(self, action: Adopt) -> None:
        """Only a configured durable adoption service may claim holdings."""
        adopter = getattr(self, "adopter", None)
        if adopter is None or self.journal is None or not self.journal.durable:
            self.suspend("ADOPT requires explicit durable adoption mode")
            raise ValueError(self.suspend_reason)
        rule = self.active_rule
        if rule is None or self.active_action is not action:
            raise ValueError("ADOPT requires the active action")
        step = self.get_step()
        ri = next(i for i, item in enumerate(step.rules) if item is rule)
        ai = next(i for i, item in enumerate(rule.actions) if item is action)
        try:
            quantity = self.resolve_quantity(action.quantity)
            adopter.adopt(action, step.key, f"{step.key}/rule[{ri}]/action[{ai}]", str(uuid4()), quantity=quantity)
        except Exception as exc:
            self.suspend(f"Adoption failed: {exc}")
            raise

    def resolve_quantity(self, expression: int | Expression | None) -> int | None:
        if expression is None:
            return None
        context = {**(self._context or {}), **self.strategy.parameter_context()}
        value = self.evaluator.evaluate(expression, context) if isinstance(expression, Expression) else expression
        if (type(value) not in (int, float) or not 0 < value < 2**63
                or int(value) != value):
            raise PlanConditionError("Resolved quantity must be a positive integral int64")
        return int(value)

    def resolve_instruction(self, action: Trade | Cancel) -> OrderInstruction:
        """Resolve immutable strategy intent and delegate to the selected broker.

        No dynamic imports or direct broker calls occur here. The injected
        factory is an approved runtime dependency, not a class name loaded
        from a strategy document. A concrete order still requires a durable
        reserve() implementation before process_order() can submit it.
        """
        if not isinstance(action, (Trade, Cancel)):
            raise TypeError("build_order requires Trade or Cancel")
        position = self.strategy.positions.get(action.target)
        if position is None:
            raise ValueError(f"Undeclared order target: {action.target!r}")

        if isinstance(action, Cancel):
            request = OrderInstruction(
                action=action, position=position, cancel_scope=action.scope,
            )
        else:
            if isinstance(action, (Buy, Sell)) and not isinstance(position, EquityPosition):
                raise ValueError(f"{action.verb} requires an equity position")
            if isinstance(action, Open) and not isinstance(position, OptionsPosition):
                raise ValueError("OPEN requires an options position")
            quantity = self.resolve_quantity(action.sizing if action.sizing is not None else action.quantity)
            if isinstance(action, (Buy, Sell, Open)) and quantity is None:
                raise ValueError(f"{action.verb} requires explicit sizing")

            def resolve_price(expression: Any) -> Decimal | None:
                if expression is None:
                    return None
                value = self.evaluator.evaluate(expression, {**(self._context or {}), **self.strategy.parameter_context()})
                if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
                    raise PlanConditionError("Order price must be a finite positive number")
                return Decimal(str(value))

            request = OrderInstruction(
                action=action,
                position=position,
                quantity=quantity,
                kind=action.order.kind,
                tif=action.order.tif,
                limit_price=resolve_price(action.order.limit_price),
                stop_price=resolve_price(action.order.stop_price),
                price_effect=action.order.price_effect,
            )

        return request

    def build_order(self, action: Trade | Cancel) -> Any:
        if self.active_order is not None:
            if self.active_order.source_action is not action:
                raise ValueError("Active order differs from requested action")
            return self.active_order
        if self.order_factory is None:
            raise NotImplementedError(
                f"Cannot execute {action.verb}: SQLite reservations, repeat "
                "eligibility and broker reconciliation are not implemented"
            )
        request = self.resolve_instruction(action)
        if self.journal is None:
            raise RuntimeError("Cannot construct an order without an execution journal")
        order = self.order_factory(request, self.journal)
        if not isinstance(order, Order):
            raise TypeError("Order factory must return a concrete Order")
        if order.journal is not self.journal:
            raise ValueError("Order must use the runner's execution journal")
        return order

    def wait(self) -> None:
        """Wait between broker status polls; replaceable in deterministic tests."""
        time.sleep(self.poll_seconds)

    def suspend(self, reason: str) -> None:
        """Block further strategy updates after an uncertain order outcome."""
        already_suspended = self.suspended
        self.suspended = True
        self.suspend_reason = reason
        if not already_suspended:
            self._record(EventKind.RUN_SUSPENDED, data={"reason": reason})
        logging.getLogger(__name__).error("Strategy %s suspended: %s", self.strategy.id, reason)

    def process_order(self, action: Trade | Cancel | Order) -> OrderOutcome:
        """Reserve, submit, and synchronously reconcile one order.

        The injected handle owns durable event writes and broker status
        normalization. Neither a submission response nor a timeout proves a
        fill or a rejection. Never retry an ambiguous submission.
        """
        if self.journal is not None and not self.journal.durable:
            raise RuntimeError(
                "Diagnostic journal cannot authorize order submission; "
                "configure a durable SQLite journal"
            )
        source_action = action.source_action if isinstance(action, Order) else action
        try:
            order = action if isinstance(action, Order) else self.build_order(action)
            action = source_action
            if order.journal is not self.journal:
                raise ValueError("Order journal differs from runner")
            if not order.is_restored:
                order.reserve()  # Must durably commit before ANY broker request.
                order.submit()
            while True:
                status = order.get_status()
                order.record_status(status)

                if status is OrderStatus.FILLED:
                    order.filled()
                    # A fill defeats a CANCEL goal: the order executed before
                    # cancellation could be confirmed.
                    return OrderOutcome.ALREADY_FILLED if isinstance(action, Cancel) else OrderOutcome.SUCCEEDED
                if status is OrderStatus.REJECTED:
                    order.rejected()
                    return OrderOutcome.REJECTED
                if status in {OrderStatus.CANCELED, OrderStatus.EXPIRED}:
                    order.closed()
                    # CANCELED completes a cancellation request, but EXPIRED
                    # does not prove that our cancel request succeeded.
                    return (
                        OrderOutcome.SUCCEEDED
                        if isinstance(action, Cancel) and status is OrderStatus.CANCELED
                        else OrderOutcome(status.value)
                    )
                if status not in {
                    OrderStatus.NEW, OrderStatus.PENDING_ACTIVATION, OrderStatus.WORKING,
                    OrderStatus.PARTIALLY_FILLED, OrderStatus.PENDING_CANCEL,
                }:
                    raise RuntimeError(f"Unrecognized order status: {status!r}")
                self.wait()
        except Exception as exc:
            self.suspend(f"Unresolved {source_action.verb} {source_action.target}: {exc}")
            raise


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
        self._record(EventKind.STEP_ADVANCED, data={"destination": destination})
        self.active_step_key = destination

    def update(self, context: Mapping[str, Any] | None = None) -> bool:
        """Run one sequential pass. Return True if already at a terminal step.

        `context` is an optional test-only override; normal operation obtains
        fresh observations through update_stream().
        """
        if self.suspended:
            raise RuntimeError(f"Strategy suspended: {self.suspend_reason}")
        step = self.get_step()
        if self.active_order is not None:
            return self._update_recovered_order()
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

            self._context = {**self._context, **self.strategy.parameter_context()}
            rule = self.evaluate_rules(step)
            if rule is not None:
                # Consume the whole rule before the first action; an interrupted
                # sequence must not be replayed blindly on the next update.
                rule_key = (step.key, next(
                    i for i, candidate in enumerate(step.rules) if candidate is rule
                ))
                self._record_rule(EventKind.RULE_INVOKED, rule_key, rule)
                self._invoked_rules.add(rule_key)
                self._rearmed_rules.discard(rule_key)
                self.active_rule = rule
                actions = self.get_actions(rule)
                for action in actions:
                    self.active_action = action
                    if isinstance(action, Advance):
                        self.advance_step()
                    else:
                        self.act(action)
                        if self.suspended:
                            break
                if not self.suspended:
                    self._record_rule(EventKind.RULE_COMPLETED, rule_key, rule)
                    self.active_rule = self.active_action = None
        except BaseException:
            # Any failed commit or interrupted sequence must not permit another
            # update in this process. Recovery independently checks the journal.
            if self.instance_id is not None:
                self.suspended = True
                self.suspend_reason = "Interrupted durable update; recovery required"
            raise
        finally:
            self._context = None
        # An ADVANCE to a terminal step is observed on the next update().
        return False

    def _update_recovered_order(self) -> bool:
        """Reconcile the existing commitment; never evaluate stale predicates."""
        rule, action, order = self.active_rule, self.active_action, self.active_order
        if rule is None or action is None or order is None or not order.is_restored:
            self.suspend("Inconsistent recovered order pointers")
            raise RuntimeError(self.suspend_reason)
        step = self.get_step()
        key = (step.key, next(i for i, item in enumerate(step.rules) if item is rule))
        index = next(i for i, item in enumerate(rule.actions) if item is action)
        try:
            # act applies the pinned action's failure policy.
            self.act(action)
            if self.suspended:
                return False
            remaining = rule.actions[index + 1:]
            # Only a final ADVANCE is safe; no additional trade or log replay.
            if remaining and not (len(remaining) == 1 and isinstance(remaining[0], Advance)):
                self.suspend("Recovered order resolved; remaining rule actions require operator review")
                return False
            if remaining:
                self.advance_step()
            self._record_rule(EventKind.RULE_COMPLETED, key, rule)
            self.active_order = self.active_action = self.active_rule = None
            return False
        except BaseException:
            self.suspended = True
            raise
