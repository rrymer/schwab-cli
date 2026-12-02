"""Immutable contracts and nested hierarchy tests (no broker access)."""
import unittest
from abc import ABC
from dataclasses import FrozenInstanceError
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from schwab_cli.tradeplans.contracts import (
    ConditionEvaluator, Equity, Expression, Literal, Operation, Option, Reference,
    Stream, Symbol,
)
from schwab_cli.tradeplans.core import (
    Action, Advance, Buy, Close, DocumentLoader, EquityPosition, Order,
    OrderInstruction, OrderKind, OrderSpec, Repeat, Rule, Strategy,
    StrategyStep, TimeInForce,
)


def option(**changes):
    kwargs = dict(
        name="SPXW  261218P06000000", underlying=Symbol("SPX"),
        expiration=datetime(2026, 12, 18, 21, tzinfo=timezone.utc),
        strike=Decimal("6000"), right=Option.Right.PUT,
        multiplier=Decimal("100"), settlement_type=Option.Settlement.CASH,
        exercise_type=Option.Exercise.EUROPEAN,
    )
    kwargs.update(changes)
    return Option(**kwargs)


def strategy():
    close = Close(
        target="short_xyz", quantity=25,
        order=OrderSpec(OrderKind.MARKET, TimeInForce.DAY),
    )
    manage = StrategyStep(key="manage", destination="done", rules=(
        Rule(condition=Reference("positions.short_xyz.is_flat"), actions=(Advance(),), repeat=Repeat.ONCE),
        Rule(condition=Operation("<=", (Reference("xyz.ask"), Literal(85))),
             actions=(close,), repeat=Repeat.ONCE),
    ))
    done = StrategyStep(key="done", rules=())
    return Strategy(
        id="sample", name="short", entry=manage,
        steps={"done": done, "manage": manage},
        positions={"short_xyz": EquityPosition(alias="short_xyz", symbol=Equity("XYZ"))},
        streams=(Stream("xyz", "SCHWAB:XYZ", "quote"),),
    )


class ContractTests(unittest.TestCase):
    def test_base_interfaces_are_abstract(self):
        for cls in (Expression, Action, DocumentLoader, ConditionEvaluator,
                    Order, OrderInstruction):
            with self.subTest(cls=cls.__name__), self.assertRaises(TypeError):
                cls()

    def test_expression_tree_and_symbol_terms(self):
        expr = Operation("AND", (
            Operation(">", (Reference("xyz.ask"), Literal(85))),
            Reference("positions.short_xyz.is_flat"),
        ))
        self.assertEqual(expr.references(),
                         frozenset({"xyz.ask", "positions.short_xyz.is_flat"}))
        self.assertIsInstance(option(), Symbol)
        self.assertEqual(option().dte(option().expiration - timedelta(hours=36)), 1.5)
        for fields in (
            {"right": "PUT"}, {"settlement_type": "CASH"},
            {"expiration": datetime(2026, 12, 18)},
            {"strike": Decimal("-1")}, {"multiplier": Decimal("NaN")},
        ):
            with self.subTest(fields=fields), self.assertRaises((TypeError, ValueError)):
                option(**fields)

    def test_hierarchy_and_display(self):
        plan = strategy()
        self.assertIs(plan.entry, plan.steps["manage"])
        self.assertEqual(len(plan.entry.rules), 2)
        self.assertIsInstance(plan.entry.rules[0].actions[0], Advance)
        self.assertTrue(plan.validate_rules().valid)
        rendered = str(plan)
        self.assertIn("Strategy: sample:short", rendered)
        self.assertIn("manage -> done", rendered)
        self.assertIn("CLOSE", rendered)

    def test_contracts_frozen_and_no_implicit_graph_transition(self):
        plan = strategy()
        with self.assertRaises(FrozenInstanceError):
            plan.name = "changed"
        with self.assertRaises(TypeError):
            plan.steps["other"] = StrategyStep(key="other", rules=())
        self.assertEqual(plan.entry.destination, "done")
        self.assertFalse(hasattr(plan.entry, "transitions"))
        self.assertFalse(hasattr(plan, "strategy"))

    def test_structural_errors(self):
        plan = strategy()
        with self.assertRaises(ValueError):
            Strategy(id="x", name="x", entry=plan.entry,
                     steps={"other": plan.entry}, positions=plan.positions)
        with self.assertRaises(ValueError):
            StrategyStep(key="done", rules=(Rule(condition=Literal(True),
                                                actions=(Advance(),), repeat=Repeat.ONCE),))
        with self.assertRaises(ValueError):
            Rule(condition=Literal(True), actions=(), repeat=Repeat.ONCE)

    def test_loader_interface_can_be_implemented(self):
        class Dummy(DocumentLoader):
            def load(self, source):
                return strategy()
        self.assertIsInstance(Dummy().load("source"), Strategy)


if __name__ == "__main__":
    unittest.main()
