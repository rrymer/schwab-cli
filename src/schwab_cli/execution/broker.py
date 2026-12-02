"""Broker-neutral construction and runtime dependencies."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Protocol

from ..tradeplans.core import Order, OrderInstruction
from .state import Journal, StrategyEvent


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


OrderBuilder = Callable[[OrderInstruction, Journal, ExecutionContext], Order]


class OrderFactory:
    """Bind a broker builder and a local invocation context provider.

    Providers and builders must not perform broker I/O during construction.
    The provider must supply the pinned action identity, not guess it.
    """

    def __init__(
        self,
        builder: OrderBuilder,
        context: Callable[[OrderInstruction], ExecutionContext],
    ) -> None:
        self.builder = builder
        self.context = context

    def __call__(self, instruction: OrderInstruction, journal: Journal) -> Order:
        identity = self.context(instruction)
        if not isinstance(identity, ExecutionContext):
            raise TypeError("Expected ExecutionContext")
        order = self.builder(instruction, journal, identity)
        if not isinstance(order, Order) or order.journal is not journal:
            raise TypeError("Builder must return an Order sharing the journal")
        return order
