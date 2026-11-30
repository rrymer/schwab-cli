"""Human-readable, side-effect-free TradePlan display."""
from __future__ import annotations

from dataclasses import fields, is_dataclass
from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Any

from .contracts import Literal, Operation, Reference, TradePlan


def _expression(value: Any) -> str:
    if isinstance(value, Literal):
        return repr(value.value)
    if isinstance(value, Reference):
        return value.name
    if isinstance(value, Operation):
        if value.name == "*" and not value.operands:
            return "always"
        if len(value.operands) == 1:
            return f"{value.name}({_expression(value.operands[0])})"
        if len(value.operands) == 2:
            return f"({_expression(value.operands[0])} {value.name} {_expression(value.operands[1])})"
        return f"{value.name}({', '.join(_expression(x) for x in value.operands)})"
    return _value(value)


def _value(value: Any) -> str:
    if isinstance(value, (Literal, Reference, Operation)):
        return _expression(value)
    if isinstance(value, Enum):
        return str(value.value)
    if isinstance(value, (Decimal, datetime)):
        return str(value)
    if is_dataclass(value) and not isinstance(value, type):
        inner = ", ".join(
            f"{f.name}={_value(getattr(value, f.name))}"
            for f in fields(value) if getattr(value, f.name) is not None
        )
        return f"{type(value).__name__}({inner})"
    if isinstance(value, (tuple, list)):
        return "[" + ", ".join(_value(item) for item in value) + "]"
    if isinstance(value, dict):
        return "{" + ", ".join(f"{k}: {_value(v)}" for k, v in value.items()) + "}"
    return repr(value) if isinstance(value, str) else str(value)


def format_trade_plan(plan: TradePlan) -> str:
    """Summarize topology and trade intent, without evaluating or executing."""
    lines = [
        f"TradePlan: {plan.identifier}",
        f"  Strategy: {plan.strategy.name} (v{plan.strategy.version})",
        f"  Entry: {plan.entry}",
        "  Streams:",
    ]
    if plan.strategy.streams:
        for stream in plan.strategy.streams:
            extra = f", warmup={stream.warmup_bars}" if stream.warmup_bars is not None else ""
            lines.append(f"    {stream.alias}: {stream.source} [{stream.timeframe}{extra}]")
    else:
        lines.append("    (none)")
    if plan.strategy.parameters:
        lines.append(f"  Parameters: {_value(dict(plan.strategy.parameters))}")
    lines.append("  Steps:")
    for idx, step in enumerate(plan.steps):
        lines.append(f"    {step.identifier}{' [terminal]' if step.terminal else ''}:")
        if idx < len(plan.strategy.rules):
            lines.append(f"      when: {_expression(plan.strategy.rules[idx].condition)}")
        for action in step.actions:
            lines.append(f"      {action.verb}:")
            for field in fields(action):
                if field.name == "verb":
                    continue
                value = getattr(action, field.name)
                if value is not None:
                    lines.append(f"        {field.name}: {_value(value)}")
        for transition in step.transitions:
            suffix = (f" when {_expression(transition.condition)}"
                      if transition.condition is not None else "")
            lines.append(f"      next: {transition.destination}{suffix}")
    return "\n".join(lines)
