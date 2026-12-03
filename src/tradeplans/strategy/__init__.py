"""TradePlan strategy definitions and safe loading (no broker I/O on import)."""

from tradeplans.strategy import core
from tradeplans.strategy.core import (
    Action, ActionOutcome, Adopt, Advance, Buy, Cancel, Close, DocumentLoader, EquityPosition,
    OnFailure, Open, OptionsPosition, OrderOutcome, Repeat, Rule,
    Sell, Strategy, StrategyStep,
)
from tradeplans.strategy.loader import DocumentLoadError, FileDocumentLoader, YamlDocumentLoader
from tradeplans.strategy.resolver import ContractResolutionError, ContractResolver
from tradeplans.strategy.utils import get_loader

__all__ = [
    "Action", "ActionOutcome", "Adopt", "Advance", "Buy", "Cancel", "Close",
    "ContractResolutionError", "ContractResolver",
    "DocumentLoadError", "DocumentLoader", "EquityPosition",
    "FileDocumentLoader", "OnFailure", "Open", "OptionsPosition", "OrderOutcome",
    "Repeat", "Rule", "Sell", "Strategy", "StrategyStep",
    "YamlDocumentLoader", "core", "get_loader",
]


# Retain direct imports used by earlier clients.
def __getattr__(name: str):
    if name in ("Order", "OrderInstruction", "OrderStatus"):
        from tradeplans.execution import order
        return getattr(order, name)
    raise AttributeError(name)
