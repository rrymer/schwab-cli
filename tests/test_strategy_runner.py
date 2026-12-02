"""Network-free tests of the linear StrategyRunner flow."""

import unittest
from unittest.mock import Mock, patch

from schwab_cli.execution import StrategyRunner
from schwab_cli.tradeplans.core import Advance, Cancel, CancelScope, Log, Repeat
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
        - repeat: ONCE
          when: {op: ">", args: [{ref: spy.close}, 500]}
          actions:
            - {action: LOG, message: "first"}
        - repeat: ONCE
          when: {op: "<", args: [{ref: spy.close}, 400]}
          actions:
            - {action: LOG, message: "second"}
    done:
      rules: []
"""


class RecordingRunner(StrategyRunner):
    """Offline test double: records actions, never talks to Schwab."""

    def __init__(self, strategy, **kwargs):
        super().__init__(strategy, **kwargs)
        self.actions = []

    def act(self, action):
        self.actions.append(action)


class StrategyRunnerTests(unittest.TestCase):
    def setUp(self):
        self.strategy = YamlDocumentLoader().load(PLAN)

    def test_step_rule_actions_act_matches_monitor(self):
        runner = RecordingRunner(self.strategy)
        for price in (350, 450, 550):
            with self.subTest(price=price):
                runner.actions.clear()
                context = {"spy.close": price}
                self.assertFalse(runner.update(context))
                preview = observe_step(self.strategy, context)
                self.assertEqual(bool(runner.actions), preview.triggered)
                self.assertEqual(
                    ", ".join(action.verb for action in runner.actions),
                    preview.action,
                )
        self.assertEqual(runner.get_step().key, "enter")

    def test_rule_once_consumes_complete_action_sequence(self):
        runner = RecordingRunner(self.strategy)
        runner.update({"spy.close": 550})
        runner.update({"spy.close": 550})
        self.assertEqual([a.message for a in runner.actions], ["first"])

    def test_consumed_true_rule_does_not_shadow_lower_rule(self):
        plan = YamlDocumentLoader().load(PLAN.replace(
            'when: {op: "<", args: [{ref: spy.close}, 400]}',
            'when: {op: ">", args: [{ref: spy.close}, 400]}',
        ))
        runner = RecordingRunner(plan)
        runner.update({"spy.close": 550})
        runner.update({"spy.close": 550})
        self.assertEqual([a.message for a in runner.actions], ["first", "second"])

    def test_rule_on_false_requires_fresh_false_then_true(self):
        plan = YamlDocumentLoader().load(PLAN.replace(
            "- repeat: ONCE", "- repeat: ON_FALSE", 1
        ))
        runner = RecordingRunner(plan)
        runner.update({"spy.close": 550})
        runner.update({"spy.close": 550})
        runner.update({"spy.close": 450})  # Observed FALSE, rearms the rule.
        runner.update({"spy.close": 550})
        self.assertEqual([a.message for a in runner.actions], ["first", "first"])

    def test_rule_always_repeats_after_prior_resolved_pass(self):
        plan = YamlDocumentLoader().load(PLAN.replace(
            "- repeat: ONCE", "- repeat: ALWAYS", 1
        ))
        runner = RecordingRunner(plan)
        runner.update({"spy.close": 550})
        runner.update({"spy.close": 550})
        self.assertEqual([a.message for a in runner.actions], ["first", "first"])

    def test_evaluates_lower_priority_predicates(self):
        evaluator = Mock()
        evaluator.evaluate.side_effect = [True, False]
        runner = RecordingRunner(self.strategy, evaluator=evaluator)
        runner.update({})
        self.assertEqual([a.message for a in runner.actions], ["first"])
        self.assertEqual(evaluator.evaluate.call_count, 2)

    def test_actions_run_in_order(self):
        plan = YamlDocumentLoader().load(PLAN.replace(
            '- {action: LOG, message: "first"}',
            '- {action: LOG, message: "first"}\n'
            '            - {action: LOG, message: "next"}',
        ))
        runner = RecordingRunner(plan)
        runner.update({"spy.close": 550})
        self.assertEqual([a.message for a in runner.actions], ["first", "next"])

    def test_log_action_uses_process_log(self):
        runner = StrategyRunner(self.strategy)
        with patch.object(runner, "process_log") as process_log, patch.object(
            runner, "process_order"
        ) as process_order:
            self.assertFalse(runner.update({"spy.close": 550}))
            process_log.assert_called_once()
            self.assertIsInstance(process_log.call_args.args[0], Log)
            process_order.assert_not_called()

    def test_process_log_emits_message(self):
        runner = StrategyRunner(self.strategy)
        with self.assertLogs("schwab_cli.execution.runner", level="INFO") as logs:
            runner.update({"spy.close": 550})
        self.assertEqual(logs.output, ["INFO:schwab_cli.execution.runner:demo_runner: first"])

    def test_trade_action_dispatches_to_process_order(self):
        plan = YamlDocumentLoader().load(PLAN.replace(
            '- {action: LOG, message: "first"}',
            '- {action: BUY, target: shares, sizing: 1, '
            'order: {type: MARKET, tif: DAY}}',
        ))
        runner = StrategyRunner(plan)
        with patch.object(runner, "process_order") as process_order, patch.object(
            runner, "process_log"
        ) as process_log:
            runner.update({"spy.close": 550})
            process_order.assert_called_once()
            self.assertEqual(process_order.call_args.args[0].verb, "BUY")
            process_log.assert_not_called()

    def test_default_process_order_fails_closed(self):
        plan = YamlDocumentLoader().load(PLAN.replace(
            '- {action: LOG, message: "first"}',
            '- {action: BUY, target: shares, sizing: 1, '
            'order: {type: MARKET, tif: DAY}}',
        ))
        runner = StrategyRunner(plan)
        with self.assertRaisesRegex(NotImplementedError, "SQLite reservations"):
            runner.update({"spy.close": 550})
        self.assertEqual(runner.active_step_key, "enter")

    def test_cancel_uses_order_management_not_log(self):
        runner = StrategyRunner(self.strategy)
        action = Cancel(target="shares", scope=CancelScope.PLAN_POSITION)
        with patch.object(runner, "process_order") as process_order:
            runner.act(action)
            process_order.assert_called_once_with(action)

    def test_unknown_action_fails_closed(self):
        runner = StrategyRunner(self.strategy)
        with self.assertRaisesRegex(TypeError, "Unsupported strategy action"):
            runner.act(Advance())

    def test_no_matching_rule_does_not_act(self):
        runner = StrategyRunner(self.strategy)
        self.assertFalse(runner.update({"spy.close": 450}))
        self.assertEqual(runner.get_step().key, "enter")

    def test_update_stream_refreshes_observations(self):
        observations = Mock(side_effect=[
            {"spy.close": 450}, {"spy.close": 550},
        ])
        runner = RecordingRunner(self.strategy, observations=observations)
        self.assertFalse(runner.update())
        self.assertEqual(runner.actions, [])
        self.assertFalse(runner.update())
        self.assertEqual([action.message for action in runner.actions], ["first"])
        self.assertEqual(observations.call_count, 2)
        self.assertIsNone(runner._context)

    @patch("schwab_cli.execution.runner.schwab_snapshot")
    def test_default_stream_source_uses_monitor_adapter(self, snapshot):
        snapshot.return_value = {"spy.close": 450}
        runner = StrategyRunner(self.strategy)
        self.assertFalse(runner.update())
        snapshot.assert_called_once_with(self.strategy)

    def test_explicit_context_is_only_a_test_override(self):
        observations = Mock(side_effect=AssertionError("must not fetch"))
        runner = RecordingRunner(self.strategy, observations=observations)
        self.assertFalse(runner.update({"spy.close": 550}))
        self.assertEqual([action.message for action in runner.actions], ["first"])
        observations.assert_not_called()

    def test_invalid_observation_provider_fails_closed(self):
        observations = Mock(return_value=None)
        runner = RecordingRunner(self.strategy, observations=observations)
        with self.assertRaisesRegex(TypeError, "mapping"):
            runner.update()
        self.assertEqual(runner.actions, [])
        self.assertIsNone(runner._context)

    def test_missing_snapshot_and_bad_values_fail_closed(self):
        runner = RecordingRunner(self.strategy)
        with self.assertRaises(PlanConditionError):
            runner.update({"spy.close": float("nan")})
        self.assertEqual(runner.actions, [])
        self.assertIsNone(runner._context)

    def test_nonboolean_predicate_is_rejected_before_act(self):
        evaluator = Mock()
        evaluator.evaluate.return_value = 1
        runner = RecordingRunner(self.strategy, evaluator=evaluator)
        with self.assertRaisesRegex(PlanConditionError, "boolean"):
            runner.update({})
        self.assertEqual(runner.actions, [])

    def test_active_step_may_be_restored(self):
        runner = StrategyRunner(self.strategy, active_step_key="done")
        self.assertTrue(runner.update({}))
        self.assertEqual(runner.get_step().key, "done")

    def test_advance_updates_active_step_to_destination(self):
        plan = YamlDocumentLoader().load(PLAN.replace(
            '- {action: LOG, message: "first"}',
            '- {action: ADVANCE}',
        ))
        runner = StrategyRunner(plan)
        self.assertFalse(runner.update({"spy.close": 550}))
        self.assertEqual(runner.active_step_key, "done")
        self.assertEqual(runner.get_step(), plan.steps["done"])
        # The terminal step has no rules and must not advance implicitly.
        self.assertTrue(runner.update({}))
        self.assertEqual(runner.active_step_key, "done")

    def test_advance_calls_dedicated_method_not_act(self):
        plan = YamlDocumentLoader().load(PLAN.replace(
            '- {action: LOG, message: "first"}',
            '- {action: ADVANCE}',
        ))
        class TrackingRunner(RecordingRunner):
            def __init__(self, strategy):
                super().__init__(strategy)
                self.advances = 0

            def advance_step(self):
                self.advances += 1

        runner = TrackingRunner(plan)
        runner.update({"spy.close": 550})
        self.assertEqual(runner.advances, 1)
        self.assertEqual(runner.actions, [])
        self.assertEqual(runner.active_step_key, "enter")

    def test_advance_step_directly_uses_current_destination(self):
        runner = StrategyRunner(self.strategy)
        runner.advance_step()
        self.assertEqual(runner.active_step_key, "done")
        with self.assertRaisesRegex(ValueError, "no destination"):
            runner.advance_step()
        self.assertEqual(runner.active_step_key, "done")

    def test_advance_rejects_terminal_step(self):
        runner = StrategyRunner(self.strategy, active_step_key="done")
        with self.assertRaisesRegex(ValueError, "no destination"):
            runner.advance_step()

    def test_nonterminal_step_returns_false_and_terminal_is_true(self):
        runner = RecordingRunner(self.strategy)
        self.assertFalse(runner.get_step().is_terminal)
        self.assertFalse(runner.update({"spy.close": 450}))
        runner.advance_step()
        self.assertTrue(runner.get_step().is_terminal)
        self.assertTrue(runner.update())  # Terminal requires no market snapshot.
        self.assertEqual(runner.actions, [])

    def test_invalid_active_step_rejected(self):
        with self.assertRaisesRegex(ValueError, "Unknown active step"):
            StrategyRunner(self.strategy, active_step_key="missing")


if __name__ == "__main__":
    unittest.main()
