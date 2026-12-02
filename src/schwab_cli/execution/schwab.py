"""Schwab-specific order adapter. Construction performs no broker I/O."""
from __future__ import annotations

from copy import deepcopy
from typing import Any, Callable, Mapping, Protocol

from ..tradeplans.core import (
    Buy, Sell, Open, Close, Cancel, EquityPosition, OptionsPosition,
    LegSide, Order, OrderInstruction, OrderKind, OrderStatus, PriceEffect,
    TimeInForce,
)
from .broker import ExecutionContext, OwnershipResolver, ReservationJournal, OrderFactory
from .state import EventKind, Journal, StrategyEvent


class SchwabTransport(Protocol):
    """Account-bound transport; writes must never retry automatically."""
    def place_order(self, payload: Mapping[str, Any]) -> int: ...
    def get_order(self, order_id: int) -> Mapping[str, Any]: ...
    def cancel_order(self, order_id: int) -> None: ...


def build_payload(instruction: OrderInstruction, *, owned: int | None = None) -> dict:
    """Translate a resolved trade; option names must be exact Schwab symbols."""
    action, position = instruction.action, instruction.position
    quantity = instruction.quantity
    if isinstance(action, Cancel):
        raise ValueError("CANCEL is not a new order")
    if isinstance(action, Close):
        if type(owned) is not int or owned == 0:
            raise ValueError("CLOSE requires reconciled owned exposure")
        quantity = abs(owned) if quantity is None else quantity
        if quantity > abs(owned):
            raise ValueError("CLOSE exceeds owned exposure")
    if type(quantity) is not int or quantity <= 0:
        raise ValueError("Positive resolved quantity required")
    if instruction.tif not in (TimeInForce.DAY, TimeInForce.GTC):
        raise NotImplementedError("Unsupported Schwab duration")
    payload = {
        "session": "NORMAL",
        "duration": "DAY" if instruction.tif is TimeInForce.DAY else "GOOD_TILL_CANCEL",
        "orderType": instruction.kind.value,
        "orderStrategyType": "SINGLE",
    }
    for name, price, required in (
        ("price", instruction.limit_price, instruction.kind in (OrderKind.LIMIT, OrderKind.STOP_LIMIT)),
        ("stopPrice", instruction.stop_price, instruction.kind in (OrderKind.STOP, OrderKind.STOP_LIMIT)),
    ):
        if (price is not None) != required:
            raise ValueError("Missing or unexpected order price")
        if price is not None:
            payload[name] = format(price, "f")

    def leg(symbol: str, asset: str, side: str, units: int) -> dict:
        return {"instruction": side, "quantity": units,
                "instrument": {"symbol": symbol, "assetType": asset}}

    if isinstance(position, EquityPosition):
        if instruction.price_effect is not None:
            raise ValueError("Net price effect is not an equity order attribute")
        if isinstance(action, Buy):
            side = "BUY"
        elif isinstance(action, Sell):
            side = "SELL"
        elif isinstance(action, Close):
            side = "SELL" if owned > 0 else "BUY_TO_COVER"
        else:
            raise ValueError("Unsupported equity action")
        legs = [leg(position.symbol.name, "EQUITY", side, quantity)]
    elif isinstance(position, OptionsPosition) and isinstance(action, (Open, Close)):
        if isinstance(action, Close) and owned < 0:
            raise ValueError("Option ownership must be positive strategy units")
        legs = []
        for item in position.legs:
            buy = item.side is LegSide.BUY
            if isinstance(action, Close):
                buy = not buy
            side = ("BUY" if buy else "SELL") + ("_TO_CLOSE" if isinstance(action, Close) else "_TO_OPEN")
            legs.append(leg(item.contract.name, "OPTION", side, quantity * item.ratio))
        if len(legs) > 1:
            if instruction.kind is not OrderKind.LIMIT or instruction.price_effect is None:
                raise NotImplementedError("Multi-leg orders require an explicit net limit")
            payload["orderType"] = "NET_CREDIT" if instruction.price_effect is PriceEffect.CREDIT else "NET_DEBIT"
            payload["complexOrderStrategyType"] = "CUSTOM"
        elif instruction.price_effect is not None:
            raise ValueError("Single-leg orders use ordinary limit prices")
    else:
        raise ValueError("Unsupported position/action combination")
    payload["orderLegCollection"] = legs
    return payload


_STATUS = {
    "NEW": OrderStatus.NEW,
    "AWAITING_PARENT_ORDER": OrderStatus.PENDING_ACTIVATION,
    "AWAITING_CONDITION": OrderStatus.PENDING_ACTIVATION,
    "AWAITING_STOP_CONDITION": OrderStatus.PENDING_ACTIVATION,
    "AWAITING_MANUAL_REVIEW": OrderStatus.PENDING_ACTIVATION,
    "PENDING_ACTIVATION": OrderStatus.PENDING_ACTIVATION,
    "ACCEPTED": OrderStatus.WORKING,
    "QUEUED": OrderStatus.WORKING,
    "WORKING": OrderStatus.WORKING,
    "PENDING_CANCEL": OrderStatus.PENDING_CANCEL,
    "FILLED": OrderStatus.FILLED,
    "REJECTED": OrderStatus.REJECTED,
    "CANCELED": OrderStatus.CANCELED,
    "EXPIRED": OrderStatus.EXPIRED,
}


class SchwabOrder(Order):
    def __init__(self, instruction: OrderInstruction, *, journal: Journal,
                 context: ExecutionContext, transport: SchwabTransport,
                 ownership: OwnershipResolver) -> None:
        super().__init__(journal=journal)
        self.instruction = instruction
        self.context = context
        self.transport = transport
        self.ownership = ownership
        self.order_id: int | None = None
        self._payload: dict | None = None
        self._reserved = False
        self._attempted = False
        self._snapshot: dict | None = None
        self._recorded: OrderStatus | None = None
        self._resolved = False

    @property
    def source_action(self):
        return self.instruction.action

    def _event(self, kind: EventKind, **data: Any) -> StrategyEvent:
        return StrategyEvent(kind=kind, **vars(self.context), data=data)

    def reserve(self) -> None:
        if self._reserved or self._attempted:
            raise RuntimeError("Invocation already reserved or attempted")
        if not isinstance(self.journal, ReservationJournal) or not self.journal.durable:
            raise RuntimeError("Atomic durable reservation journal required")
        if isinstance(self.source_action, Cancel):
            self.order_id = self.ownership.cancel_target(self.instruction, self.context)
            self._validate_id(self.order_id)
        else:
            owned = self.ownership.quantity(self.instruction, self.context) if isinstance(self.source_action, Close) else None
            self._payload = build_payload(self.instruction, owned=owned)
        event = self._event(EventKind.ACTION_RESERVED, action=self.source_action.verb,
                            target=self.instruction.position.alias, order_id=self.order_id,
                            payload=deepcopy(self._payload))
        ack = self.journal.reserve_order(event)
        if not isinstance(ack, StrategyEvent) or ack.sequence is None or ack != StrategyEvent(
            **{**vars(event), "sequence": ack.sequence}
        ):
            raise RuntimeError("Invalid reservation acknowledgment")
        self._reserved = True

    @staticmethod
    def _validate_id(order_id: int | None) -> None:
        if type(order_id) is not int or not 0 < order_id < 2**63:
            raise ValueError("Invalid Schwab order ID")

    def submit(self) -> None:
        if not self._reserved or self._attempted:
            raise RuntimeError("Submission requires an unused reservation")
        self._attempted = True
        if isinstance(self.source_action, Cancel):
            self.cancel()
        else:
            self.order_id = self.transport.place_order(deepcopy(self._payload))
            self._validate_id(self.order_id)
        self.emit_event(self._event(EventKind.ORDER_LINKED, order_id=self.order_id))

    def cancel(self) -> None:
        # Only a dedicated CANCEL invocation can authorize this external effect.
        if not isinstance(self.source_action, Cancel) or not self._reserved or not self._attempted:
            raise RuntimeError("Cancellation requires its own reserved invocation")
        if getattr(self, "_cancel_attempted", False):
            raise RuntimeError("Cancellation already attempted")
        self._cancel_attempted = True
        self._validate_id(self.order_id)
        self.transport.cancel_order(self.order_id)

    def get_state(self) -> Mapping[str, Any]:
        self._validate_id(self.order_id)
        state = self.transport.get_order(self.order_id)
        if not isinstance(state, Mapping) or state.get("orderId") != self.order_id:
            raise RuntimeError("Unexpected Schwab order snapshot")
        self._snapshot = deepcopy(dict(state))
        self._recorded = None
        return deepcopy(self._snapshot)

    def _interpret_status(self, state: Mapping[str, Any]) -> OrderStatus:
        status = _STATUS.get(state.get("status"))
        if status is None:
            raise ValueError("Unknown Schwab order status")
        if status is OrderStatus.WORKING and state.get("filledQuantity", 0) > 0:
            return OrderStatus.PARTIALLY_FILLED
        return status

    def record_status(self, status: OrderStatus) -> None:
        if self._snapshot is None or self._interpret_status(self._snapshot) is not status:
            raise RuntimeError("Status does not match broker snapshot")
        self.emit_event(self._event(EventKind.ORDER_OBSERVED, order_id=self.order_id,
                                    status=status.value, snapshot=deepcopy(self._snapshot)))
        self._recorded = status

    def _resolve(self, allowed: set[OrderStatus]) -> None:
        if self._resolved or self._recorded not in allowed:
            raise RuntimeError("Resolution requires recorded terminal evidence")
        # Preserve fill evidence, but do not claim ownership reconciliation.
        # The future durable journal must reconcile fills atomically.
        self.emit_event(self._event(EventKind.ACTION_RESOLVED, order_id=self.order_id,
                                    status=self._recorded.value,
                                    snapshot=deepcopy(self._snapshot)))
        self._resolved = True

    def filled(self) -> None:
        self._resolve({OrderStatus.FILLED})

    def rejected(self) -> None:
        self._resolve({OrderStatus.REJECTED})

    def closed(self) -> None:
        self._resolve({OrderStatus.CANCELED, OrderStatus.EXPIRED})


class SchwabOrderFactory(OrderFactory):
    """Runner-compatible factory with explicit Schwab dependencies."""

    def __init__(
        self,
        *,
        transport: SchwabTransport,
        ownership: OwnershipResolver,
        context: Callable[[OrderInstruction], ExecutionContext],
    ) -> None:
        self.transport = transport
        self.ownership = ownership
        super().__init__(self.build_order, context)

    def build_order(
        self, instruction: OrderInstruction, journal: Journal,
        identity: ExecutionContext,
    ) -> SchwabOrder:
        return SchwabOrder(instruction, journal=journal, context=identity,
                           transport=self.transport, ownership=self.ownership)
