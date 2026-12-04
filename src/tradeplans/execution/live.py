"""Narrow production composition: only single long adopted positions may close."""
from uuid import uuid4

from tradeplans.brokers.schwab.order import SchwabOrder, schwab_order_factory
from tradeplans.brokers.schwab.transport import SchwabHTTPTransport
from tradeplans.execution.adoption import AccountAdopter, position_key
from tradeplans.execution.broker import ExecutionContext
from tradeplans.monitoring.strategy import schwab_snapshot
from tradeplans.store.journal import JournalError
from tradeplans.strategy.core import Adopt, Advance, Close, Log, OnFailure, OrderKind, Repeat, TimeInForce


def validate_live_close_plan(plan):
    # Restrict the entire definition, not merely the first selected rule.
    if len(plan.positions) != 1:
        raise ValueError("Live close mode requires exactly one declared position")
    for position in plan.positions.values():
        position_key(position)
    for step in plan.steps.values():
        for rule in step.rules:
            closes = [action for action in rule.actions if isinstance(action, Close)]
            if closes:
                if step is plan.entry or len(closes) != 1 or rule.repeat is not Repeat.ONCE:
                    raise ValueError("Live CLOSE requires a single ONCE close in a management rule")
                if any(not isinstance(a, (Close, Advance)) for a in rule.actions):
                    raise ValueError("Live CLOSE may only be followed by ADVANCE")
                close = closes[0]
                if (close.on_failure is not OnFailure.SUSPEND or close.order.kind is not OrderKind.LIMIT
                        or close.order.tif is not TimeInForce.GTC or close.order.price_effect is not None):
                    raise ValueError("Initial live CLOSE requires LIMIT GTC and SUSPEND")
            elif any(not isinstance(a, (Adopt, Advance, Log)) for a in rule.actions):
                raise ValueError("Live mode supports only ADOPT, LOG, ADVANCE and CLOSE")


class LiveCloseRuntime(AccountAdopter):
    """Own the account-bound dependencies; runner supplies the active invocation."""
    def __init__(self, strategy, journal, account_hash, *, transport=None):
        validate_live_close_plan(strategy)
        super().__init__(strategy, journal, account_hash)
        self.runner = None
        self.transport = transport if transport is not None else SchwabHTTPTransport(account_hash)
        self._factory = schwab_order_factory(transport=self.transport, ownership=self,
                                             context=self.execution_context)

    def execution_context(self, instruction):
        runner = self.runner
        if (runner is None or runner.journal is not self.journal or runner.suspended
                or runner.active_rule is None or runner.active_action is not instruction.action):
            raise JournalError("Order requires the active durable runner action")
        step = runner.get_step()
        ri = next(i for i, rule in enumerate(step.rules) if rule is runner.active_rule)
        ai = next(i for i, action in enumerate(runner.active_rule.actions) if action is instruction.action)
        return ExecutionContext(instance_id=self.journal.instance_id,
            definition_hash=self.journal.definition_hash, step_key=step.key,
            action_path=f"{step.key}/rule[{ri}]/action[{ai}]", invocation_id=str(uuid4()))

    def factory(self, instruction, journal):
        if journal is not self.journal or not isinstance(instruction.action, Close):
            raise JournalError("Only an authorized CLOSE may construct a live order")
        return self._factory(instruction, journal)

    def quantity(self, instruction, context):
        # Last broker read before the durable reservation. Never trust only a
        # strategy snapshot; a manual transaction can still race these reads.
        self.check_orders()
        self.verify_claims(self.holdings())
        # Recheck quote freshness after the account reads. Do not change the
        # immutable instruction or recalculate the selected rule.
        self.snapshot()
        owned = self.journal.quantity(instruction, context)
        if owned != 1:
            raise JournalError("Initial live CLOSE requires exactly one owned contract or share")
        # First live slice is deliberately limited to one unit per order.
        if (instruction.quantity if instruction.quantity is not None else owned) != 1:
            raise JournalError("Initial live CLOSE is limited to one contract or share")
        return owned

    def cancel_target(self, instruction, context):
        raise JournalError("Live cancellation is disabled")

    def adopt(self, action, step, action_path, invocation_id, *, quantity):
        if quantity != 1:
            raise JournalError("Initial live adoption requires exactly one unit")
        return super().adopt(action, step, action_path, invocation_id, quantity=quantity)

    def snapshot(self):
        self.check_orders()
        holdings = self.holdings()
        self.verify_claims(holdings)
        owned = {alias: self.journal.owned_legs(alias).get(key, 0) for alias, key in self.keys.items()}
        account = {alias: holdings.get(key, 0) for alias, key in self.keys.items()}
        return schwab_snapshot(self.strategy, simulated_positions=owned,
                              account_positions=account, max_quote_age_seconds=60)

    def reconcile(self, recovered):
        if not recovered.unresolved_invocations:
            return super().reconcile(recovered)
        # The pending order may have filled since the last committed observation.
        # Do not compare stale local exposure against account totals until its
        # authoritative executions have been projected by the restored handle.
        pending = recovered.pending_order
        if pending is None or pending.action != "CLOSE" or not pending.order_id:
            return ("Unrecoverable pending close",)
        self.check_orders(allowed_order_id=pending.order_id)
        return ()

    def restore_order(self, reservation, strategy, action, journal):
        if not isinstance(action, Close) or journal is not self.journal:
            raise JournalError("Only a linked close may be restored")
        legs = reservation.payload.get("orderLegCollection", [])
        if len(legs) != 1 or legs[0].get("quantity") != 1:
            raise JournalError("Recovered order exceeds initial live scope")
        return SchwabOrder.restore(reservation, strategy, action, journal,
                                   transport=self.transport, ownership=self)
