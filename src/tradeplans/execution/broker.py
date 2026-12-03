"""Broker-neutral construction and runtime dependencies."""
from __future__ import annotations

from dataclasses import dataclass
from functools import wraps
from typing import Callable, Protocol

from tradeplans.execution.order import Order, OrderInstruction
from tradeplans.execution.state import Journal, StrategyEvent


@dataclass(frozen=True, kw_only=True)
class ExecutionContext:
    instance_id: str
    definition_hash: str
    step_key: str
    action_path: str
    invocation_id: str

    def __post_init__(self) -> None:
        for value in vars(self).values():
            if not isinstance(value, str) or not value.strip():
                raise ValueError("Execution identity must be nonempty")


class ReservationJournal(Journal):
    """Atomic, unique invocation reservation, with fencing and ownership checks.

    Implementations must reject duplicate invocations, stale ownership and
    stale fences in the same transaction as the reservation. No append-only
    fallback is permitted. No production implementation exists yet.
    """

    def reserve_order(self, event: StrategyEvent) -> StrategyEvent:
        raise NotImplementedError("Atomic order reservations are not implemented")


class OwnershipResolver(Protocol):
    def quantity(self, instruction: OrderInstruction, context: ExecutionContext) -> int:
        """Signed strategy-owned equity units or positive option strategy units."""
        ...

    def cancel_target(self, instruction: OrderInstruction, context: ExecutionContext) -> int:
        """Resolve exactly one owned order; reject zero or multiple matches."""
        ...


OrderFactory = Callable[[OrderInstruction, Journal], Order]
OrderBuilder = Callable[[OrderInstruction, Journal, ExecutionContext], Order]
ContextProvider = Callable[[OrderInstruction], ExecutionContext]


def order_factory(context: ContextProvider) -> Callable[[OrderBuilder], OrderFactory]:
    """Decorate a broker builder with context injection and contract checks.

    Providers and builders must not perform broker I/O during construction.
    The provider must supply the pinned action identity, not guess it.
    """
    def decorate(builder: OrderBuilder) -> OrderFactory:
        @wraps(builder)
        def build(instruction: OrderInstruction, journal: Journal) -> Order:
            identity = context(instruction)
            if not isinstance(identity, ExecutionContext):
                raise TypeError("Expected ExecutionContext")
            order = builder(instruction, journal, identity)
            if not isinstance(order, Order):
                raise TypeError("Expected Order")
            if order.journal is not journal:
                raise ValueError("Journal mismatch")
            return order
        return build
    return decorate
