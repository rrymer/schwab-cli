"""Pure compilation of YAML data into the immutable TradePlan hierarchy.

The pipeline is ExpressionCompiler -> ActionCompiler -> StrategyCompiler.
It only creates definitions. Market observations, broker instructions, execution
state, repeat eligibility and journal events are *never* handled here.
"""
from __future__ import annotations

from typing import Any, Mapping, TypeVar

from tradeplans.strategy.contracts import Equity, Expression, Literal, Operation, Reference, Stream
from tradeplans.strategy.core import (
    Action, Adopt, Advance, Buy, Cancel, CancelScope, Close, EquityPosition,
    LegSide, Log, OnFailure, Open, OptionLeg, OptionsPosition, OrderKind, OrderSpec,
    PositionDefinition, PriceEffect, Repeat, Rule, Sell, Strategy, StrategyStep,
    TimeInForce,
)
from tradeplans.strategy.resolver import ContractResolutionError, ContractResolver, compose_option_symbol


class TradePlanSemanticError(ValueError):
    """The document cannot be represented by the supported strategy model."""


_Enum = TypeVar("_Enum")


def _mapping(value: Any, path: str) -> dict[str, Any]:
    if type(value) is not dict:
        raise TradePlanSemanticError(f"{path}: expected a mapping")
    return value


def _fields(data: Mapping[str, Any], allowed: set[str], path: str) -> None:
    unexpected = set(data) - allowed
    if unexpected:
        raise TradePlanSemanticError(
            f"{path}: unsupported fields {sorted(unexpected)}"
        )


def _text(value: Any, path: str) -> str:
    if type(value) is not str or not value.strip():
        raise TradePlanSemanticError(f"{path}: expected a nonempty string")
    return value


def _integer(value: Any, path: str, *, min_value: int | None = None) -> int:
    if type(value) is not int or (min_value is not None and value < min_value):
        description = (
            "an integer" if min_value is None else f"an integer >= {min_value}"
        )
        raise TradePlanSemanticError(f"{path}: expected {description}")
    return value


def _sequence(value: Any, path: str, *, empty: bool = False) -> list[Any]:
    if type(value) is not list or (not empty and not value):
        requirement = "a list" if empty else "a nonempty list"
        raise TradePlanSemanticError(f"{path}: expected {requirement}")
    return value


def _enum(enum_type: type[_Enum], value: Any, path: str) -> _Enum:
    text = _text(value, path).upper()
    try:
        return enum_type(text)
    except ValueError as exc:
        raise TradePlanSemanticError(
            f"{path}: unsupported value {value!r}"
        ) from exc


def _metadata(data: Mapping[str, Any], path: str) -> dict[str, Any]:
    metadata: dict[str, Any] = {}
    if "id" in data:
        metadata["id"] = _integer(data["id"], f"{path}.id")
    if "name" in data:
        metadata["name"] = _text(data["name"], f"{path}.name")
    return metadata


class ExpressionCompiler:
    """Compile expressions without evaluating them or looking up data."""

    _OPERATORS = frozenset({
        "AND", "OR", "NOT", "=", "==", "!=", "<", "<=", ">", ">=",
        "+", "-", "*", "/", "MIN", "MAX",
    })

    def compile(self, value: Any, *, path: str = "expression") -> Expression:
        if value is None or type(value) in (str, int, float, bool):
            return Literal(value)

        data = _mapping(value, path)
        if "ref" in data:
            _fields(data, {"ref"}, path)
            name = _text(data["ref"], f"{path}.ref")
            if name.startswith("POSITION."):
                suffix = name.removeprefix("POSITION.")
                if not suffix or any(not part for part in suffix.split(".")):
                    raise TradePlanSemanticError(f"{path}.ref: invalid position path")
                name = "positions." + (
                    suffix if "." in suffix else suffix + ".quantity"
                )
            return Reference(name)

        _fields(data, {"op", "args"}, path)
        operator = _text(data.get("op"), f"{path}.op").upper()
        if operator not in self._OPERATORS:
            raise TradePlanSemanticError(
                f"{path}: unsupported operator {operator!r}"
            )
        args = data.get("args", [])
        if type(args) is not list:
            raise TradePlanSemanticError(f"{path}.args: expected a list")

        if operator == "*" and not args:
            return Operation("*", ())  # Explicit unconditional predicate.

        arity = 1 if operator == "NOT" else 2
        if len(args) != arity:
            raise TradePlanSemanticError(
                f"{path}: {operator} requires {arity} operand(s)"
            )
        return Operation(
            operator,
            tuple(self.compile(arg, path=f"{path}.args[{i}]")
                  for i, arg in enumerate(args)),
        )


class ActionCompiler:
    """Marshal only supported, stateless Action definitions."""

    _TRADES = {"BUY": Buy, "SELL": Sell, "OPEN": Open, "CLOSE": Close}
    _ACTION_FIELDS = {"action", "id", "name", "on_failure"}
    _TRADE_FIELDS = _ACTION_FIELDS | {"target", "order", "sizing", "quantity"}

    def __init__(self, expressions: ExpressionCompiler | None = None):
        self.expressions = expressions if expressions is not None else ExpressionCompiler()

    def _quantity(self, value: Any, path: str) -> int | Expression:
        # Preserve the existing integer API; mappings compile to expressions.
        if isinstance(value, dict):
            return self.expressions.compile(value, path=path)
        return _integer(value, path, min_value=1)

    def _order(self, value: Any, path: str) -> OrderSpec:
        data = _mapping(value, path)
        _fields(data, {"type", "tif", "limit_price", "stop_price", "price_effect"}, path)
        kind = _enum(OrderKind, data.get("type", "MARKET"), f"{path}.type")
        tif = _enum(TimeInForce, data.get("tif", "DAY"), f"{path}.tif")
        effect = (
            _enum(PriceEffect, data["price_effect"], f"{path}.price_effect")
            if "price_effect" in data else None
        )
        return OrderSpec(
            kind=kind,
            tif=tif,
            price_effect=effect,
            limit_price=(
                self.expressions.compile(data["limit_price"], path=f"{path}.limit_price")
                if "limit_price" in data else None
            ),
            stop_price=(
                self.expressions.compile(data["stop_price"], path=f"{path}.stop_price")
                if "stop_price" in data else None
            ),
        )

    def compile(self, value: Any, *, path: str = "action") -> Action:
        """Compile the definition and attach its registered runtime command."""
        from tradeplans.execution.action import bind_action

        return bind_action(self._compile(value, path=path))

    def _compile(self, value: Any, *, path: str) -> Action:
        data = _mapping(value, path)
        verb = _text(data.get("action"), f"{path}.action").upper()

        if verb == "ADVANCE":
            _fields(data, {"action"}, path)
            return Advance()

        metadata = _metadata(data, path)
        metadata["on_failure"] = _enum(
            OnFailure, data.get("on_failure", "SUSPEND"), f"{path}.on_failure"
        )

        if verb in self._TRADES:
            _fields(data, self._TRADE_FIELDS, path)
            return self._TRADES[verb](
                target=_text(data.get("target"), f"{path}.target"),
                order=self._order(
                    data.get("order", {"type": "MARKET", "tif": "DAY"}),
                    f"{path}.order",
                ),
                sizing=(
                    self._quantity(data["sizing"], f"{path}.sizing")
                    if "sizing" in data else None
                ),
                quantity=(
                    self._quantity(data["quantity"], f"{path}.quantity")
                    if "quantity" in data else None
                ),
                **metadata,
            )

        if verb == "ADOPT":
            _fields(data, self._ACTION_FIELDS | {"target", "quantity"}, path)
            return Adopt(target=_text(data.get("target"), f"{path}.target"),
                         quantity=self._quantity(data.get("quantity"), f"{path}.quantity"),
                         **metadata)

        if verb == "CANCEL":
            _fields(data, self._ACTION_FIELDS | {"target", "scope"}, path)
            return Cancel(
                target=_text(data.get("target"), f"{path}.target"),
                scope=_enum(
                    CancelScope, data.get("scope", "PLAN_POSITION"), f"{path}.scope"
                ),
                **metadata,
            )

        if verb == "LOG":
            _fields(data, self._ACTION_FIELDS | {"message"}, path)
            return Log(message=_text(data.get("message"), f"{path}.message"), **metadata)

        raise TradePlanSemanticError(f"{path}: unsupported action {verb!r}")


class StrategyCompiler:
    """Compile a complete Strategy -> Steps -> Rules -> Actions hierarchy."""

    def __init__(self, resolver: ContractResolver | None = None):
        self.resolver = resolver
        self.expressions = ExpressionCompiler()
        self.actions = ActionCompiler(self.expressions)

    def _streams(self, value: Any) -> tuple[Stream, ...]:
        source = _mapping(value, "strategy.streams")
        streams: list[Stream] = []
        for alias, entry in source.items():
            path = f"strategy.streams.{alias}"
            spec = _mapping(entry, path)
            _fields(spec, {"source", "timeframe", "warmup_bars"}, path)
            streams.append(Stream(
                alias=_text(alias, "stream alias"),
                source=_text(spec.get("source"), f"{path}.source"),
                timeframe=_text(spec.get("timeframe"), f"{path}.timeframe"),
                warmup_bars=(
                    _integer(spec["warmup_bars"], f"{path}.warmup_bars", min_value=0)
                    if "warmup_bars" in spec else None
                ),
            ))
        return tuple(streams)

    def _positions(self, value: Any) -> dict[str, PositionDefinition]:
        source = _mapping(value, "strategy.positions")
        if not source:
            raise TradePlanSemanticError("strategy.positions: expected declarations")

        positions: dict[str, PositionDefinition] = {}
        for alias, entry in source.items():
            alias = _text(alias, "position alias")
            path = f"strategy.positions.{alias}"
            spec = _mapping(entry, path)
            kind = _text(spec.get("type"), f"{path}.type").upper()
            parameters = _mapping(spec.get("parameters", {}), f"{path}.parameters")
            if kind == "EQUITY":
                _fields(spec, {"type", "symbol", "parameters"}, path)
                positions[alias] = EquityPosition(
                    alias=alias, parameters=parameters,
                    symbol=Equity(_text(spec.get("symbol"), f"{path}.symbol")),
                )
            elif kind == "OPTIONS":
                _fields(spec, {"type", "legs", "parameters"}, path)
                legs = _sequence(spec.get("legs"), f"{path}.legs")
                if self.resolver is None:
                    raise TradePlanSemanticError(
                        f"{path}: requires an injected ContractResolver"
                    )
                position_legs: list[OptionLeg] = []
                for index, raw in enumerate(legs):
                    leg_path = f"{path}.legs[{index}]"
                    data = _mapping(raw, leg_path)
                    _fields(data, {"side", "symbol", "ratio", "name", "parameters",
                                   "underlying", "right", "strike", "expiration", "root"}, leg_path)
                    side = _enum(LegSide, data.get("side"), f"{leg_path}.side")
                    structured = {"underlying", "right", "strike", "expiration", "root"}
                    if "symbol" in data:
                        if structured & data.keys():
                            raise TradePlanSemanticError(f"{leg_path}: use symbol OR structured contract fields")
                        symbol = _text(data["symbol"], f"{leg_path}.symbol")
                    else:
                        if not (structured - {"root"}) <= data.keys():
                            raise TradePlanSemanticError(f"{leg_path}: underlying, right, strike and expiration required")
                        symbol = compose_option_symbol(data.get("root", data["underlying"]),
                                                       data["right"], data["strike"], data["expiration"])
                    ratio = _integer(
                        data.get("ratio", 1), f"{leg_path}.ratio", min_value=1
                    )
                    try:
                        contract = self.resolver.resolve(symbol)
                    except ContractResolutionError as exc:
                        raise TradePlanSemanticError(
                            f"{leg_path}: could not resolve {symbol!r}: {exc}"
                        ) from exc
                    if "underlying" in data and contract.underlying.name != data["underlying"]:
                        raise TradePlanSemanticError(f"{leg_path}: resolved underlying differs from declaration")
                    position_legs.append(OptionLeg(contract, side, ratio,
                        name=_text(data["name"], f"{leg_path}.name") if "name" in data else None,
                        parameters=_mapping(data.get("parameters", {}), f"{leg_path}.parameters")))
                positions[alias] = OptionsPosition(
                    alias=alias, legs=tuple(position_legs), parameters=parameters
                )
            else:
                raise TradePlanSemanticError(
                    f"{path}.type: unsupported position type {kind!r}"
                )
        return positions

    def _steps(self, value: Any) -> dict[str, StrategyStep]:
        source = _mapping(value, "strategy.steps")
        if not source:
            raise TradePlanSemanticError("strategy.steps: expected at least one step")
        steps: dict[str, StrategyStep] = {}
        for key, entry in source.items():
            key = _text(key, "step key")
            path = f"strategy.steps.{key}"
            spec = _mapping(entry, path)
            _fields(spec, {"id", "name", "destination", "rules"}, path)
            rules: list[Rule] = []
            for i, raw_rule in enumerate(
                _sequence(spec.get("rules"), f"{path}.rules", empty=True)
            ):
                rule_path = f"{path}.rules[{i}]"
                data = _mapping(raw_rule, rule_path)
                _fields(data, {"id", "name", "when", "repeat", "actions"}, rule_path)
                if "repeat" not in data:
                    raise TradePlanSemanticError(f"{rule_path}: rule requires explicit repeat")
                if "when" not in data:
                    raise TradePlanSemanticError(f"{rule_path}: missing when")
                actions = tuple(
                    self.actions.compile(action, path=f"{rule_path}.actions[{j}]")
                    for j, action in enumerate(
                        _sequence(data.get("actions"), f"{rule_path}.actions")
                    )
                )
                rules.append(Rule(
                    condition=self.expressions.compile(
                        data["when"], path=f"{rule_path}.when"
                    ),
                    actions=actions,
                    repeat=_enum(Repeat, data["repeat"], f"{rule_path}.repeat"),
                    **_metadata(data, rule_path),
                ))
            steps[key] = StrategyStep(
                key=key,
                destination=(
                    _text(spec["destination"], f"{path}.destination")
                    if "destination" in spec else None
                ),
                rules=tuple(rules),
                **_metadata(spec, path),
            )
        return steps

    def compile(self, document: Mapping[str, Any]) -> Strategy:
        root = _mapping(document, "document")
        if "plan" in root:
            raise TradePlanSemanticError(
                "Legacy plan.blocks/then.next is removed; "
                "use strategy.steps with ordered rules/actions"
            )
        _fields(root, {"strategy"}, "document")
        data = _mapping(root.get("strategy"), "strategy")
        _fields(
            data,
            {"id", "name", "version", "streams", "positions", "entry",
             "steps", "parameters"},
            "strategy",
        )
        # Complete the hierarchy in declaration order before resolving entry.
        steps = self._steps(data.get("steps"))
        entry = _text(data.get("entry"), "strategy.entry")
        if entry not in steps:
            raise TradePlanSemanticError(
                f"strategy.entry: unknown step {entry!r}"
            )
        parameters = _mapping(data.get("parameters", {}), "strategy.parameters")
        return Strategy(
            id=_text(data.get("id"), "strategy.id"),
            name=_text(data.get("name"), "strategy.name"),
            version=_integer(data.get("version", 1), "strategy.version", min_value=0),
            streams=self._streams(data.get("streams", {})),
            positions=self._positions(data.get("positions")),
            steps=steps,
            entry=steps[entry],
            parameters=parameters,
        )
