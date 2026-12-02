"""Execution event contract and durable journal boundary.

Events describe decisions and observations. Only a concrete Journal can
assign a durable per-instance sequence and confirm that a write committed.
This module deliberately does not pretend to implement SQLite persistence.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from types import MappingProxyType
from typing import Any, Mapping


class EventKind(str, Enum):
    """Durable event kinds needed for rule replay and broker reconciliation."""

    PLAN_VERSION_ACTIVATED = "PLAN_VERSION_ACTIVATED"
    RULE_INVOKED = "RULE_INVOKED"
    CONDITION_FALSE_OBSERVED = "CONDITION_FALSE_OBSERVED"
    ACTION_REARMED = "ACTION_REARMED"
    ACTION_RESERVED = "ACTION_RESERVED"
    ORDER_LINKED = "ORDER_LINKED"
    ORDER_OBSERVED = "ORDER_OBSERVED"
    ACTION_RESOLVED = "ACTION_RESOLVED"
    STEP_ADVANCED = "STEP_ADVANCED"
    RUN_SUSPENDED = "RUN_SUSPENDED"
    LOG_EMITTED = "LOG_EMITTED"


@dataclass(frozen=True, kw_only=True)
class StrategyEvent:
    """One immutable event. Sequence is assigned only after a journal commit.

    Paths identify rules/actions in the *pinned* strategy definition. Event
    data is a shallow frozen mapping of scalar/JSON-compatible values; a
    concrete SQLite journal must validate and serialize its full contents.
    """

    kind: EventKind
    instance_id: str
    definition_hash: str
    step_key: str | None = None
    action_path: str | None = None
    invocation_id: str | None = None
    data: Mapping[str, Any] = field(default_factory=dict)
    occurred_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    sequence: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.kind, EventKind):
            raise TypeError("kind must be an EventKind")
        for name in ("instance_id", "definition_hash"):
            value = getattr(self, name)
            if type(value) is not str or not value.strip():
                raise ValueError(f"{name} must be a nonempty string")
        for name in ("step_key", "action_path", "invocation_id"):
            value = getattr(self, name)
            if value is not None and (type(value) is not str or not value.strip()):
                raise ValueError(f"{name} must be a nonempty string when supplied")
        if not isinstance(self.occurred_at, datetime) or self.occurred_at.tzinfo is None or self.occurred_at.utcoffset() is None:
            raise ValueError("occurred_at must be a timezone-aware datetime")
        if self.sequence is not None and (type(self.sequence) is not int or self.sequence < 1):
            raise ValueError("sequence must be a positive integer when assigned")
        if not isinstance(self.data, Mapping):
            raise TypeError("event data must be a mapping")
        object.__setattr__(self, "data", MappingProxyType(dict(self.data)))


class Journal(ABC):
    """Durable append-only journal contract; SQLite implementation pending.

    append() must return only after its event and associated required writes
    are durably committed. A missing implementation must never acknowledge
    an event, since callers can use that acknowledgment to authorize trades.
    """

    @abstractmethod
    def append(self, event: StrategyEvent) -> StrategyEvent:
        """Commit an event and return it with an assigned sequence."""
        raise NotImplementedError
