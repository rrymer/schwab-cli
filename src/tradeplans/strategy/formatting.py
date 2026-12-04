"""Human-readable, read-only Strategy hierarchy display."""
from __future__ import annotations

from dataclasses import fields, is_dataclass
from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Any, Mapping

from tradeplans.strategy.contracts import Literal, Operation, Reference
from tradeplans.strategy.core import Advance, Strategy, OptionsPosition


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
    if isinstance(value, Mapping):
        return "{" + ", ".join(f"{k}: {_value(v)}" for k, v in value.items()) + "}"
    return repr(value) if isinstance(value, str) else str(value)



def format_strategy(strategy: Strategy) -> str:
    """Show nested Strategy -> Step -> Rule -> Action in evaluation order."""
    lines = [
        f"Strategy: {strategy.id}:{strategy.name} (v{strategy.version})",
        f"  Entry: {strategy.entry.key}",
        "  Streams:",
    ]
    for stream in strategy.streams:
        lines.append(f"    {stream.alias}: {stream.source} [{stream.timeframe}]")
    lines.append("  Positions:")
    for alias, position in strategy.positions.items():
        symbols = ", ".join(symbol.name for symbol in position.symbols)
        lines.append(f"    {alias}: {type(position).__name__}({symbols})")
        if position.parameters:
            lines.append(f"      parameters: {_value(position.parameters)}")
        if isinstance(position, OptionsPosition):
            for index, leg in enumerate(position.legs):
                lines.append(f"      leg {leg.name or index}: {leg.side.value} {leg.ratio} {leg.contract.name}")
                if leg.parameters:
                    lines.append(f"        parameters: {_value(leg.parameters)}")
    lines.append("  Steps:")
    for step in strategy.steps.values():
        lines.append(f"    {step.key} -> {step.destination or '[terminal]'}")
        for i, rule in enumerate(step.rules):
            rule_id = rule.id if rule.id is not None else i
            label = f":{rule.name}" if rule.name else ""
            lines.append(f"      [{rule_id}{label}] when {_expression(rule.condition)}")
            for j, action in enumerate(rule.actions):
                action_id = action.id if getattr(action, "id", None) is not None else j
                name = f":{action.name}" if getattr(action, "name", None) else ""
                detail = []
                if is_dataclass(action):
                    detail = [
                        f"{f.name}={_value(getattr(action, f.name))}"
                        for f in fields(action)
                        if f.name not in {"id", "name"} and getattr(action, f.name) is not None
                    ]
                lines.append(
                    f"        [{action_id}{name}] {action.verb}"
                    + (f" ({', '.join(detail)})" if detail else "")
                )
    return "\n".join(lines)
