"""End-to-end loading, observation, and formatting for the nested hierarchy."""
import pytest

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
          when: {ref: positions.short_xyz.is_flat}
          actions: [{action: ADVANCE}]
        - id: 20
          name: take_profit
          when: {op: '<=', args: [{ref: xyz.ask}, 80]}
          actions:
            - {action: CLOSE, target: short_xyz, quantity: 25, repeat: ONCE,
               order: {type: MARKET, tif: DAY}}
    done:
      rules: []
    entry:
      destination: manage
      rules:
        - when: {op: '<', args: [{ref: positions.short_xyz.quantity}, 0]}
          actions: [{action: ADVANCE}]
        - when: {op: '<=', args: [{ref: xyz.bid}, 100]}
          actions:
            - {action: SELL, target: short_xyz, sizing: 100, repeat: ONCE,
               order: {type: MARKET, tif: DAY}}
"""


def test_loader_returns_nested_strategy_and_resolved_entry():
    result = YamlDocumentLoader().load(SHORT)
    assert isinstance(result, Strategy)
    assert result.entry is result.steps["entry"]
    assert list(result.steps) == ["manage", "done", "entry"]
    assert len(result.steps["manage"].rules) == 2
    assert isinstance(result.steps["manage"].rules[0].actions[0], Advance)
    assert isinstance(result.steps["manage"].rules[1].actions[0], Close)
    assert result.steps["manage"].rules[1].actions[0].repeat is Repeat.ONCE
    assert "take_profit" in str(result)


def test_read_only_monitor_uses_priority_stack_without_advancing():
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


def test_loader_rejects_old_graph_explicitly():
    with pytest.raises(TradePlanSemanticError, match="Legacy plan.blocks"):
        YamlDocumentLoader().load("""
strategy: {name: legacy, version: 1}
plan: {id: legacy, entry: enter, blocks: {}}
""")


def test_loader_rejects_missing_destination_and_cycle():
    with pytest.raises(TradePlanSemanticError, match="unknown destination"):
        YamlDocumentLoader().load(SHORT.replace("destination: done", "destination: gone"))
    with pytest.raises(TradePlanSemanticError, match="cycle"):
        YamlDocumentLoader().load(SHORT.replace("    done:\n      rules: []",
                                                   "    done:\n      destination: manage\n      rules: []"))


def test_loader_rejects_repeating_day_limit_once():
    source = SHORT.replace(
        "order: {type: MARKET, tif: DAY}}",
        "order: {type: LIMIT, tif: DAY, limit_price: 95}}",
    )
    with pytest.raises(TradePlanSemanticError, match="LIMIT \\+ DAY \\+ ONCE"):
        YamlDocumentLoader().load(source)


def test_loader_rejects_advance_metadata():
    with pytest.raises(TradePlanSemanticError, match="unsupported fields"):
        YamlDocumentLoader().load(
            SHORT.replace("{action: ADVANCE}", "{action: ADVANCE, repeat: ONCE}")
        )


def test_loader_canonicalizes_legacy_position_refs():
    plan = YamlDocumentLoader().load(
        SHORT.replace("positions.short_xyz.quantity", "POSITION.short_xyz")
    )
    rule = plan.steps["entry"].rules[0]
    assert rule.condition.references() == frozenset({"positions.short_xyz.quantity"})


def test_loader_rejects_undeclared_position_reference():
    with pytest.raises(TradePlanSemanticError, match="unknown position reference"):
        YamlDocumentLoader().load(SHORT.replace(
            "positions.short_xyz.is_flat", "positions.ghost.is_flat"
        ))


def test_user_can_request_optional_rule_order_lint_later():
    source = SHORT.replace("id: 10\n          name: flat", "id: 30\n          name: flat")
    source = source.replace("id: 20\n          name: take_profit", "id: 10\n          name: take_profit")
    plan = YamlDocumentLoader().load(source)
    assert plan.validate_rules(check_style=False).valid
    assert any("increase" in issue for issue in plan.validate_rules().errors)


def test_parser_reports_nested_location_for_malformed_action():
    source = SHORT.replace("sizing: 100, repeat: ONCE", "sizing: false, repeat: ONCE")
    with pytest.raises(
        TradePlanSemanticError,
        match=r"strategy\.steps\.entry\.rules\[1\]\.actions\[0\]\.sizing",
    ):
        YamlDocumentLoader().load(source)


def test_action_order_is_not_derived_from_numeric_ids():
    source = SHORT.replace(
        "    done:\n      rules: []",
        """    done:
      rules: []""",
    )
    plan = YamlDocumentLoader().load(source)
    actions = plan.steps["manage"].rules[1].actions
    assert [action.verb for action in actions] == ["CLOSE"]
    assert plan.steps["manage"].destination == "done"
    assert plan.steps["manage"].rules[0].id == 10
    assert plan.steps["manage"].rules[1].id == 20


def test_parser_rejects_invalid_expression_arity_and_deprecated_actions():
    malformed = SHORT.replace(
        "args: [{ref: xyz.ask}, 80]", "args: [{ref: xyz.ask}]"
    )
    with pytest.raises(TradePlanSemanticError, match="requires 2 operand"):
        YamlDocumentLoader().load(malformed)

    deprecated = SHORT.replace("action: SELL", "action: STOP")
    with pytest.raises(TradePlanSemanticError, match="unsupported action 'STOP'"):
        YamlDocumentLoader().load(deprecated)


def test_parser_rejects_missing_repeat_without_inference():
    source = SHORT.replace("sizing: 100, repeat: ONCE", "sizing: 100")
    with pytest.raises(TradePlanSemanticError, match="requires explicit repeat"):
        YamlDocumentLoader().load(source)


def test_parse_rejects_explicit_null_repeat_and_bad_order_enum():
    source = SHORT.replace("sizing: 100, repeat: ONCE", "sizing: 100, repeat: null")
    with pytest.raises(TradePlanSemanticError, match="repeat"):
        YamlDocumentLoader().load(source)

    source = SHORT.replace("type: MARKET, tif: DAY", "type: BANANA, tif: DAY")
    with pytest.raises(TradePlanSemanticError, match="unsupported value 'BANANA'"):
        YamlDocumentLoader().load(source)
