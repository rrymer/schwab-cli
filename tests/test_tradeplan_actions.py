"""Tests for stateless action declarations with repetition owned by Rules."""
import unittest
from dataclasses import FrozenInstanceError

from tradeplans.strategy.contracts import Literal, Reference
from tradeplans.strategy.core import (
    Action, Advance, Buy, Cancel, CancelScope, Close, Log, NamedAction, Open,
    OrderKind, OrderSpec, Sell, TimeInForce, Trade,
)
from tradeplans.strategy.semantics import (
    ActionCompiler, ExpressionCompiler, TradePlanSemanticError,
)


class ActionTests(unittest.TestCase):
    def setUp(self):
        self.compiler = ActionCompiler()

    def action(self, verb, **fields):
        return self.compiler.compile({"action": verb, **fields})

    def test_stateless_abstract_actions(self):
        with self.assertRaises(TypeError):
            Action()
        with self.assertRaises(TypeError):
            Trade(target="short", order=OrderSpec(OrderKind.MARKET, TimeInForce.DAY))
        buy = self.action("BUY", target="short", sizing=100)
        self.assertIsInstance(buy, Buy)
        self.assertEqual(buy.verb, "BUY")
        self.assertFalse(hasattr(buy, "repeat"))
        with self.assertRaises(FrozenInstanceError):
            buy.target = "different"

    def test_action_variants_and_metadata(self):
        for name, expected in (("SELL", Sell), ("OPEN", Open), ("CLOSE", Close),
                               ("CANCEL", Cancel), ("LOG", Log)):
            kwargs = {"target": "short"} if name in ("CANCEL", "CLOSE") else (
                {"target": "short", "sizing": 1} if name in ("SELL", "OPEN")
                else {"message": "hello"})
            if name == "OPEN":
                kwargs["order"] = {"type": "LIMIT", "tif": "GTC",
                                   "limit_price": 5, "price_effect": "CREDIT"}
            value = self.action(name, id=10, name="test", **kwargs)
            self.assertIsInstance(value, expected)
            self.assertEqual((value.id, value.name), (10, "test"))

    def test_advance_is_a_named_action(self):
        action = Advance(id=10, name="go")
        self.assertIsInstance(action, NamedAction)
        self.assertEqual(action.id, 10)
        self.assertEqual(action.name, "go")

    def test_advance_is_restricted_to_exactly_action_key(self):
        self.assertEqual(self.action("ADVANCE"), Advance())
        for extra in ({"repeat": "ONCE"}, {"name": "go"}, {"id": 10},
                      {"message": "done"}, {"target": "short"}):
            with self.subTest(extra=extra), self.assertRaises(TradePlanSemanticError):
                self.action("ADVANCE", **extra)

    def test_repeat_is_not_allowed_on_actions(self):
        for data in (
            {"action": "BUY", "target": "short", "sizing": 1, "repeat": "ONCE"},
            {"action": "LOG", "message": "hello", "repeat": "ALWAYS"},
            {"action": "CANCEL", "target": "short", "repeat": "ON_FALSE"},
        ):
            with self.subTest(data=data), self.assertRaisesRegex(
                TradePlanSemanticError, "unsupported fields"
            ):
                self.compiler.compile(data)

    def test_order_syntax_is_independent_of_rule_repeat(self):
        action = self.action(
            "CLOSE", target="short",
            order={"type": "LIMIT", "tif": "DAY", "limit_price": 102},
        )
        self.assertEqual(action.order.kind, OrderKind.LIMIT)
        self.assertEqual(action.order.limit_price, Literal(102))
        self.assertFalse(hasattr(action, "repeat"))

    def test_position_scoped_cancel(self):
        cancel = self.action("CANCEL", target="short", scope="PLAN_POSITION")
        self.assertEqual(cancel.scope, CancelScope.PLAN_POSITION)

    def test_malformed_action_and_order_are_rejected(self):
        invalid = (
            {"action": "RESIZE", "target": "short"},
            {"action": "BUY", "target": "short", "sizing": -2},
            {"action": "CLOSE", "target": "short",
             "order": {"type": "LIMIT", "tif": "DAY"}},
            {"action": "CLOSE", "target": "short",
             "order": {"type": "MARKET", "limit_price": 10}},
            {"action": "BUY", "target": "short", "sizing": 1, "id": "x"},
        )
        for data in invalid:
            with self.subTest(data=data), self.assertRaises((ValueError, TypeError)):
                self.compiler.compile(data)

    def test_expression_compiler_normalizes_legacy_alias(self):
        expr = ExpressionCompiler().compile({"ref": "POSITION.short"})
        self.assertEqual(expr, Reference("positions.short.quantity"))


if __name__ == "__main__":
    unittest.main()
