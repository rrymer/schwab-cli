"""Pure, broker-independent predicate evaluation."""
from __future__ import annotations

import math
import operator
from typing import Any, Mapping

from tradeplans.strategy.contracts import ConditionEvaluator, Expression, Literal, Operation, Reference


class PlanConditionError(ValueError):
    """A condition or its input snapshot cannot be evaluated safely."""


_ARITHMETIC = {"+": operator.add, "-": operator.sub, "*": operator.mul, "/": operator.truediv, "MIN": min, "MAX": max}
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
