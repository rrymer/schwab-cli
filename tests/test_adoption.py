"""Durable adoption without broker writes."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from tradeplans.execution.adoption import AccountAdopter
from tradeplans.execution.startup import StrategyRunnerStartup
from tradeplans.execution.state import EventKind
from tradeplans.store.journal import SQLiteJournal, JournalError
from tradeplans.strategy.loader import YamlDocumentLoader

PLAN = """
strategy:
  id: adopt_test
  name: Adoption test
  positions:
    shares: {type: EQUITY, symbol: SPY}
  entry: enter
  steps:
    enter:
      destination: manage
      rules:
        - repeat: ONCE
          when: {op: ">=", args: [{ref: account.positions.shares.quantity}, 1]}
          actions:
            - {action: ADOPT, target: shares, quantity: 1}
            - {action: ADVANCE}
    manage:
      destination: done
      rules:
        - repeat: ONCE
          when: {op: "=", args: [{ref: positions.shares.quantity}, 0]}
          actions:
            - {action: ADVANCE}
    done:
      rules: []
"""


class AdoptionTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "state.sqlite3"
        self.plan = YamlDocumentLoader().load(PLAN)
        for target, kwargs in (
            ("tradeplans.store.database.legacy_db_path", {"return_value": self.path.with_suffix(".legacy")}),
            ("tradeplans.execution.adoption.api.get_account_orders", {"return_value": []}),
            ("tradeplans.execution.adoption.api.get_positions", {"return_value": [
                {"securitiesAccount": {"positions": [
                    {"instrument": {"assetType": "EQUITY", "symbol": "SPY"},
                     "longQuantity": 1, "shortQuantity": 0}]}}]}),
        ):
            guard = patch(target, **kwargs)
            guard.start()
            self.addCleanup(guard.stop)

    def session(self, instance):
        return SQLiteJournal(instance, "hash", "account", path=self.path)

    def start(self, journal):
        service = AccountAdopter(self.plan, journal, "account")
        runner = StrategyRunnerStartup(journal, service).start(
            journal.instance_id, strategy=self.plan, definition_hash="hash",
            event_journal=journal, observations=service.snapshot)
        runner.adopter = service
        return runner

    def test_adopt_and_resume(self):
        with self.session("first") as journal:
            runner = self.start(journal)
            self.assertEqual(runner.adopter.snapshot()["positions.shares.quantity"], 0)
            runner.update()
            self.assertEqual(runner.active_step_key, "manage")
            self.assertEqual(journal.owned_legs("shares"), {("EQUITY", "SPY"): 1})
            self.assertEqual(sum(e.kind is EventKind.POSITION_ADOPTED for e in journal.events()), 1)
        with self.session("first") as journal:
            service = AccountAdopter(self.plan, journal, "account")
            runner = StrategyRunnerStartup(journal, service).resume(
                "first", strategy=self.plan, definition_hash="hash",
                event_journal=journal, observations=service.snapshot)
            self.assertEqual(runner.active_step_key, "manage")
            self.assertEqual(service.snapshot()["positions.shares.quantity"], 1)

    def test_double_adoption_rejected(self):
        with self.session("first") as journal:
            self.start(journal).update()
        with self.session("second") as journal:
            runner = self.start(journal)
            with self.assertRaisesRegex(JournalError, "Insufficient"):
                runner.update()
            self.assertEqual(journal.owned_legs("shares"), {})
            self.assertTrue(runner.suspended)

    def test_external_sale_detected(self):
        with self.session("first") as journal:
            runner = self.start(journal)
            runner.update()
            with patch("tradeplans.execution.adoption.api.get_positions",
                       return_value=[{"securitiesAccount": {"positions": []}}]):
                with self.assertRaisesRegex(JournalError, "differ"):
                    runner.update()

    def test_invalid_quantity(self):
        with self.assertRaises(ValueError):
            YamlDocumentLoader().load(PLAN.replace("quantity: 1}", "quantity: 0}"))


    def test_dynamic_adoption_caps_quantity(self):
        self.plan = YamlDocumentLoader().load(PLAN.replace("  positions:", "  parameters: {target_quantity: 4}\n  positions:").replace(
            "quantity: 1}", 'quantity: {op: MIN, args: [{ref: parameters.target_quantity}, {ref: account.positions.shares.quantity}]}}'))
        with patch("tradeplans.execution.adoption.api.get_positions", return_value=[
                {"securitiesAccount": {"positions": [
                    {"instrument": {"assetType": "EQUITY", "symbol": "SPY"},
                     "longQuantity": 6, "shortQuantity": 0}]}}]):
            with self.session("first") as journal:
                self.start(journal).update()
                self.assertEqual(journal.owned_legs("shares"), {("EQUITY", "SPY"): 4})

    def test_transient_adoption_updates_next_snapshot_without_database(self):
        from io import StringIO
        from tradeplans.execution.runner import StrategyRunner
        from tradeplans.execution.state import StdoutJournal
        journal = StdoutJournal(StringIO())
        service = AccountAdopter(self.plan, journal, 'account', instance_id='test', definition_hash='hash')
        runner = StrategyRunner(self.plan, journal=journal, adopter=service, observations=service.snapshot)
        runner.initialize_execution(instance_id='test', definition_hash='hash')
        self.assertEqual(service.snapshot()['positions.shares.quantity'], 0)
        runner.update()
        self.assertEqual(runner.active_step_key, 'manage')
        self.assertEqual(service.snapshot()['positions.shares.quantity'], 1)
        runner.update()
        self.assertEqual(runner.active_step_key, 'manage')
        fresh = AccountAdopter(self.plan, StdoutJournal(StringIO()), 'account', instance_id='other', definition_hash='hash')
        self.assertEqual(fresh.snapshot()['positions.shares.quantity'], 0)
        with patch('tradeplans.execution.adoption.api.get_positions', return_value=[{'securitiesAccount': {'positions': []}}]):
            with self.assertRaisesRegex(JournalError, 'differ'):
                service.snapshot()
