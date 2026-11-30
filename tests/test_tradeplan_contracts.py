"""Contract-only tests: no network, accounts, broker or DSL parser needed."""
import unittest
from abc import ABC
from dataclasses import FrozenInstanceError
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from schwab_cli.tradeplans.semantics import Buy, SizingSpec

from schwab_cli.tradeplans.contracts import (
    Action, ActionExecutor, ConditionEvaluator, DocumentLoader,
    Equity, ExerciseType, Expression, GraphValidator, Literal, Operation, Option,
    OptionRight, SettlementType, PlanCompiler, PlanStep,
    Reference, Rule, SafeguardEvaluator, SemanticInterpreter, Strategy, Symbol,
    Stream, TradePlan, Transition,
)



def example_option(**overrides):
    fields = dict(
        name="SPXW  261218P06000000",
        underlying=Symbol("SPX"),
        expiration=datetime(2026, 12, 18, 21, tzinfo=timezone.utc),
        strike=Decimal("6000"),
        right=OptionRight.PUT,
        multiplier=Decimal("100"),
        settlement_type=SettlementType.CASH,
        exercise_type=ExerciseType.EUROPEAN,
    )
    fields.update(overrides)
    return Option(**fields)


def sample():
    stream = Stream("asset", "BACKTEST:SPY", "1h")
    condition = Operation("AND", (
        Operation(">", (Reference("asset.close"), Literal(100))),
        Operation("=", (Reference("POSITION.asset"), Literal(0))),
    ))
    action = Buy(target="asset", sizing=SizingSpec(Literal(1)))
    strategy = Strategy("test", 1, (stream,), (Rule(condition, (action,)),))
    plan = TradePlan("plan-1", strategy, "enter", (
        PlanStep("enter", (action,), (Transition("END"),)),
        PlanStep("END", terminal=True),
    ))
    return strategy, plan


class TradePlanContractTests(unittest.TestCase):
    def test_print_plan_is_readable_and_preserves_repr(self):
        strategy, plan = sample()
        rendered = str(plan)
        self.assertIn("TradePlan: plan-1", rendered)
        self.assertIn("Strategy: test (v1)", rendered)
        self.assertIn("asset: BACKTEST:SPY [1h]", rendered)
        self.assertIn("when:", rendered)
        self.assertIn("BUY:", rendered)
        self.assertIn("next: END", rendered)
        self.assertIn("END [terminal]", rendered)
        self.assertIn("TradePlan(identifier=", repr(plan))
        self.assertEqual(str(plan), rendered)
        self.assertEqual(strategy.name, "test")

    def test_abcs_are_not_instantiable(self):
        for cls in (Expression, Action, DocumentLoader, SemanticInterpreter,
                    PlanCompiler, GraphValidator, ConditionEvaluator,
                    SafeguardEvaluator, ActionExecutor):
            with self.subTest(cls=cls.__name__), self.assertRaises(TypeError):
                cls()

    def test_expression_tree_collects_references_without_evaluation(self):
        strategy, _ = sample()
        refs = strategy.rules[0].condition.references()
        self.assertEqual(refs, frozenset({"asset.close", "POSITION.asset"}))
        self.assertEqual(Literal(None).references(), frozenset())
        with self.assertRaises(TypeError):
            Operation("AND", (Literal(True), "not an expression"))

    def test_symbols_are_typed_references(self):
        for symbol in (Equity("SPY"), Equity("QQQ"), example_option()):
            self.assertIsInstance(symbol, Symbol)
            self.assertIsInstance(symbol, Reference)
            self.assertIsInstance(symbol, Expression)
            self.assertEqual(symbol.references(), frozenset({symbol.name}))
        self.assertNotIsInstance(example_option(), Equity)
        with self.assertRaises(ValueError):
            example_option(name=" ")
        option_order = Buy(target=example_option(),
                           sizing=SizingSpec(Literal(1)))
        self.assertIsInstance(option_order.target, Option)
        self.assertEqual(option_order.target.underlying, Symbol("SPX"))
        with self.assertRaises(TypeError):
            Option("SPXW  261218P06000000")
        with self.assertRaises(TypeError):
            example_option(underlying="SPX")

    def test_option_contract_terms_and_dte(self):
        option = example_option()
        self.assertEqual(option.right, OptionRight.PUT)
        self.assertEqual(option.exercise_type, ExerciseType.EUROPEAN)
        self.assertEqual(option.settlement_type, SettlementType.CASH)
        self.assertEqual(option.strike, Decimal("6000"))
        self.assertEqual(option.multiplier, Decimal("100"))
        self.assertEqual(option.dte(option.expiration - timedelta(hours=36)), 1.5)
        self.assertEqual(option.dte(option.expiration + timedelta(days=1)), -1)
        self.assertEqual(option.dte(datetime(2026, 12, 18, 16, tzinfo=timezone.utc)), 5 / 24)
        for attr, invalid in (
            ("expiration", datetime(2026, 12, 18)),
            ("strike", Decimal("NaN")),
            ("strike", Decimal("0")),
            ("multiplier", Decimal("-1")),
            ("right", "PUT"),
            ("settlement_type", "CASH"),
            ("exercise_type", "EUROPEAN"),
        ):
            with self.subTest(attr=attr, invalid=invalid), self.assertRaises((ValueError, TypeError)):
                example_option(**{attr: invalid})
        with self.assertRaises(TypeError):
            example_option().dte("2026-12-18")
        with self.assertRaises(ValueError):
            option.dte(datetime(2026, 12, 18))
        with self.assertRaises(TypeError):
            Option("SPXW  261218P06000000", underlying=Symbol("SPX"))

    def test_strategy_rule_and_action_validation(self):
        strategy, plan = sample()
        self.assertEqual(strategy.rules[0].actions[0].verb, "BUY")
        self.assertEqual(plan.steps[0].transitions[0].destination, "END")
        with self.assertRaises(ValueError):
            Rule(Literal(True), ())
        with self.assertRaises(ValueError):
            Strategy("bad", -1, strategy.streams)
        with self.assertRaises(ValueError):
            Strategy("bad", 1, ())
        with self.assertRaises(ValueError):
            Reference(" ")
        with self.assertRaises(ValueError):
            Buy(target=" ", sizing=SizingSpec(Literal(1)))

    def test_models_are_frozen_at_top_level(self):
        strategy, plan = sample()
        with self.assertRaises(FrozenInstanceError):
            strategy.name = "mutated"
        with self.assertRaises(FrozenInstanceError):
            plan.entry = "changed"

    def test_interpreter_and_validator_can_be_implemented_separately(self):
        class StubLoader(DocumentLoader):
            def load(self, source):
                return {"source": source}

        class StubInterpreter(SemanticInterpreter):
            def interpret(self, document):
                self.last_document = document
                return sample()[0]

        class StubCompiler(PlanCompiler):
            def compile(self, strategy, document):
                return sample()[1]

        class StubValidator(GraphValidator):
            def validate(self, plan):
                if plan.entry not in {step.identifier for step in plan.steps}:
                    raise ValueError("Unknown entry")

        loader = StubLoader()
        interpreter = StubInterpreter()
        source = loader.load("document")
        strategy = interpreter.interpret(source)
        plan = StubCompiler().compile(strategy, source)
        self.assertEqual(interpreter.last_document, {"source": "document"})
        self.assertIsNone(StubValidator().validate(plan))


if __name__ == "__main__":
    unittest.main()
