"""Declarative trading strategies and broker integrations."""
from .strategy import Strategy, get_loader

__all__ = ["Strategy", "get_loader"]
