"""Live composition tests: real SQLite, no Schwab requests."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from tradeplans.execution.live import LiveCloseRuntime, validate_live_close_plan
from tradeplans.execution.startup import StrategyRunnerStartup
from tradeplans.execution.state import EventKind
from tradeplans.store.journal import SQLiteJournal, JournalError
from tradeplans.strategy.loader import YamlDocumentLoader
from tradeplans.strategy.resolver import ContractResolver
from tests.test_contract_resolver import contract, NAME

PLAN = """
strategy:
  id: live_close
  name: Live close test
  positions:
    put:
      type: OPTIONS
      legs: [{symbol: "SPXW  261218P06000000", side: BUY}]
  entry: enter
  steps:
    enter:
      destination: manage
      rules:
        - repeat: ONCE
          when: {op: ">=", args: [{ref: account.positions.put.quantity}, 1]}
          actions:
            - {action: ADOPT, target: put, quantity: 1}
            - {action: ADVANCE}
    manage:
      destination: done
      rules:
        - repeat: ONCE
          when: {op: ">", args: [{ref: positions.put.quantity}, 0]}
          actions:
            - {action: CLOSE, target: put, order: {type: LIMIT, tif: GTC, limit_price: 5}}
            - {action: ADVANCE}
    done:
      rules: []
"""


class LiveCloseTests(TestCase):
    def setUp(self):
        self.plan = YamlDocumentLoader(resolver=ContractResolver({NAME: contract()}.get)).load(PLAN)
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "db.sqlite"
        for target, result in (
            ("tradeplans.store.database.legacy_db_path", self.path.with_suffix(".legacy")),
            ("tradeplans.execution.adoption.api.get_account_orders", []),
            ("tradeplans.execution.adoption.api.get_positions", [{"securitiesAccount": {"positions": [
                {"instrument": {"assetType": "OPTION", "symbol": NAME}, "longQuantity": 1, "shortQuantity": 0}
            ]}}]),
        ):
            p = patch(target, return_value=result)
            p.start()
            self.addCleanup(p.stop)
        self.transport = Mock()
        self.transport.place_order.return_value = 42
        self.transport.get_order.return_value = {
            "orderId": 42, "status": "FILLED", "filledQuantity": 1,
            "orderLegCollection": [{"legId": 1, "instruction": "SELL_TO_CLOSE", "quantity": 1,
                                    "instrument": {"assetType": "OPTION", "symbol": NAME}}],
            "orderActivityCollection": [{"activityType": "EXECUTION", "executionLegs": [{"legId": 1, "quantity": 1}]}],
        }

    def session(self):
        return SQLiteJournal("instance", "hash", "account", path=self.path)

    def runner(self, journal, resume=False):
        service = LiveCloseRuntime(self.plan, journal, "account", transport=self.transport)
        startup = StrategyRunnerStartup(journal, service)
        kwargs = dict(strategy=self.plan, definition_hash="hash", observations=service.snapshot,
                      event_journal=journal, order_factory=service.factory)
        runner = (startup.resume("instance", restore_order=service.restore_order, **kwargs)
                  if resume else startup.start("instance", **kwargs))
        runner.adopter = service
        service.runner = runner
        return runner

    def test_adopt_close_and_commit(self):
        with self.session() as journal:
            runner = self.runner(journal)
            runner.update()
            self.transport.place_order.assert_not_called()
            self.assertEqual(journal.owned_legs("put"), {("OPTION", NAME): 1})
            def submit(payload):
                self.assertTrue(any(e.kind is EventKind.ACTION_RESERVED for e in journal.events()))
                self.assertEqual(payload["orderLegCollection"][0]["instruction"], "SELL_TO_CLOSE")
                self.assertEqual(payload["orderLegCollection"][0]["quantity"], 1)
                return 42
            self.transport.place_order.side_effect = submit
            runner.update()
            self.assertEqual(runner.active_step_key, "done")
            self.assertIsNone(runner.active_order)
            self.assertEqual(journal.owned_legs("put"), {})
            self.assertEqual(journal.recover("instance").unresolved_invocations, ())
            self.transport.place_order.assert_called_once()

    def test_interrupt_after_link_resume_without_resubmission(self):
        with self.session() as journal:
            runner = self.runner(journal)
            runner.update()
            self.transport.get_order.side_effect = KeyboardInterrupt
            with self.assertRaises(KeyboardInterrupt):
                runner.update()
            self.assertIsNotNone(runner.active_order)
        self.transport.get_order.side_effect = None
        # Mock transport has no real account-binding field.
        self.transport._account_hash = "account"
        with self.session() as journal:
            runner = self.runner(journal, resume=True)
            self.assertTrue(runner.active_order.is_restored)
            runner.update()
            self.assertEqual(runner.active_step_key, "done")
            self.assertEqual(journal.owned_legs("put"), {})
        self.transport.place_order.assert_called_once()

    def test_external_position_loss_blocks_close(self):
        with self.session() as journal:
            runner = self.runner(journal)
            runner.update()
            with patch("tradeplans.execution.adoption.api.get_positions",
                       return_value=[{"securitiesAccount": {"positions": []}}]):
                with self.assertRaises(JournalError):
                    runner.update()
            self.transport.place_order.assert_not_called()

    def test_unsupported_plan_rejected(self):
        for source in (PLAN.replace("action: CLOSE", "action: OPEN, sizing: 1"),
                       PLAN.replace("type: LIMIT, tif: GTC, limit_price: 5", "type: MARKET, tif: DAY")):
            with self.subTest(source=source), self.assertRaises(ValueError):
                plan = YamlDocumentLoader(resolver=ContractResolver({NAME: contract()}.get)).load(source)
                validate_live_close_plan(plan)
