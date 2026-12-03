"""Broker-neutral execution instructions and order lifecycle contracts."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from typing import Any, Mapping, TYPE_CHECKING
from tradeplans.strategy.core import Action, Trade, Cancel, PositionDefinition, OrderKind, TimeInForce, PriceEffect, CancelScope

if TYPE_CHECKING:
    from .state import Journal, StrategyEvent


class OrderStatus(str, Enum):
    """Normalized order lifecycle, independent of broker status vocabulary."""

    NEW = "NEW"
    PENDING_ACTIVATION = "PENDING_ACTIVATION"
    WORKING = "WORKING"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    PENDING_CANCEL = "PENDING_CANCEL"
    FILLED = "FILLED"
    REJECTED = "REJECTED"
    CANCELED = "CANCELED"
    EXPIRED = "EXPIRED"


@dataclass(frozen=True, kw_only=True)
class OrderInstruction:
    """Immutable, broker-neutral execution intent resolved from a strategy.

    Concrete Order implementations serialize this into broker-specific
    payloads. An unquantified CLOSE must reconcile strategy-owned exposure
    before submission, never infer it from aggregate account positions.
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
            raise TypeError("OrderInstruction requires a trade or cancellation")
        if not isinstance(self.position, PositionDefinition):
            raise TypeError("OrderInstruction requires a declared position")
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


class Order(ABC):
    """Broker-specific order handle with an enforced status interpretation.

    Broker subclasses supply state retrieval and normalize its status through
    _interpret_status(). The base get_status() never returns raw broker codes.
    """

    def __init__(self, *, journal: Journal) -> None:
        """Attach the same journal owned by the enclosing StrategyRunner."""
        self.journal = journal

    def emit_event(self, event: StrategyEvent) -> StrategyEvent:
        """Forward order lifecycle events through the shared journal boundary."""
        from tradeplans.execution.state import append_checked

        return append_checked(self.journal, event)

    @property
    def is_restored(self) -> bool:
        """True only for an already linked order restored from a journal."""
        return False

    @property
    @abstractmethod
    def source_action(self) -> Action:
        """Immutable strategy action that originated this order."""

    @abstractmethod
    def get_state(self) -> Mapping[str, Any]:
        """Retrieve one authoritative broker snapshot for this order."""

    @abstractmethod
    def _interpret_status(self, state: Mapping[str, Any]) -> OrderStatus:
        """Convert an authoritative broker snapshot to an OrderStatus."""

    def get_status(self) -> OrderStatus:
        """Read and normalize a broker status; unknown statuses fail closed."""
        state = self.get_state()
        if not isinstance(state, Mapping):
            raise TypeError("Broker order state must be a mapping")
        status = self._interpret_status(state)
        if not isinstance(status, OrderStatus):
            raise ValueError(f"Broker returned an invalid normalized status: {status!r}")
        return status

    @abstractmethod
    def reserve(self) -> None:
        """Durably reserve this invocation before any broker side effect."""

    @abstractmethod
    def submit(self) -> None:
        """Submit once; ambiguous responses must not trigger blind retries."""

    @abstractmethod
    def record_status(self, status: OrderStatus) -> None:
        """Persist observed broker status and fill evidence."""

    @abstractmethod
    def filled(self) -> None:
        """Persist completed fill reconciliation."""

    @abstractmethod
    def rejected(self) -> None:
        """Persist confirmed rejection."""

    @abstractmethod
    def closed(self) -> None:
        """Persist cancellation or expiration and any partial fills."""

    @abstractmethod
    def cancel(self) -> None:
        """Request cancellation; success does not imply canceled."""
