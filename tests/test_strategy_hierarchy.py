"""End-to-end loading, observation, and formatting for the nested hierarchy."""
import unittest

from schwab_cli.tradeplans import Strategy, YamlDocumentLoader
from schwab_cli.tradeplans.core import Advance, Close, Repeat
from schwab_cli.tradeplans.monitor import observe_step
from schwab_cli.tradeplans.semantics import TradePlanSemanticError


SHORT = """
strategy:
  id: demo
  name: short_xyz
  version: 1
  streams:
    xyz: {source: 'SCHWAB:XYZ', timeframe: quote}
  positions:
    short_xyz: {type: EQUITY, symbol: XYZ}
  entry: entry
  steps:
    manage:
      destination: done
      rules:
        - id: 10
          name: flat
          repeat: ONCE
          when: {ref: positions.short_xyz.is_flat}
          actions: [{action: ADVANCE}]
        - id: 20
          name: take_profit
          repeat: ONCE
          when: {op: '<=', args: [{ref: xyz.ask}, 80]}
          actions:
            - {action: CLOSE, target: short_xyz, quantity: 25,
               order: {type: MARKET, tif: DAY}}
    done:
      rules: []
    entry:
      destination: manage
      rules:
        - repeat: ONCE
          repeat: ONCE
          when: {op: '<', args: [{ref: positions.short_xyz.quantity}, 0]}
          actions: [{action: ADVANCE}]
        - repeat: ONCE
          repeat: ONCE
          when: {op: '<=', args: [{ref: xyz.bid}, 100]}
          actions:
            - {action: SELL, target: short_xyz, sizing: 100,
               order: {type: MARKET, tif: DAY}}
"""



class StrategyHierarchyTests(unittest.TestCase):
    def test_loader_returns_nested_strategy_and_resolved_entry(self):
        result = YamlDocumentLoader().load(SHORT)
        assert isinstance(result, Strategy)
        assert result.entry is result.steps["entry"]
        assert list(result.steps) == ["manage", "done", "entry"]
        assert len(result.steps["manage"].rules) == 2
        assert isinstance(result.steps["manage"].rules[0].actions[0], Advance)
        assert isinstance(result.steps["manage"].rules[1].actions[0], Close)
        assert result.steps["manage"].rules[1].repeat is Repeat.ONCE
        assert "take_profit" in str(result)


    def test_read_only_monitor_uses_priority_stack_without_advancing(self):
        plan = YamlDocumentLoader().load(SHORT)
        value = observe_step(plan, {
            "positions.short_xyz.is_flat": False, "xyz.ask": 75,
            "positions.short_xyz.quantity": -100, "xyz.bid": 99,
        }, step_name="manage")
        assert value.triggered and value.action == "CLOSE"
        assert value.next_step is None

        flat = observe_step(plan, {
            "positions.short_xyz.is_flat": True, "xyz.ask": 75,
        }, step_name="manage")
        assert flat.action == "ADVANCE" and flat.next_step == "done"

        quiet = observe_step(plan, {
            "positions.short_xyz.is_flat": False, "xyz.ask": 100,
        }, step_name="manage")
        assert quiet.triggered is False and quiet.next_step is None


    def test_loader_rejects_old_graph_explicitly(self):
        with self.assertRaisesRegex(TradePlanSemanticError, "Legacy plan.blocks"):
            YamlDocumentLoader().load("""
    strategy: {name: legacy, version: 1}
    plan: {id: legacy, entry: enter, blocks: {}}
    """)


    def test_loader_rejects_missing_destination_and_cycle(self):
        with self.assertRaisesRegex(TradePlanSemanticError, "unknown destination"):
            YamlDocumentLoader().load(SHORT.replace("destination: done", "destination: gone"))
        with self.assertRaisesRegex(TradePlanSemanticError, "cycle"):
            YamlDocumentLoader().load(SHORT.replace("    done:\n      rules: []",
                                                       "    done:\n      destination: manage\n      rules: []"))


    def test_loader_rejects_repeating_day_limit_once(self):
        source = SHORT.replace(
            "order: {type: MARKET, tif: DAY}}",
            "order: {type: LIMIT, tif: DAY, limit_price: 95}}",
        )
        with self.assertRaisesRegex(TradePlanSemanticError, "LIMIT \\+ DAY \\+ ONCE"):
            YamlDocumentLoader().load(source)


    def test_loader_rejects_advance_metadata(self):
        with self.assertRaisesRegex(TradePlanSemanticError, "unsupported fields"):
            YamlDocumentLoader().load(
                SHORT.replace("{action: ADVANCE}", "{action: ADVANCE}")
            )


    def test_loader_canonicalizes_legacy_position_refs(self):
        plan = YamlDocumentLoader().load(
            SHORT.replace("positions.short_xyz.quantity", "POSITION.short_xyz")
        )
        rule = plan.steps["entry"].rules[0]
        assert rule.condition.references() == frozenset({"positions.short_xyz.quantity"})


    def test_loader_rejects_undeclared_position_reference(self):
        with self.assertRaisesRegex(TradePlanSemanticError, "unknown position reference"):
            YamlDocumentLoader().load(SHORT.replace(
                "positions.short_xyz.is_flat", "positions.ghost.is_flat"
            ))


    def test_user_can_request_optional_rule_order_lint_later(self):
        source = SHORT.replace("id: 10\n          name: flat", "id: 30\n          name: flat")
        source = source.replace("id: 20\n          name: take_profit", "id: 10\n          name: take_profit")
        plan = YamlDocumentLoader().load(source)
        assert plan.validate_rules(check_style=False).valid
        assert any("increase" in issue for issue in plan.validate_rules().errors)


    def test_parser_reports_nested_location_for_malformed_action(self):
        source = SHORT.replace("sizing: 100", "sizing: false")
        with self.assertRaisesRegex(TradePlanSemanticError, r"strategy\.steps\.entry\.rules\[1\]\.actions\[0\]\.sizing"):
            YamlDocumentLoader().load(source)


    def test_action_order_is_not_derived_from_numeric_ids(self):
        plan = YamlDocumentLoader().load(SHORT)
        actions = plan.steps["manage"].rules[1].actions
        assert [action.verb for action in actions] == ["CLOSE"]
        assert plan.steps["manage"].destination == "done"
        assert plan.steps["manage"].rules[0].id == 10
        assert plan.steps["manage"].rules[1].id == 20


    def test_parser_rejects_invalid_expression_arity_and_deprecated_actions(self):
        malformed = SHORT.replace(
            "args: [{ref: xyz.ask}, 80]", "args: [{ref: xyz.ask}]"
        )
        with self.assertRaisesRegex(TradePlanSemanticError, "requires 2 operand"):
            YamlDocumentLoader().load(malformed)

        deprecated = SHORT.replace("action: SELL", "action: STOP")
        with self.assertRaisesRegex(TradePlanSemanticError, "unsupported action 'STOP'"):
            YamlDocumentLoader().load(deprecated)


    def test_parser_rejects_missing_repeat_without_inference(self):
        source = SHORT.replace("          repeat: ONCE\n          when: {op: '<=', args: [{ref: xyz.bid}, 100]}", "          when: {op: '<=', args: [{ref: xyz.bid}, 100]}")
        with self.assertRaisesRegex(TradePlanSemanticError, "rule requires explicit repeat"):
            YamlDocumentLoader().load(source)

    def test_parse_rejects_explicit_null_repeat_and_bad_order_enum(self):
        source = SHORT.replace("          repeat: ONCE\n          when: {op: '<=', args: [{ref: xyz.bid}, 100]}", "          repeat: null\n          when: {op: '<=', args: [{ref: xyz.bid}, 100]}")
        with self.assertRaisesRegex(TradePlanSemanticError, "repeat"):
            YamlDocumentLoader().load(source)

        source = SHORT.replace("type: MARKET, tif: DAY", "type: BANANA, tif: DAY")
        with self.assertRaisesRegex(TradePlanSemanticError, "unsupported value 'BANANA'"):
            YamlDocumentLoader().load(source)


if __name__ == "__main__":
    unittest.main()
