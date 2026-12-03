"""Replayable rule eligibility for one pinned strategy definition."""
from dataclasses import dataclass, field

from .state import EventKind

RULE_EVENTS = frozenset({EventKind.RULE_INVOKED, EventKind.CONDITION_FALSE_OBSERVED,
                         EventKind.RULE_COMPLETED})


@dataclass
class RuleState:
    invoked: set[tuple[str, int]] = field(default_factory=set)
    rearmed: set[tuple[str, int]] = field(default_factory=set)
    active: tuple[str, int] | None = None

    def apply(self, kind, step, data):
        index = data.get("rule_index")
        if not isinstance(step, str) or not step or type(index) is not int or index < 0:
            raise ValueError("Invalid durable rule identity")
        key = (step, index)
        policy = data.get("repeat")
        if policy not in ("ONCE", "ON_FALSE", "ALWAYS"):
            raise ValueError("Invalid durable repeat policy")
        if kind is EventKind.RULE_INVOKED:
            if self.active is not None or (key in self.invoked and
                    policy != "ALWAYS" and not (policy == "ON_FALSE" and key in self.rearmed)):
                raise ValueError("Rule invocation is not eligible")
            self.invoked.add(key)
            self.rearmed.discard(key)
            self.active = key
        elif kind is EventKind.CONDITION_FALSE_OBSERVED:
            if self.active is not None or policy != "ON_FALSE" or key not in self.invoked or key in self.rearmed:
                raise ValueError("Invalid rule rearming observation")
            self.rearmed.add(key)
        elif kind is EventKind.RULE_COMPLETED:
            if self.active != key:
                raise ValueError("No matching active rule invocation")
            self.active = None
        else:
            raise ValueError("Unsupported rule event")
