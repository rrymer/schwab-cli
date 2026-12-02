"""Broker-free build_order tests. No credentials, orders, or file writes."""
import unittest
from decimal import Decimal
from unittest.mock import Mock

from schwab_cli.execution import StrategyRunner
from schwab_cli.execution.order_request import OrderRequest
from schwab_cli.tradeplans.core import (
    Buy, Cancel, CancelScope, Close, OrderKind, PriceEffect, TimeInForce,
)
from schwab_cli.tradeplans.monitor import PlanConditionError
from schwab_cli.tradeplans.loader import YamlDocumentLoader


PLAN = """
strategy:
  id: build_test
  name: Build order test
  streams:
    spy: {source: "SCHWAB:SPY", timeframe: quote}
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
            - {action: BUY, target: shares, sizing: 2, order: {type: LIMIT, tif: GTC,
               limit_price: {ref: spy.bid}}}
    done:
      rules: []
"""


class BuildOrderTests(unittest.TestCase):
    def setUp(self):
        self.strategy = YamlDocumentLoader().load(PLAN)
        self.action = self.strategy.entry.rules[0].actions[0]
        self.factory = Mock(return_value=Mock())
        self.runner = StrategyRunner(self.strategy, order_factory=self.factory)

    def test_builds_trade_from_declared_position_and_snapshot(self):
        self.runner._context = {"spy.bid": 503.25}
        result = self.runner.build_order(self.action)
        request = self.factory.call_args.args[0]
        self.assertIs(result, self.factory.return_value)
        self.assertIsInstance(request, OrderRequest)
        self.assertIs(request.action, self.action)
        self.assertIs(request.position, self.strategy.positions["shares"])
        self.assertEqual(request.quantity, 2)
        self.assertIs(request.kind, OrderKind.LIMIT)
        self.assertIs(request.tif, TimeInForce.GTC)
        self.assertEqual(request.limit_price, Decimal("503.25"))
        self.assertIsNone(request.stop_price)
        self.assertFalse(hasattr(request, "__dict__") and "broker" in request.__dict__)

    def test_cancel_request_never_constructs_a_new_trade(self):
        action = Cancel(target="shares", scope=CancelScope.PLAN_SYMBOL)
        result = self.runner.build_order(action)
        request = self.factory.call_args.args[0]
        self.assertIs(result, self.factory.return_value)
        self.assertIs(request.action, action)
        self.assertIs(request.cancel_scope, CancelScope.PLAN_SYMBOL)
        self.assertIsNone(request.kind)
        self.assertIsNone(request.quantity)

    def test_unknown_target_fails_before_factory(self):
        action = Buy(target="ghost", sizing=1, order=self.action.order)
        with self.assertRaisesRegex(ValueError, "Undeclared order target"):
            self.runner.build_order(action)
        self.factory.assert_not_called()

    def test_price_reference_missing_fails_closed(self):
        with self.assertRaises(PlanConditionError):
            self.runner.build_order(self.action)
        self.factory.assert_not_called()

    def test_invalid_prices_fail_before_factory(self):
        for price in (0, -1, float("nan"), float("inf"), True):
            with self.subTest(price=price):
                self.runner._context = {"spy.bid": price}
                with self.assertRaises(PlanConditionError):
                    self.runner.build_order(self.action)
        self.factory.assert_not_called()

    def test_trade_and_cancel_do_not_accept_wrong_position(self):
        from schwab_cli.tradeplans.core import EquityPosition, Equity
        position = EquityPosition(alias="different", symbol=Equity("SPY"))
        with self.assertRaisesRegex(ValueError, "alias"):
            OrderRequest(
                action=Cancel(target="shares"), position=position,
                cancel_scope=CancelScope.PLAN_POSITION,
            )

    def test_order_request_is_immutable(self):
        from dataclasses import FrozenInstanceError
        self.runner._context = {"spy.bid": 500}
        self.runner.build_order(self.action)
        request = self.factory.call_args.args[0]
        with self.assertRaises(FrozenInstanceError):
            request.quantity = 500

    def test_close_without_quantity_requires_later_reconciliation(self):
        from schwab_cli.tradeplans.core import OrderSpec
        action = Close(target="shares", order=OrderSpec(OrderKind.MARKET, TimeInForce.DAY))
        self.runner.build_order(action)
        request = self.factory.call_args.args[0]
        self.assertIsNone(request.quantity)
        self.assertIsNone(request.limit_price)

    def test_factory_error_is_propagated_without_submission(self):
        self.runner._context = {"spy.bid": 500}
        self.factory.side_effect = RuntimeError("No authorized adapter")
        with self.assertRaisesRegex(RuntimeError, "No authorized adapter"):
            self.runner.build_order(self.action)

    def test_factory_must_return_a_concrete_handle(self):
        self.runner._context = {"spy.bid": 500}
        self.factory.return_value = None
        with self.assertRaisesRegex(TypeError, "no concrete order"):
            self.runner.build_order(self.action)

    def test_no_factory_still_blocks_live_execution(self):
        runner = StrategyRunner(self.strategy)
        with self.assertRaisesRegex(NotImplementedError, "SQLite reservations"):
            runner.build_order(self.action)


if __name__ == "__main__":
    unittest.main()
