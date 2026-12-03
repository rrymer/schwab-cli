"""Resolve option contracts from identifiers and authoritative metadata.

OCC-style symbols encode date, right, strike, but not multiplier, exercise
convention, settlement timestamp, or underlying contract mapping.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date
from decimal import Decimal

from tradeplans.strategy.contracts import Option, OptionRight


class ContractResolutionError(ValueError):
    """A contract identifier cannot be validated against authoritative terms."""


_OPTION_SYMBOL = re.compile(r"^([A-Z0-9.]{1,6}) +([0-9]{6})([CP])([0-9]{8})$")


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
        match = _OPTION_SYMBOL.fullmatch(symbol)
        if match is None:
            raise ContractResolutionError(f"Unsupported option contract symbol: {symbol!r}")
        _root, encoded_date, side, encoded_strike = match.groups()
        try:
            expiry = date(2000 + int(encoded_date[:2]), int(encoded_date[2:4]),
                          int(encoded_date[4:6]))
        except ValueError as exc:
            raise ContractResolutionError("Invalid expiration encoded by option symbol") from exc
        strike = Decimal(encoded_strike) / Decimal("1000")
        if strike <= 0:
            raise ContractResolutionError("Invalid strike encoded by option symbol")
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
        expected = OptionRight.CALL if side == "C" else OptionRight.PUT
        if contract.right != expected:
            raise ContractResolutionError("Metadata right conflicts with option symbol")
        return contract
