"""Runtime implementations of immutable strategy action commands.

Architectural role
------------------
Compose compiled definitions with explicitly registered command behavior.
Action functions receive resolved arguments and downstream dependencies;
they never evaluate expressions, inspect a runner or mutate run state.

Pattern
-------
Command, with explicit instance composition through a class-to-function
registry. The semantic compiler constructs definitions; binding performs
no execution or external I/O.

Dependencies
------------
Domain definitions, order contracts and explicit adoption/logging services.
Order lifecycle and persistence are delegated downstream. Failures propagate
to the runner's outcome/error boundary.

Refactor status
---------------
The runner still needs to supply resolved arguments and services for
trade, cancel and adoption. No live execution wiring is introduced here.
"""
from __future__ import annotations

import logging
from decimal import Decimal
from types import MappingProxyType, MethodType
from typing import Callable, Protocol

from tradeplans.execution.broker import ExecutionContext, OrderFactory
from tradeplans.execution.order import Order, OrderInstruction, build_order
from tradeplans.execution.state import Journal
from tradeplans.strategy.core import (
    Action, ActionOutcome, Adopt, Advance, Buy, Cancel, Close, EquityPosition,
    Log, Open, OptionsPosition, OrderOutcome, PositionDefinition, RunOutcome,
    Sell, Trade,
)


class AdoptionService(Protocol):
    """Attribute resolved holdings without submitting an order."""

    def adopt(self, action: Adopt, step: str, action_path: str,
              invocation_id: str, *, quantity: int) -> None: ...


def advance(self: Advance) -> ActionOutcome:
    """Request progression; the runner owns the actual transition."""
    return RunOutcome.ADVANCE


def log(self: Log, *, logger: logging.Logger | None = None) -> ActionOutcome:
    """Emit the authored message through the supplied diagnostic logger."""
    (logger if logger is not None else logging.getLogger(__name__)).info(
        "%s", self.message
    )
    return RunOutcome.SUCCEEDED


def adopt(self: Adopt, *, quantity: int, adopter: AdoptionService,
          journal: Journal, identity: ExecutionContext) -> ActionOutcome:
    """Delegate an explicit, resolved adoption to a durable ownership service."""
    if not journal.durable:
        raise RuntimeError("ADOPT requires a durable journal")
    if type(quantity) is not int or not 0 < quantity < 2**63:
        raise ValueError("ADOPT requires a resolved positive integral int64")
    adopter.adopt(self, identity.step_key, identity.action_path,
                  identity.invocation_id, quantity=quantity)
    return RunOutcome.SUCCEEDED


def _execute_restored(action: Action, order: Order, journal: Journal,
                      poll_seconds: float) -> OrderOutcome:
    """Resume only the pinned, already linked order; never rebuild it."""
    if not order.is_restored or order.source_action is not action or order.journal is not journal:
        raise ValueError("Restored order does not match action and journal")
    return order.execute(poll_seconds=poll_seconds)


def trade(self: Trade, *, journal: Journal,
          position: PositionDefinition | None = None,
          order_factory: OrderFactory | None = None,
          quantity: int | None = None, limit_price: Decimal | None = None,
          stop_price: Decimal | None = None, restored_order: Order | None = None,
          poll_seconds: float = 5.0) -> ActionOutcome:
    """Construct an instruction from resolved values and execute its order.

    A restored order bypasses all new instruction construction. Missing
    dependencies or unresolved required values fail before submission.
    """
    if restored_order is not None:
        return _execute_restored(self, restored_order, journal, poll_seconds)
    if position is None or order_factory is None:
        raise ValueError("Trade requires a position and order factory")
    if isinstance(self, (Buy, Sell)) and not isinstance(position, EquityPosition):
        raise ValueError(f"{self.verb} requires an equity position")
    if isinstance(self, Open) and not isinstance(position, OptionsPosition):
        raise ValueError("OPEN requires an options position")
    if quantity is None and (not isinstance(self, Close) or
                             self.quantity is not None or self.sizing is not None):
        raise ValueError("Trade requires resolved quantity")
    if (limit_price is None) != (self.order.limit_price is None):
        raise ValueError("Limit price must match the authored order specification")
    if (stop_price is None) != (self.order.stop_price is None):
        raise ValueError("Stop price must match the authored order specification")
    instruction = OrderInstruction(
        action=self, position=position, quantity=quantity,
        kind=self.order.kind, tif=self.order.tif,
        limit_price=limit_price, stop_price=stop_price,
        price_effect=self.order.price_effect,
    )
    return build_order(instruction, order_factory, journal).execute(
        poll_seconds=poll_seconds
    )


def cancel(self: Cancel, *, journal: Journal,
           position: PositionDefinition | None = None,
           order_factory: OrderFactory | None = None,
           restored_order: Order | None = None,
           poll_seconds: float = 5.0) -> ActionOutcome:
    """Execute cancellation of the declared target through the order layer."""
    if restored_order is not None:
        return _execute_restored(self, restored_order, journal, poll_seconds)
    if position is None or order_factory is None:
        raise ValueError("CANCEL requires a position and order factory")
    instruction = OrderInstruction(action=self, position=position,
                                   cancel_scope=self.scope)
    return build_order(instruction, order_factory, journal).execute(
        poll_seconds=poll_seconds
    )


ACTION_METHODS = MappingProxyType({
    Advance: advance,
    Log: log,
    Adopt: adopt,
    Buy: trade,
    Sell: trade,
    Open: trade,
    Close: trade,
    Cancel: cancel,
})


def bind_action(action: Action) -> Action:
    """Compose one compiled action using the exact registered concrete class.

    Bind only the runtime method; authored dataclass fields remain frozen.
    No instance-specific runtime dependencies are captured by the method.
    Unknown classes fail closed rather than inheriting an unintended command.
    """
    try:
        method = ACTION_METHODS[type(action)]
    except KeyError as exc:
        raise TypeError(f"No action implementation for {type(action).__name__}") from exc
    object.__setattr__(action, "act", MethodType(method, action))
    return action
