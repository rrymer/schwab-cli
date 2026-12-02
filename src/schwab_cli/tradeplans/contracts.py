"""TradePlan immutable expression, symbol, and market-stream contracts.

These are *Python* interfaces, not qkt's Kotlin AST or a supported qkt parser.
Loading, interpreting, validating, evaluating and submitting are separate
capabilities. Importing this module performs no I/O.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Any, Mapping


# The semantic tree contains data, not arbitrary callables or executable code.
# Python's native dict/list/scalar types are the interchange format.


class Expression(ABC):
    """Pure syntax for a value or condition; evaluation belongs to a runtime."""

    @abstractmethod
    def references(self) -> frozenset[str]:
        """Return names referenced by this expression without evaluating them."""


@dataclass(frozen=True)
class Literal(Expression):
    value: str | int | float | bool | None

    def references(self) -> frozenset[str]:
        return frozenset()


@dataclass(frozen=True)
class Reference(Expression):
    """Examples: asset.close, ACCOUNT.equity, POSITION.asset.qty."""

    name: str

    def __post_init__(self) -> None:
        if not self.name or not self.name.strip():
            raise ValueError("Reference name cannot be empty")

    def references(self) -> frozenset[str]:
        return frozenset((self.name,))


@dataclass(frozen=True)
class Symbol(Reference):
    """Explicit tradable instrument identity, as distinct from a data reference."""


@dataclass(frozen=True)
class Equity(Symbol):
    """An equity-traded instrument, including shares of ETFs."""


@dataclass(frozen=True)
class Option(Symbol):
    """Immutable option terms. Related categorical values live on Option."""

    class Right(str, Enum):
        CALL = "CALL"
        PUT = "PUT"

    class Settlement(str, Enum):
        CASH = "CASH"
        PHYSICAL = "PHYSICAL"

    class Exercise(str, Enum):
        AMERICAN = "AMERICAN"
        EUROPEAN = "EUROPEAN"

    underlying: Symbol
    expiration: datetime
    strike: Decimal
    right: Option.Right
    multiplier: Decimal
    settlement_type: Option.Settlement
    exercise_type: Option.Exercise

    def __post_init__(self) -> None:
        super().__post_init__()
        if not isinstance(self.underlying, Symbol):
            raise TypeError("Option underlying must be a Symbol")
        if not isinstance(self.expiration, datetime):
            raise TypeError("Option expiration must be a datetime")
        if self.expiration.tzinfo is None or self.expiration.utcoffset() is None:
            raise ValueError("Option expiration must be timezone-aware")
        if not isinstance(self.strike, Decimal) or not self.strike.is_finite() or self.strike <= 0:
            raise ValueError("Option strike must be a positive finite Decimal")
        if not isinstance(self.multiplier, Decimal) or not self.multiplier.is_finite() or self.multiplier <= 0:
            raise ValueError("Option multiplier must be a positive finite Decimal")
        if not isinstance(self.right, Option.Right):
            raise TypeError("Option right must be an Option.Right")
        if not isinstance(self.settlement_type, Option.Settlement):
            raise TypeError("Option settlement_type must be an Option.Settlement")
        if not isinstance(self.exercise_type, Option.Exercise):
            raise TypeError("Option exercise_type must be an Option.Exercise")

    def dte(self, as_of: datetime) -> float:
        """Fractional calendar days to expiration from an explicit instant."""
        if not isinstance(as_of, datetime):
            raise TypeError("as_of must be a datetime")
        if as_of.tzinfo is None or as_of.utcoffset() is None:
            raise ValueError("as_of must be timezone-aware")
        return (self.expiration - as_of).total_seconds() / 86400


# Preserve existing imports while callers migrate to Option.Right, etc.
OptionRight = Option.Right
SettlementType = Option.Settlement
ExerciseType = Option.Exercise


@dataclass(frozen=True)
class Operation(Expression):
    """An operator or function call; no operator is executed during construction."""

    name: str
    operands: tuple[Expression, ...]

    def __post_init__(self) -> None:
        if not self.name or not self.name.strip():
            raise ValueError("Operation name cannot be empty")
        if not all(isinstance(item, Expression) for item in self.operands):
            raise TypeError("Operation operands must be Expressions")

    def references(self) -> frozenset[str]:
        return frozenset().union(*(item.references() for item in self.operands))



@dataclass(frozen=True)
class Stream:
    """A named observation source, independent of position ownership."""
    alias: str
    source: str
    timeframe: str
    warmup_bars: int | None = None

    def __post_init__(self) -> None:
        if any(type(value) is not str or not value.strip()
               for value in (self.alias, self.source, self.timeframe)):
            raise ValueError("Stream fields must be nonempty strings")
        if self.warmup_bars is not None and (
            type(self.warmup_bars) is not int or self.warmup_bars < 0
        ):
            raise ValueError("warmup_bars must be a nonnegative integer")


class ConditionEvaluator(ABC):
    """Evaluate pure conditions against a supplied immutable snapshot."""

    @abstractmethod
    def evaluate(self, expression: Expression, context: Mapping[str, Any]) -> Any:
        """Evaluate without order submission or broker side effects."""
