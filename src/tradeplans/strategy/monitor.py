"""Pure TradePlan predicate evaluation and read-only market snapshots.

No order submission, persistence or credentials are accessed by the evaluator.
A separate adapter fetches the explicitly supported Schwab data references.
"""
from __future__ import annotations

import math
import operator
from dataclasses import dataclass
from typing import Any, Mapping

from tradeplans.strategy.contracts import ConditionEvaluator, Expression, Literal, Operation, Reference
from tradeplans.strategy.core import Strategy


class PlanConditionError(ValueError):
    """A condition or its input snapshot cannot be evaluated safely."""


_ARITHMETIC = {"+": operator.add, "-": operator.sub, "*": operator.mul, "/": operator.truediv}
_COMPARE = {"=": operator.eq, "==": operator.eq, "!=": operator.ne,
            "<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge}


class SnapshotConditionEvaluator(ConditionEvaluator):
    """Evaluate the supported, side-effect-free typed expression subset.

    Missing values and unsupported operator/type combinations fail closed.
    """

    def evaluate(self, expression: Expression, context: Mapping[str, Any]) -> Any:
        if isinstance(expression, Literal):
            return expression.value
        if isinstance(expression, Reference):
            if expression.name not in context:
                raise PlanConditionError(f"Missing condition reference: {expression.name}")
            value = context[expression.name]
            if value is None or (type(value) is float and not math.isfinite(value)):
                raise PlanConditionError(f"Invalid condition reference: {expression.name}")
            if type(value) not in (str, bool, int, float):
                raise PlanConditionError(f"Unsupported reference type: {expression.name}")
            return value
        if not isinstance(expression, Operation):
            raise PlanConditionError("Unsupported expression type")
        op = expression.name.upper()
        if op == "*" and len(expression.operands) == 0:
            return True
        values = [self.evaluate(item, context) for item in expression.operands]
        if op == "NOT":
            if len(values) != 1 or type(values[0]) is not bool:
                raise PlanConditionError("NOT requires one boolean operand")
            return not values[0]
        if op in ("AND", "OR"):
            if len(values) != 2 or any(type(v) is not bool for v in values):
                raise PlanConditionError(f"{op} requires two boolean operands")
            return all(values) if op == "AND" else any(values)
        if len(values) != 2:
            raise PlanConditionError(f"{op} requires two operands")
        if op in _COMPARE:
            if any(type(v) is bool for v in values):
                if op not in ("=", "==", "!=") or any(type(v) is not bool for v in values):
                    raise PlanConditionError("Boolean comparison requires two booleans")
            elif not (all(type(v) in (int, float) for v in values) or
                      all(type(v) is str for v in values)):
                raise PlanConditionError("Incompatible comparison types")
            result = _COMPARE[op](*values)
            return bool(result)
        if op in _ARITHMETIC:
            if any(type(v) not in (int, float) or not math.isfinite(v) for v in values):
                raise PlanConditionError("Arithmetic requires finite numeric operands")
            try:
                result = _ARITHMETIC[op](*values)
            except (ZeroDivisionError, OverflowError) as exc:
                raise PlanConditionError("Arithmetic failed") from exc
            if not math.isfinite(result):
                raise PlanConditionError("Non-finite arithmetic result")
            return result
        raise PlanConditionError(f"Unsupported operator: {op}")


@dataclass(frozen=True)
class PlanObservation:
    plan_id: str
    step: str
    triggered: bool
    action: str
    next_step: str | None


def observe_step(
    strategy: Strategy,
    context: Mapping[str, Any],
    *,
    step_name: str | None = None,
    evaluator: ConditionEvaluator | None = None,
) -> PlanObservation:
    """Preview first true rule only; never execute or imply action eligibility.

    This is a stateless observation, NOT StrategyRunner. It cannot infer repeat
    disarming or outstanding order state, and therefore must not submit orders.
    """
    name = step_name or strategy.entry.key
    if name not in strategy.steps:
        raise PlanConditionError(f"Unknown strategy step: {name}")
    step = strategy.steps[name]
    evaluator = evaluator or SnapshotConditionEvaluator()
    for rule in step.rules:
        outcome = evaluator.evaluate(rule.condition, context)
        if type(outcome) is not bool:
            raise PlanConditionError(f"WHEN in {name} did not evaluate to a boolean")
        if outcome:
            verbs = ", ".join(action.verb for action in rule.actions)
            has_advance = any(action.verb == "ADVANCE" for action in rule.actions)
            return PlanObservation(
                strategy.id, name, True, verbs,
                step.destination if has_advance else None,
            )
    return PlanObservation(strategy.id, name, False, "", None)


def schwab_snapshot(strategy: Strategy) -> dict[str, float | bool]:
    """Conservative read-only adapter for supported quote and equity holdings.

    This account-level snapshot is NOT plan ownership reconciliation. It must
    never be reused as a live execution authorization.
    """
    from tradeplans.brokers.schwab.api import get_positions
    from tradeplans.brokers.schwab.quotes import get_quotes, quote_price
    from tradeplans.strategy.core import EquityPosition

    refs = {
        name for step in strategy.steps.values()
        for rule in step.rules for name in rule.condition.references()
    }
    streams = {stream.alias: stream for stream in strategy.streams}
    result: dict[str, float | bool] = {}
    quote_requests: dict[str, tuple[str, str]] = {}
    position_requests: dict[str, tuple[str, str]] = {}
    for ref in refs:
        if ref.startswith("positions."):
            parts = ref.split(".")
            if len(parts) != 3:
                raise PlanConditionError(f"Position reference must include an attribute: {ref}")
            _, alias, attr = parts
            position = strategy.positions.get(alias)
            if not isinstance(position, EquityPosition):
                raise PlanConditionError(
                    f"Live preview supports only equity positions: {ref}"
                )
            if attr not in ("quantity", "is_flat"):
                raise PlanConditionError(f"Unsupported live position attribute: {ref}")
            position_requests[ref] = (position.symbol.name.upper(), attr)
            continue
        if "." not in ref:
            raise PlanConditionError(f"Unsupported live reference: {ref}")
        alias, attr = ref.rsplit(".", 1)
        stream = streams.get(alias)
        if stream is None or attr not in ("close", "bid", "ask"):
            raise PlanConditionError(f"Unsupported quote reference: {ref}")
        if stream.timeframe.lower() != "quote":
            raise PlanConditionError(f"Live {ref} requires timeframe: quote")
        if not stream.source.startswith("SCHWAB:"):
            raise PlanConditionError(f"Live {ref} requires SCHWAB source")
        quote_requests[ref] = (stream.source.removeprefix("SCHWAB:").upper(), attr)

    if position_requests:
        accounts = get_positions()
        if len(accounts) != 1 or not isinstance(accounts[0].get("securitiesAccount"), dict):
            raise PlanConditionError("Expected one complete Schwab account snapshot")
        holdings = accounts[0]["securitiesAccount"].get("positions") or []
        by_symbol: dict[str, float] = {}
        for holding in holdings:
            instrument = holding.get("instrument") or {}
            symbol = instrument.get("symbol")
            long_qty = holding.get("longQuantity", 0)
            short_qty = holding.get("shortQuantity", 0)
            if (type(symbol) is not str or
                any(type(q) not in (int, float) or not math.isfinite(q)
                    for q in (long_qty, short_qty))):
                raise PlanConditionError("Incomplete position snapshot")
            by_symbol[symbol.upper()] = by_symbol.get(symbol.upper(), 0) + long_qty - short_qty
        for ref, (symbol, attr) in position_requests.items():
            qty = by_symbol.get(symbol, 0.0)
            result[ref] = qty if attr == "quantity" else qty == 0

    if quote_requests:
        symbols = list(dict.fromkeys(symbol for symbol, _ in quote_requests.values()))
        quotes = get_quotes(symbols)
        for ref, (symbol, attr) in quote_requests.items():
            record = quotes.get(symbol)
            if attr == "close":
                price = quote_price(record)
            else:
                quote = record.get("quote") if isinstance(record, dict) else None
                price = quote.get("bidPrice" if attr == "bid" else "askPrice") if isinstance(quote, dict) else None
            if type(price) not in (int, float) or not math.isfinite(price) or price <= 0:
                raise PlanConditionError(f"Missing valid live {attr} quote for {symbol}")
            result[ref] = float(price)
    return result
