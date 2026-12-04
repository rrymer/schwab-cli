"""Resolve option contracts from identifiers and authoritative metadata.

OCC-style symbols encode date, right, strike, but not multiplier, exercise
convention, settlement timestamp, or underlying contract mapping.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date
from decimal import Decimal, InvalidOperation

from tradeplans.strategy.contracts import Option, OptionRight


class ContractResolutionError(ValueError):
    """A contract identifier cannot be validated against authoritative terms."""


_OPTION_SYMBOL = re.compile(r"^([A-Z0-9.]{1,6}) *([0-9]{6})([CP])([0-9]{8})$")


def decompose_option_symbol(symbol: str) -> tuple[str, OptionRight, Decimal, date]:
    """Return OCC root (not necessarily underlying), right, strike, expiration date."""
    match = _OPTION_SYMBOL.fullmatch(symbol) if isinstance(symbol, str) else None
    if match is None:
        raise ContractResolutionError("Unsupported option contract symbol")
    root, encoded, side, raw_strike = match.groups()
    if len(root) < 6 and " " not in symbol:
        raise ContractResolutionError("Option root requires padding")
    try:
        expiry = date(2000 + int(encoded[:2]), int(encoded[2:4]), int(encoded[4:6]))
    except ValueError as exc:
        raise ContractResolutionError("Invalid expiration encoded by option symbol") from exc
    strike = Decimal(raw_strike) / 1000
    if strike <= 0:
        raise ContractResolutionError("Invalid strike encoded by option symbol")
    return root, OptionRight.CALL if side == "C" else OptionRight.PUT, strike, expiry


def compose_option_symbol(root: str, right: str, strike, expiration: str) -> str:
    """Compose the canonical 21-character OCC identifier without inferring contract terms."""
    # Existing resolver accepts roots with trailing padding. A six-character
    # root has no padding in the canonical OCC representation.
    if not isinstance(root, str) or not re.fullmatch(r"[A-Z0-9.]{1,6}", root):
        raise ContractResolutionError("Invalid option root")
    if not isinstance(right, str) or right.upper() not in {"CALL", "PUT"}:
        raise ContractResolutionError("Option right must be CALL or PUT")
    if type(strike) not in (str, int, float, Decimal):
        raise ContractResolutionError("Invalid option strike")
    try:
        value = Decimal(str(strike))
        if not value.is_finite() or not 0 < value <= Decimal("99999.999"):
            raise ValueError("Strike out of range")
        scaled = value * 1000
        if scaled != scaled.to_integral_value():
            raise ValueError("Strike must be exact to thousandths")
        if type(expiration) is not str or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", expiration):
            raise ValueError("Expiration must be YYYY-MM-DD")
        expiry = date.fromisoformat(expiration)
        if not 2000 <= expiry.year <= 2099:
            raise ValueError("Expiration year out of range")
    except (InvalidOperation, ValueError, OverflowError) as exc:
        raise ContractResolutionError("Invalid strike or expiration") from exc
    return f"{root:6s}{expiry:%y%m%d}{right.upper()[0]}{int(scaled):08d}"


class ContractResolver:
    """Validate symbol fields against an injected metadata lookup.

    The lookup may use offline fixtures or a future broker adapter.
    This resolver neither fetches quotes nor submits orders.
    """

    def __init__(self, lookup: Callable[[str], Option | None]):
        if not callable(lookup):
            raise TypeError("ContractResolver requires a callable lookup")
        self._lookup = lookup

    def resolve(self, symbol: str) -> Option:
        if type(symbol) is not str or not symbol.strip():
            raise ContractResolutionError("Option symbol must be a nonempty string")
        _root, expected, strike, expiry = decompose_option_symbol(symbol)
        try:
            contract = self._lookup(symbol)
        except ContractResolutionError:
            raise
        except Exception as exc:
            raise ContractResolutionError(f"Metadata lookup failed for {symbol!r}") from exc
        if contract is None:
            raise ContractResolutionError(f"Unresolved option contract: {symbol!r}")
        if not isinstance(contract, Option):
            raise ContractResolutionError("Metadata lookup must return an Option")
        if contract.name != symbol:
            raise ContractResolutionError("Metadata symbol conflicts with option symbol")
        if contract.expiration.date() != expiry:
            raise ContractResolutionError("Metadata expiration conflicts with option symbol")
        if contract.strike != strike:
            raise ContractResolutionError("Metadata strike conflicts with option symbol")
        if contract.right != expected:
            raise ContractResolutionError("Metadata right conflicts with option symbol")
        return contract
