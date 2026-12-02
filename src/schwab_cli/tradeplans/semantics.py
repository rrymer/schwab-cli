"""Marshal the TradePlan strategy/step/rule/action hierarchy from safe YAML mappings.

This module performs no I/O or broker execution. It intentionally rejects the
removed legacy `plan.blocks/then.next` graph rather than changing its meaning.
"""
from __future__ import annotations

from typing import Any, Mapping

from .contracts import Equity, Expression, Literal, Operation, Reference, Stream
from .core import (
    Action, Advance, Buy, Cancel, CancelScope, Close, EquityPosition,
    LegSide, Log, Open, OptionLeg, OptionsPosition, OrderKind, OrderSpec,
    PositionDefinition, PriceEffect, Repeat, Rule, Sell, Strategy, StrategyStep,
    TimeInForce,
)
from .resolver import ContractResolutionError, ContractResolver


class TradePlanSemanticError(ValueError):
    """Unsupported or inconsistent TradePlan syntax or semantics."""


def _map(value: Any, where: str) -> dict[str, Any]:
    if type(value) is not dict:
        raise TradePlanSemanticError(f"{where} must be a mapping")
    return value


def _keys(data: Mapping[str, Any], allowed: set[str], where: str) -> None:
    unknown = set(data) - allowed
    if unknown:
        raise TradePlanSemanticError(f"{where}: unsupported fields {sorted(unknown)}")


def _name(value: Any, where: str) -> str:
    if type(value) is not str or not value.strip():
        raise TradePlanSemanticError(f"{where} must be a nonempty string")
    return value


def _integer(value: Any, where: str, *, positive: bool = False) -> int:
    if type(value) is not int or (positive and value <= 0):
        raise TradePlanSemanticError(f"{where} must be {'a positive ' if positive else 'an '}integer")
    return value


def _optional_metadata(data: dict[str, Any], where: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if "id" in data:
        out["id"] = _integer(data["id"], f"{where}.id")
    if "name" in data:
        out["name"] = _name(data["name"], f"{where}.name")
    return out


class ExpressionCompiler:
    """Build a typed, pure expression tree, including legacy position aliases."""

    OPERATORS = frozenset({
        "AND", "OR", "NOT", "=", "==", "!=", "<", "<=", ">", ">=",
        "+", "-", "*", "/",
    })

    def compile(self, raw: Any) -> Expression:
        if type(raw) in (str, int, float, bool) or raw is None:
            return Literal(raw)
        data = _map(raw, "expression")
        if "ref" in data:
            _keys(data, {"ref"}, "reference")
            reference = _name(data["ref"], "reference")
            if reference.startswith("POSITION."):
                fields = reference.removeprefix("POSITION.").split(".")
                reference = "positions." + fields[0] + (
                    "." + ".".join(fields[1:]) if len(fields) > 1
                    else ".quantity"
                )
            return Reference(reference)
        _keys(data, {"op", "args"}, "expression")
        op = _name(data.get("op"), "expression.op").upper()
        if op not in self.OPERATORS:
            raise TradePlanSemanticError(f"Unsupported operator {op!r}")
        args = data.get("args", [])
        if type(args) is not list:
            raise TradePlanSemanticError("expression.args must be a list")
        if op == "*" and not args:
            return Operation("*", ())
        expected = 1 if op == "NOT" else 2
        if len(args) != expected:
            raise TradePlanSemanticError(f"{op} requires {expected} operands")
        return Operation(op, tuple(self.compile(item) for item in args))


class ActionCompiler:
    """Construct stateless typed actions with mandatory explicit repetition."""

    def __init__(self, expressions: ExpressionCompiler | None = None):
        self.expressions = expressions or ExpressionCompiler()

    def _order(self, raw: Any) -> OrderSpec:
        data = _map(raw, "order")
        _keys(data, {"type", "tif", "limit_price", "stop_price", "price_effect"}, "order")
        try:
            kind = OrderKind(_name(data.get("type", "MARKET"), "order.type").upper())
            tif = TimeInForce(_name(data.get("tif", "DAY"), "order.tif").upper())
            effect = (PriceEffect(_name(data["price_effect"], "price_effect").upper())
                      if "price_effect" in data else None)
        except ValueError as exc:
            raise TradePlanSemanticError(f"Unsupported order setting: {exc}") from exc
        return OrderSpec(
            kind=kind, tif=tif, price_effect=effect,
            limit_price=self.expressions.compile(data["limit_price"]) if "limit_price" in data else None,
            stop_price=self.expressions.compile(data["stop_price"]) if "stop_price" in data else None,
        )

    def compile(self, raw: Any) -> Action:
        data = _map(raw, "action")
        verb = _name(data.get("action"), "action.action").upper()
        if verb == "ADVANCE":
            _keys(data, {"action"}, "ADVANCE")
            return Advance()
        meta = _optional_metadata(data, verb)
        if "repeat" not in data:
            raise TradePlanSemanticError(f"{verb} requires explicit repeat")
        try:
            repeat = Repeat(_name(data["repeat"], f"{verb}.repeat").upper())
        except ValueError as exc:
            raise TradePlanSemanticError(f"{verb}: unsupported repeat policy") from exc
        meta["repeat"] = repeat
        if verb in {"BUY", "SELL", "OPEN", "CLOSE"}:
            _keys(data, {"action", "id", "name", "repeat", "target",
                         "order", "sizing", "quantity"}, verb)
            target = _name(data.get("target"), f"{verb}.target")
            cls = {"BUY": Buy, "SELL": Sell, "OPEN": Open, "CLOSE": Close}[verb]
            return cls(
                target=target,
                order=self._order(data.get("order", {"type": "MARKET", "tif": "DAY"})),
                sizing=_integer(data["sizing"], f"{verb}.sizing", positive=True)
                if "sizing" in data else None,
                quantity=_integer(data["quantity"], f"{verb}.quantity", positive=True)
                if "quantity" in data else None,
                **meta,
            )
        if verb == "CANCEL":
            _keys(data, {"action", "id", "name", "repeat", "target", "scope"}, "CANCEL")
            try:
                scope = CancelScope(_name(data.get("scope", "PLAN_POSITION"), "CANCEL.scope"))
            except ValueError as exc:
                raise TradePlanSemanticError("Unsupported cancel scope") from exc
            return Cancel(target=_name(data.get("target"), "CANCEL.target"), scope=scope, **meta)
        if verb == "LOG":
            _keys(data, {"action", "id", "name", "repeat", "message"}, "LOG")
            return Log(message=_name(data.get("message"), "LOG.message"), **meta)
        raise TradePlanSemanticError(f"Unsupported action {verb!r}")


class StrategyCompiler:
    """Marshal complete strategy documents, resolving entry and position aliases."""

    def __init__(self, resolver: ContractResolver | None = None):
        self.resolver = resolver
        self.expressions = ExpressionCompiler()
        self.actions = ActionCompiler(self.expressions)

    def _positions(self, raw: Any) -> dict[str, PositionDefinition]:
        positions = _map(raw, "strategy.positions")
        if not positions:
            raise TradePlanSemanticError("strategy.positions must not be empty")
        out: dict[str, PositionDefinition] = {}
        for alias, item in positions.items():
            alias = _name(alias, "position alias")
            data = _map(item, f"position {alias}")
            kind = _name(data.get("type"), f"{alias}.type").upper()
            if kind == "EQUITY":
                _keys(data, {"type", "symbol"}, f"position {alias}")
                out[alias] = EquityPosition(alias=alias, symbol=Equity(
                    _name(data.get("symbol"), f"{alias}.symbol")
                ))
            elif kind == "OPTIONS":
                _keys(data, {"type", "legs"}, f"position {alias}")
                raw_legs = data.get("legs")
                if type(raw_legs) is not list or not raw_legs:
                    raise TradePlanSemanticError(f"{alias}.legs must be a nonempty list")
                if self.resolver is None:
                    raise TradePlanSemanticError(
                        f"{alias}: options require an injected ContractResolver"
                    )
                legs: list[OptionLeg] = []
                for idx, raw_leg in enumerate(raw_legs):
                    leg = _map(raw_leg, f"{alias}.legs[{idx}]")
                    _keys(leg, {"side", "symbol", "ratio"}, f"{alias}.legs[{idx}]")
                    try:
                        side = LegSide(_name(leg.get("side"), "option side").upper())
                    except ValueError as exc:
                        raise TradePlanSemanticError(f"{alias}: invalid option side") from exc
                    symbol = _name(leg.get("symbol"), "option symbol")
                    try:
                        option = self.resolver.resolve(symbol)
                    except ContractResolutionError as exc:
                        raise TradePlanSemanticError(
                            f"Cannot resolve {symbol!r}: {exc}"
                        ) from exc
                    legs.append(OptionLeg(
                        contract=option, side=side,
                        ratio=_integer(leg.get("ratio", 1), "ratio", positive=True),
                    ))
                out[alias] = OptionsPosition(alias=alias, legs=tuple(legs))
            else:
                raise TradePlanSemanticError(f"{alias}: unsupported position type {kind!r}")
        return out

    def _streams(self, raw: Any) -> tuple[Stream, ...]:
        streams = _map(raw, "strategy.streams")
        result = []
        for alias, item in streams.items():
            spec = _map(item, f"stream {alias}")
            _keys(spec, {"source", "timeframe", "warmup_bars"}, f"stream {alias}")
            result.append(Stream(
                alias=_name(alias, "stream alias"),
                source=_name(spec.get("source"), "stream.source"),
                timeframe=_name(spec.get("timeframe"), "stream.timeframe"),
                warmup_bars=spec.get("warmup_bars"),
            ))
        return tuple(result)

    def compile(self, document: Mapping[str, Any]) -> Strategy:
        root = _map(document, "document")
        if "plan" in root:
            raise TradePlanSemanticError(
                "Legacy plan.blocks/then.next is removed; use strategy.steps with rules/actions"
            )
        _keys(root, {"strategy"}, "document")
        data = _map(root.get("strategy"), "strategy")
        _keys(data, {"id", "name", "version", "streams", "positions", "entry",
                     "steps", "parameters"}, "strategy")
        raw_steps = _map(data.get("steps"), "strategy.steps")
        if not raw_steps:
            raise TradePlanSemanticError("strategy.steps cannot be empty")
        steps: dict[str, StrategyStep] = {}
        for key, value in raw_steps.items():
            key = _name(key, "step key")
            spec = _map(value, f"step {key}")
            _keys(spec, {"id", "name", "destination", "rules"}, f"step {key}")
            raw_rules = spec.get("rules")
            if type(raw_rules) is not list:
                raise TradePlanSemanticError(f"{key}.rules must be a list")
            rules = []
            for idx, raw_rule in enumerate(raw_rules):
                item = _map(raw_rule, f"{key}.rules[{idx}]")
                _keys(item, {"id", "name", "when", "actions"}, "rule")
                if "when" not in item:
                    raise TradePlanSemanticError(f"{key}.rules[{idx}] is missing when")
                raw_actions = item.get("actions")
                if type(raw_actions) is not list or not raw_actions:
                    raise TradePlanSemanticError(f"{key}.rules[{idx}].actions must be a nonempty list")
                rules.append(Rule(
                    condition=self.expressions.compile(item["when"]),
                    actions=tuple(self.actions.compile(action) for action in raw_actions),
                    **_optional_metadata(item, f"{key}.rules[{idx}]"),
                ))
            steps[key] = StrategyStep(
                key=key, rules=tuple(rules),
                destination=_name(spec["destination"], f"{key}.destination")
                if "destination" in spec else None,
                **_optional_metadata(spec, f"step {key}"),
            )
        entry_name = _name(data.get("entry"), "strategy.entry")
        if entry_name not in steps:
            raise TradePlanSemanticError(f"Unknown strategy.entry {entry_name!r}")
        version = data.get("version", 1)
        _integer(version, "strategy.version")
        parameters = _map(data.get("parameters", {}), "parameters")
        strategy = Strategy(
            id=_name(data.get("id"), "strategy.id"),
            name=_name(data.get("name"), "strategy.name"),
            version=version,
            entry=steps[entry_name], steps=steps,
            positions=self._positions(data.get("positions")),
            streams=self._streams(data.get("streams", {})),
            parameters=parameters,
        )
        return strategy
