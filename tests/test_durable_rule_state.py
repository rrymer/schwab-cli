"""Durable rule lifecycle integration tests."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from tradeplans.execution.startup import StrategyRunnerStartup, StartupReconciliationError
from tradeplans.execution.state import EventKind, StrategyEvent
from tradeplans.store.journal import SQLiteJournal, JournalError
from tradeplans.store import database
from tradeplans.strategy.loader import YamlDocumentLoader

PLAN = """
strategy:
  id: durable
  name: Durable
  streams:
    spy: {source: "SCHWAB:SPY", timeframe: quote}
  positions:
    shares: {type: EQUITY, symbol: SPY}
  entry: enter
  steps:
    enter:
      destination: done
      rules:
        - repeat: ONCE
          when: {op: ">", args: [{ref: spy.close}, 10]}
          actions:
            - {action: LOG, message: "once"}
        - repeat: ON_FALSE
          when: {op: ">", args: [{ref: spy.close}, 20]}
          actions:
            - {action: LOG, message: "edge"}
    done:
      rules: []
"""


class DurableRuleTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "journal.sqlite3"
        guard = patch.object(database, "legacy_db_path", return_value=self.path.with_suffix(".legacy"))
        guard.start()
        self.addCleanup(guard.stop)
        self.plan = YamlDocumentLoader().load(PLAN)
        self.broker = Mock()
        self.broker.reconcile.return_value = ()

    def session(self):
        return SQLiteJournal("instance", "hash", "account", path=self.path)

    def runner(self, journal):
        return StrategyRunnerStartup(journal, self.broker).resume(
            "instance", strategy=self.plan, definition_hash="hash", event_journal=journal)

    def test_once_and_false_rearm_survive_restart(self):
        with self.session() as journal:
            journal.activate("enter")
            runner = self.runner(journal)
            runner.update({"spy.close": 30})
            runner.update({"spy.close": 30})
        with self.session() as journal:
            runner = self.runner(journal)
            with patch.object(runner, "log_sink", Mock()) as log:
                runner.update({"spy.close": 30})
                log.assert_not_called()
                runner.update({"spy.close": 5})
            self.assertEqual(journal.recover("instance").rearmed_rules, (("enter", 1),))
        with self.session() as journal:
            runner = self.runner(journal)
            with patch.object(runner, "log_sink", Mock()) as log:
                runner.update({"spy.close": 30})
                runner.update({"spy.close": 30})
            log.assert_called_once()
            self.assertEqual(log.call_args.args[0], "edge")
            self.assertEqual(journal.recover("instance").rearmed_rules, ())

    def test_incomplete_sequence_blocks_restart(self):
        with self.session() as journal:
            journal.activate("enter")
            runner = self.runner(journal)
            with patch.object(runner, "log_sink", Mock(side_effect=KeyboardInterrupt)):
                with self.assertRaises(KeyboardInterrupt):
                    runner.update({"spy.close": 30})
            self.assertTrue(runner.suspended)
        with self.session() as journal:
            self.assertEqual(journal.recover("instance").incomplete_rule, ("enter", 0))
            with self.assertRaisesRegex(StartupReconciliationError, "Incomplete rule"):
                self.runner(journal)

    def test_invocation_commit_failure_prevents_action(self):
        with self.session() as journal:
            journal.activate("enter")
            runner = self.runner(journal)
            with (patch.object(journal, "append", side_effect=OSError("disk failure")),
                  patch.object(runner, "log_sink", Mock()) as log):
                with self.assertRaises(OSError):
                    runner.update({"spy.close": 30})
            log.assert_not_called()
            self.assertTrue(runner.suspended)

    def test_duplicate_once_invocation_rejected(self):
        with self.session() as journal:
            journal.activate("enter")
            runner = self.runner(journal)
            runner.update({"spy.close": 30})
            with self.assertRaises(JournalError):
                journal.append(StrategyEvent(kind=EventKind.RULE_INVOKED,
                    instance_id="instance", definition_hash="hash", step_key="enter",
                    data={"rule_index": 0, "repeat": "ONCE"}))

    def test_step_transition_persists(self):
        self.plan = YamlDocumentLoader().load(PLAN.replace(
            '{action: LOG, message: "once"}', '{action: ADVANCE}'))
        with self.session() as journal:
            journal.activate("enter")
            self.runner(journal).update({"spy.close": 30})
        with self.session() as journal:
            runner = self.runner(journal)
            self.assertEqual(runner.active_step_key, "done")
            self.assertTrue(runner.update({}))
