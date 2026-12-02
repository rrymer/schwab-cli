"""Immutable broker-neutral order-building requests.

Construction is pure. A trusted, injected broker factory turns these requests
into concrete Order handles with durable reservations and broker reconciliation.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from ..tradeplans.core import (
    Cancel, CancelScope, PositionDefinition, PriceEffect, Trade,
    OrderKind, TimeInForce,
)


@dataclass(frozen=True, kw_only=True)
class OrderRequest:
    """Resolved strategy intent, not a Schwab payload or live order.

    `quantity=None` on CLOSE deliberately requires the broker adapter to
    reconcile remaining strategy-owned exposure; it must never infer quantity
    from the broker account's aggregate holdings.
    """

    action: Trade | Cancel
    position: PositionDefinition
    quantity: int | None = None
    kind: OrderKind | None = None
    tif: TimeInForce | None = None
    limit_price: Decimal | None = None
    stop_price: Decimal | None = None
    price_effect: PriceEffect | None = None
    cancel_scope: CancelScope | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.action, (Trade, Cancel)):
            raise TypeError("OrderRequest requires a trade or cancellation")
        if not isinstance(self.position, PositionDefinition):
            raise TypeError("OrderRequest requires a declared position")
        if self.position.alias != self.action.target:
            raise ValueError("Order target must match declared position alias")
        if isinstance(self.action, Cancel):
            if any(value is not None for value in (
                self.quantity, self.kind, self.tif, self.limit_price,
                self.stop_price, self.price_effect,
            )):
                raise ValueError("Cancellation must not contain a new trade instruction")
            if self.cancel_scope is not self.action.scope:
                raise ValueError("Cancellation scope must match source action")
        else:
            if self.kind is not self.action.order.kind or self.tif is not self.action.order.tif:
                raise ValueError("Trade order type and duration must match source action")
            if self.cancel_scope is not None:
                raise ValueError("Trade cannot have a cancellation scope")
            if self.quantity is not None and (type(self.quantity) is not int or self.quantity <= 0):
                raise ValueError("Order quantity must be a positive integer")
            for price in (self.limit_price, self.stop_price):
                if price is not None and (not isinstance(price, Decimal) or
                                          not price.is_finite() or price <= 0):
                    raise ValueError("Resolved order prices must be finite and positive")
