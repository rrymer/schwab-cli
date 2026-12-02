"""Network-free event and journal boundary tests."""
import unittest
from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timezone
from unittest.mock import Mock

from schwab_cli.execution import EventKind, Journal, StrategyEvent, StrategyRunner
from schwab_cli.tradeplans.loader import YamlDocumentLoader


PLAN = """
strategy:
  id: journal_demo
  name: Journal demo
  positions:
    shares: {type: EQUITY, symbol: SPY}
  entry: start
  steps:
    start:
      destination: done
      rules:
        - repeat: ONCE
          when: true
          actions: [{action: LOG, message: "hello"}]
    done:
      rules: []
"""


def event(**changes):
    values = {
        "kind": EventKind.ACTION_RESERVED,
        "instance_id": "instance-123",
        "definition_hash": "sha256:abc123",
        "step_key": "start",
        "action_path": "start/rule[0]/action[0]",
        "invocation_id": "inv-1",
        "data": {"order": "BUY", "size": 2},
    }
    values.update(changes)
    return StrategyEvent(**values)


class JournalTests(unittest.TestCase):
    def setUp(self):
        self.strategy = YamlDocumentLoader().load(PLAN)

    def test_cannot_instantiate_unimplemented_journal(self):
        with self.assertRaises(TypeError):
            Journal()

    def test_event_is_immutable_and_timezone_aware(self):
        e = event()
        self.assertIsNone(e.sequence)
        self.assertEqual(e.occurred_at.utcoffset().total_seconds(), 0)
        with self.assertRaises(FrozenInstanceError):
            e.kind = EventKind.STEP_ADVANCED
        with self.assertRaises(TypeError):
            e.data["size"] = 100

    def test_event_validation(self):
        invalid = (
            {"kind": "ACTION_RESERVED"},
            {"instance_id": ""},
            {"definition_hash": ""},
            {"step_key": ""},
            {"action_path": ""},
            {"invocation_id": ""},
            {"occurred_at": datetime(2026, 12, 2)},
            {"sequence": 0},
            {"data": []},
        )
        for fields in invalid:
            with self.subTest(fields=fields), self.assertRaises((ValueError, TypeError)):
                event(**fields)

    def test_emit_requires_journal(self):
        runner = StrategyRunner(self.strategy)
        with self.assertRaisesRegex(RuntimeError, "No durable execution journal"):
            runner.emit_event(event())

    def test_emit_calls_journal_exactly_once(self):
        e = event()
        committed = replace(e, sequence=1)
        journal = Mock(spec=Journal)
        journal.append.return_value = committed
        runner = StrategyRunner(self.strategy, journal=journal)
        self.assertIs(runner.emit_event(e), committed)
        journal.append.assert_called_once_with(e)

    def test_emit_rejects_uncommitted_or_mismatched_acknowledgement(self):
        e = event()
        journal = Mock(spec=Journal)
        runner = StrategyRunner(self.strategy, journal=journal)
        for result in (
            None,
            e,  # No sequence means not committed.
            replace(e, sequence=1, instance_id="somebody-else"),
            replace(e, sequence=1, kind=EventKind.ORDER_OBSERVED),
            replace(e, sequence=1, data={"order": "SELL"}),
        ):
            with self.subTest(result=result):
                journal.append.return_value = result
                with self.assertRaisesRegex(RuntimeError, "did not acknowledge"):
                    runner.emit_event(e)

    def test_journal_error_propagates_without_fallback(self):
        journal = Mock(spec=Journal)
        journal.append.side_effect = OSError("disk full")
        runner = StrategyRunner(self.strategy, journal=journal)
        with self.assertRaisesRegex(OSError, "disk full"):
            runner.emit_event(event())


if __name__ == "__main__":
    unittest.main()
