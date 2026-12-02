"""Network-free lifecycle tests for the blocking process_order method."""

import unittest

from schwab_cli.execution import StrategyRunner
from schwab_cli.tradeplans.loader import YamlDocumentLoader


PLAN = """
strategy:
  id: order_test
  name: order_test
  positions:
    shares: {type: EQUITY, symbol: SPY}
  entry: start
  steps:
    start:
      destination: done
      rules:
        - repeat: ONCE
          when: true
          actions:
            - {action: BUY, target: shares, sizing: 1,
               order: {type: MARKET, tif: DAY}}
    done:
      rules: []
"""


class FakeOrder:
    def __init__(self, statuses, *, fail_reserve=False, fail_submit=False):
        self.statuses = iter(statuses)
        self.events = []
        self.fail_reserve = fail_reserve
        self.fail_submit = fail_submit

    def reserve(self):
        self.events.append("reserve")
        if self.fail_reserve:
            raise OSError("SQLite commit failed")

    def submit(self):
        self.events.append("submit")
        if self.fail_submit:
            raise TimeoutError("ambiguous broker timeout")

    def get_status(self):
        self.events.append("get_status")
        return next(self.statuses)

    def record_status(self, status):
        self.events.append(("record", status))

    def filled(self):
        self.events.append("filled")

    def rejected(self):
        self.events.append("rejected")

    def closed(self):
        self.events.append("closed")


class OrderProcessingTests(unittest.TestCase):
    def setUp(self):
        self.strategy = YamlDocumentLoader().load(PLAN)
        self.action = self.strategy.entry.rules[0].actions[0]

    def runner(self, order):
        runner = StrategyRunner(self.strategy, order_factory=lambda _: order)
        runner.wait = lambda: order.events.append("wait")
        return runner

    def test_reservation_precedes_broker_and_full_fill(self):
        order = FakeOrder(["WORKING", "FILLED"])
        runner = self.runner(order)
        self.assertTrue(runner.process_order(self.action))
        self.assertEqual(order.events, [
            "reserve", "submit",
            "get_status", ("record", "WORKING"), "wait",
            "get_status", ("record", "FILLED"), "filled",
        ])
        self.assertFalse(runner.suspended)

    def test_partial_fill_is_observed_before_complete_fill(self):
        order = FakeOrder(["PARTIALLY_FILLED", "FILLED"])
        self.assertTrue(self.runner(order).process_order(self.action))
        self.assertIn(("record", "PARTIALLY_FILLED"), order.events)
        self.assertEqual(order.events[-1], "filled")

    def test_rejected_order_returns_false(self):
        order = FakeOrder(["REJECTED"])
        runner = self.runner(order)
        self.assertFalse(runner.process_order(self.action))
        self.assertEqual(order.events[-1], "rejected")
        self.assertFalse(runner.suspended)

    def test_cancelled_or_expired_does_not_count_as_filled(self):
        for status in ("CANCELED", "EXPIRED"):
            with self.subTest(status=status):
                order = FakeOrder([status])
                runner = self.runner(order)
                self.assertFalse(runner.process_order(self.action))
                self.assertEqual(order.events[-1], "closed")
                self.assertFalse(runner.suspended)

    def test_submission_uncertainty_suspends_without_retry(self):
        order = FakeOrder([], fail_submit=True)
        runner = self.runner(order)
        with self.assertRaisesRegex(TimeoutError, "ambiguous"):
            runner.process_order(self.action)
        self.assertEqual(order.events, ["reserve", "submit"])
        self.assertTrue(runner.suspended)
        self.assertIn("Unresolved BUY", runner.suspend_reason)
        with self.assertRaisesRegex(RuntimeError, "Strategy suspended"):
            runner.update({})
        self.assertEqual(order.events, ["reserve", "submit"])

    def test_unknown_status_suspends(self):
        order = FakeOrder(["INDETERMINATE"])
        runner = self.runner(order)
        with self.assertRaisesRegex(RuntimeError, "Unrecognized order status"):
            runner.process_order(self.action)
        self.assertTrue(runner.suspended)
        self.assertEqual(order.events, [
            "reserve", "submit", "get_status", ("record", "INDETERMINATE"),
        ])

    def test_broker_status_read_failure_suspends(self):
        order = FakeOrder([])
        runner = self.runner(order)
        with self.assertRaises(StopIteration):
            runner.process_order(self.action)
        self.assertTrue(runner.suspended)

    def test_reservation_failure_prevents_submission(self):
        order = FakeOrder([], fail_reserve=True)
        runner = self.runner(order)
        with self.assertRaisesRegex(OSError, "SQLite commit failed"):
            runner.process_order(self.action)
        self.assertEqual(order.events, ["reserve"])

    def test_without_factory_order_submission_is_unavailable(self):
        runner = StrategyRunner(self.strategy)
        with self.assertRaisesRegex(NotImplementedError, "SQLite reservations"):
            runner.process_order(self.action)


if __name__ == "__main__":
    unittest.main()
