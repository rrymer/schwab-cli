"""Broker-specific transport boundaries.

Transport implementations own account-bound HTTP requests, authentication,
response decoding and broker identifiers. They do not interpret strategy
actions, authorize reservations or decide whether an outcome is acceptable.

The concrete Schwab HTTP implementation is deferred. Importing this module
performs no network I/O. Transport tests should mock the HTTP and authentication
boundaries independently of order lifecycle tests.
"""
from __future__ import annotations

from typing import Any, Mapping, Protocol


class SchwabTransport(Protocol):
    """Account-bound Schwab transport; writes must never retry automatically."""

    def place_order(self, payload: Mapping[str, Any]) -> int: ...
    def get_order(self, order_id: int) -> Mapping[str, Any]: ...
    def cancel_order(self, order_id: int) -> None: ...
