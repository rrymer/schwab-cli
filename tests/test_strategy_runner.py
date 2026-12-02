"""Network-free tests of the initial sequential StrategyRunner."""

import unittest
from unittest.mock import Mock

from schwab_cli.execution import StrategyRunner
from schwab_cli.tradeplans.loader import YamlDocumentLoader
from schwab_cli.tradeplans.monitor import PlanConditionError, observe_step


PLAN = """
strategy:
  id: demo_runner
  name: demo
  version: 1
  streams:
    spy: {source: "SCHWAB:SPY", timeframe: quote}
  positions:
    shares: {type: EQUITY, symbol: SPY}
  entry: enter
  steps:
    enter:
      destination: done
      rules:
        - when: {op: ">", args: [{ref: spy.close}, 500]}
          actions:
            - {action: LOG, message: "first", repeat: ONCE}
        - when: {op: "<", args: [{ref: spy.close}, 400]}
          actions:
            - {action: LOG, message: "second", repeat: ALWAYS}
    done:
      rules: []
"""


class StrategyRunnerTests(unittest.TestCase):
    def setUp(self):
        self.strategy = YamlDocumentLoader().load(PLAN)

    def test_shares_monitor_predicate_semantics(self):
        runner = StrategyRunner(self.strategy)
        for price in (350, 450, 550):
            with self.subTest(price=price):
                context = {"spy.close": price}
                decision = runner.update(context)
                preview = observe_step(self.strategy, context)
                self.assertEqual(decision.triggered, preview.triggered)
                self.assertEqual(
                    ", ".join(action.verb for action in decision.actions),
                    preview.action,
                )
        self.assertEqual(runner.active_step_key, "enter")

    def test_all_predicates_evaluated_including_lower_priority(self):
        evaluator = Mock()
        evaluator.evaluate.side_effect = [True, False]
        runner = StrategyRunner(self.strategy, evaluator=evaluator)
        decision = runner.update({})
        self.assertEqual(decision.rule_index, 0)
        self.assertEqual(evaluator.evaluate.call_count, 2)

    def test_update_does_not_advance_or_invoke_actions(self):
        runner = StrategyRunner(self.strategy)
        first = runner.update({"spy.close": 550})
        second = runner.update({"spy.close": 550})
        self.assertEqual(first, second)
        self.assertEqual(runner.active_step_key, "enter")
        self.assertIs(runner.last_decision, second)

    def test_observation_provider_can_be_injected(self):
        observations = Mock(return_value={"spy.close": 450})
        runner = StrategyRunner(self.strategy, observations=observations)
        self.assertFalse(runner.update().triggered)
        observations.assert_called_once_with()

    def test_missing_snapshot_and_bad_values_fail_closed(self):
        runner = StrategyRunner(self.strategy)
        with self.assertRaises(ValueError):
            runner.update()
        with self.assertRaises(PlanConditionError):
            runner.update({"spy.close": float("nan")})
        self.assertIsNone(runner.last_decision)

    def test_nonboolean_predicate_is_rejected(self):
        evaluator = Mock()
        evaluator.evaluate.return_value = 1
        runner = StrategyRunner(self.strategy, evaluator=evaluator)
        with self.assertRaisesRegex(PlanConditionError, "boolean"):
            runner.update({})


if __name__ == "__main__":
    unittest.main()
