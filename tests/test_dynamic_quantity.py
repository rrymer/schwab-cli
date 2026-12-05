"""Dynamic action sizing uses immutable plan parameters and fresh observations."""
from dataclasses import replace
from unittest import TestCase
from tradeplans.execution.runner import StrategyRunner
from tradeplans.strategy.loader import YamlDocumentLoader
from tradeplans.strategy.evaluator import PlanConditionError
from tradeplans.strategy.contracts import Reference
from tradeplans.monitoring.strategy import observe_step
from tests.test_build_order import PLAN


class DynamicQuantityTests(TestCase):
    def setUp(self):
        self.source = PLAN.replace("  streams:", "  parameters: {target_quantity: 4}\n  streams:").replace(
            "sizing: 2", 'sizing: {op: "-", args: [{ref: parameters.target_quantity}, {ref: positions.shares.quantity}]}')
        self.plan = YamlDocumentLoader().load(self.source)
        self.runner = StrategyRunner(self.plan)
        self.action = self.plan.entry.rules[0].actions[0]

    def test_remaining_quantity_and_parameter_precedence(self):
        for owned in range(4):
            with self.subTest(owned=owned):
                self.runner._context = {"positions.shares.quantity": owned, "spy.bid": 500,
                                        "parameters.target_quantity": 999}
                self.assertEqual(self.runner.resolve_arguments(self.action).values["quantity"], 4-owned)

    def test_zero_negative_fractional_boolean_missing_quantity(self):
        for value in (0, -1, 1.5, True, float("inf"), float("nan"), None):
            with self.subTest(value=value):
                self.runner._context = {"spy.bid": 500, "positions.shares.quantity": value}
                action = replace(self.action, sizing=Reference("positions.shares.quantity"))
                with self.assertRaises(PlanConditionError):
                    self.runner.resolve_arguments(action)

    def test_unknown_action_reference_rejected(self):
        with self.assertRaises(ValueError):
            YamlDocumentLoader().load(self.source.replace("parameters.target_quantity", "parameters.ghost"))

    def test_parameter_in_predicate(self):
        plan = YamlDocumentLoader().load(self.source.replace("when: true",
            'when: {op: "<", args: [{ref: positions.shares.quantity}, {ref: parameters.target_quantity}]}'))
        self.assertTrue(observe_step(plan, {"positions.shares.quantity": 3}).triggered)
        self.assertFalse(observe_step(plan, {"positions.shares.quantity": 4}).triggered)
