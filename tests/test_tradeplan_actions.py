"""Typed qkt-inspired action semantics, entirely offline."""
import unittest
from dataclasses import FrozenInstanceError
from datetime import datetime, timezone
from decimal import Decimal

from schwab_cli.tradeplans.contracts import (
    Action, ExerciseType, Literal, Operation, Option, OptionRight,
    Reference, SettlementType, Symbol,
)
from schwab_cli.tradeplans.loader import YamlDocumentLoader
from schwab_cli.tradeplans.semantics import (
    ActionCompiler, BracketSpec, Buy, Cancel, CancelAll, Close, CloseAll,
    ExpressionCompiler, Flatten, Latch, Log, OcoEntry, OpenOptions, OrderType,
    Resize, Sell, SizingSpec, Stop, Trade, TradePlanSemanticError,
)


class ConcreteActionTests(unittest.TestCase):
    def setUp(self):
        self.compiler = ActionCompiler()
        self.aliases = {"spy", "qqq"}

    def compile(self, **values):
        return self.compiler.compile(values, self.aliases)

    def test_base_action_and_trade_are_abstract(self):
        with self.assertRaises(TypeError):
            Action()
        with self.assertRaises(TypeError):
            Trade(target="spy")
        self.assertIsInstance(self.compile(action="BUY", target="spy", sizing=1), Action)

    def test_buy_sell_and_close_have_typed_parameters(self):
        buy = self.compile(action="buy", target="spy", sizing=2)
        sell = self.compile(action="sell", target="spy", sizing={"unit": "USD", "value": 1500})
        close = self.compile(action="close", target="spy")
        self.assertIsInstance(buy, Buy)
        self.assertIsInstance(sell, Sell)
        self.assertIs(type(buy).__bases__[0], Trade)
        self.assertIs(type(sell).__bases__[0], Trade)
        self.assertIsInstance(close, Close)
        self.assertEqual([buy.verb, sell.verb, close.verb], ["BUY", "SELL", "CLOSE"])
        self.assertEqual(buy.arguments, {"sizing": 2})
        self.assertEqual(sell.sizing, SizingSpec(Literal(1500), "USD"))
        with self.assertRaises(FrozenInstanceError):
            buy.target = "qqq"

    def test_qkt_order_variants_and_tif(self):
        cases = (
            ({"type": "MARKET"}, "MARKET"),
            ({"type": "LIMIT", "limit_price": {"ref": "spy.ask"}, "tif": "DAY"}, "LIMIT"),
            ({"type": "STOP", "stop_price": 612}, "STOP"),
            ({"type": "STOP_LIMIT", "stop_price": 612, "limit_price": 613}, "STOP_LIMIT"),
            ({"type": "TRAILING_BY", "trail": 4}, "TRAILING_BY"),
            ({"type": "TRAILING_PCT", "trail": 2}, "TRAILING_PCT"),
            ({"type": "LIMIT", "limit_price": 500, "tif": "GTD",
              "until": {"ref": "NOW.timestamp"}}, "LIMIT"),
        )
        for order_data, kind in cases:
            with self.subTest(order_data=order_data):
                trade = self.compile(action="BUY", target="spy", sizing=1,
                                     order=order_data)
                self.assertIsInstance(trade.order, OrderType)
                self.assertEqual(trade.order.type, kind)
                if kind == "LIMIT":
                    self.assertIsInstance(trade.order.limit_price, (Reference, Literal))

    def test_invalid_order_fields_fail_during_compilation(self):
        invalid = (
            {"type": "LIMIT"},
            {"type": "MARKET", "limit_price": 500},
            {"type": "STOP_LIMIT", "stop_price": 500},
            {"type": "STOP", "stop_price": -4},
            {"type": "LIMIT", "limit_price": 500, "tif": "GTD"},
            {"type": "LIMIT", "limit_price": 500, "tif": "DAY", "until": 123},
            {"type": "MAGIC"},
            {"type": "MARKET", "unknown": 1},
            {"type": "TRAILING_PCT", "trail": 0},
        )
        for order in invalid:
            with self.subTest(order=order), self.assertRaises(TradePlanSemanticError):
                self.compile(action="BUY", target="spy", sizing=1, order=order)

    def test_bracket_requires_both_exits(self):
        buy = self.compile(action="BUY", target="spy", sizing=1,
                           bracket={"stop_loss": {"ref": "spy.low"},
                                    "take_profit": {"ref": "spy.high"}})
        self.assertIsInstance(buy.bracket, BracketSpec)
        with self.assertRaises(TradePlanSemanticError):
            self.compile(action="BUY", target="spy", sizing=1,
                         bracket={"stop_loss": 500})

    def test_resize_cancel_all_flatten_and_log(self):
        instances = (
            ({"action": "RESIZE", "target": "spy", "sizing": 5,
              "min_step": 2}, Resize),
            ({"action": "CANCEL", "target": "spy"}, Cancel),
            ({"action": "CANCEL_ALL"}, CancelAll),
            ({"action": "CLOSE_ALL"}, CloseAll),
            ({"action": "FLATTEN"}, Flatten),
            ({"action": "LOG", "message": "hello", "level": "WARN"}, Log),
            ({"action": "STOP"}, Stop),
        )
        for source, expected in instances:
            with self.subTest(source=source):
                self.assertIsInstance(self.compile(**source), expected)

    def test_oco_entry_requires_exactly_two_entries(self):
        action = self.compile(action="OCO_ENTRY", entries=[
            {"action": "BUY", "target": "spy", "sizing": 2,
             "order": {"type": "STOP", "stop_price": 650}},
            {"action": "SELL", "target": "spy", "sizing": 2,
             "order": {"type": "STOP", "stop_price": 550}},
        ])
        self.assertIsInstance(action, OcoEntry)
        self.assertEqual(tuple(x.verb for x in action.entries), ("BUY", "SELL"))
        for entries in ([], [{"action": "BUY", "target": "spy", "sizing": 1}]):
            with self.assertRaises(TradePlanSemanticError):
                self.compile(action="OCO_ENTRY", entries=entries)

    def test_latch_entry_is_typed_and_unexecuted(self):
        action = self.compile(
            action="LATCH", target="spy", offset=0.5, arm="5m",
            entries=[
                {"type": "LIMIT", "direction": "RETRACE", "distance": 4,
                 "sizing": 1, "expire": "2h"},
                {"type": "MARKET", "target": "qqq", "sizing": 2},
            ],
        )
        self.assertIsInstance(action, Latch)
        self.assertEqual(action.entries[0].direction, "RETRACE")
        self.assertEqual(action.entries[1].target, "qqq")
        for bad in ({"offset": -1}, {"entries": []}, {"arm": ""}):
            kwargs = dict(action="LATCH", target="spy", offset=0.5, arm="5m",
                          entries=[{"type": "MARKET", "sizing": 1}])
            kwargs.update(bad)
            with self.assertRaises(TradePlanSemanticError):
                self.compile(**kwargs)

    def test_oco_market_entries_are_rejected(self):
        with self.assertRaisesRegex(TradePlanSemanticError, "pending"):
            self.compile(action="OCO_ENTRY", entries=[
                {"action": "BUY", "target": "spy", "sizing": 1},
                {"action": "SELL", "target": "spy", "sizing": 1},
            ])

    def test_options_structure_uses_explicit_option_symbols(self):
        action = self.compile(action="OPEN", target="ps",
                              sizing={"unit": "PCT_RISK", "value": 1},
                              legs=[
                                  {"side": "SELL", "symbol": "SPXW  261218P06000000", "underlying": "SPX", "expiration": "2026-12-18T21:00:00+00:00",
                                   "strike": 6000, "right": "PUT", "multiplier": 100,
                                   "settlement_type": "CASH", "exercise_type": "EUROPEAN"},
                                  {"side": "BUY", "symbol": "SPXW  261218P05950000", "underlying": "SPX", "expiration": "2026-12-18T21:00:00+00:00",
                                   "strike": 5950, "right": "PUT", "multiplier": 100,
                                   "settlement_type": "CASH", "exercise_type": "EUROPEAN"},
                              ])
        self.assertIsInstance(action, OpenOptions)
        self.assertIsInstance(action, Trade)
        self.assertIsInstance(action.legs[0], Sell)
        self.assertIsInstance(action.legs[1], Buy)
        self.assertEqual(action.legs[0].target.underlying, Symbol("SPX"))
        self.assertEqual(action.legs[0].target.strike, Decimal("6000"))
        self.assertEqual(action.legs[0].target.right, OptionRight.PUT)
        self.assertEqual(action.legs[0].target.settlement_type, SettlementType.CASH)
        self.assertEqual(action.legs[0].target.exercise_type, ExerciseType.EUROPEAN)
        self.assertEqual(action.legs[0].target.expiration, datetime(2026, 12, 18, 21, tzinfo=timezone.utc))
        self.assertEqual(action.legs[1].target.name, "SPXW  261218P05950000")
        self.assertEqual(action.legs[1].target.underlying, Symbol("SPX"))
        self.assertEqual(action.sizing.unit, "PCT_RISK")

    def test_one_leg_options_and_integer_ratios(self):
        action = self.compile(
            action="OPEN", target="call", sizing=2,
            legs=[{"side": "BUY", "symbol": "SPXW  261218C06100000", "underlying": "SPX", "expiration": "2026-12-18T21:00:00+00:00",
                                   "strike": 6100, "right": "CALL", "multiplier": 100,
                                   "settlement_type": "CASH", "exercise_type": "EUROPEAN", "ratio": 3}],
        )
        self.assertIsInstance(action, Trade)
        self.assertEqual(len(action.legs), 1)
        self.assertIsInstance(action.legs[0], Buy)
        self.assertEqual(action.legs[0].sizing.value, Literal(3))
        self.assertIsInstance(action.legs[0].target, Option)
        self.assertEqual(action.legs[0].target.underlying.name, "SPX")
        self.assertNotIsInstance(action.legs[0], Sell)
        self.assertNotIsInstance(self.compile(action="SELL", target="spy", sizing=1), Buy)

    def test_invalid_composite_shapes_fail_closed(self):
        spec = dict(action="OPEN", target="ps", sizing=1,
                    legs=[{"side": "SELL", "symbol": "SPXW  261218P06000000"}])
        for legs in ([],
                     [{"side": "SELL", "symbol": "SPXW  261218P06000000", "underlying": "SPX", "expiration": "2026-12-18T21:00:00+00:00",
                                   "strike": 6000, "right": "PUT", "multiplier": 100,
                                   "settlement_type": "CASH", "exercise_type": "EUROPEAN", "ratio": 1.5}],
                     [{"side": "BUY", "option_type": "PUT", "delta": .2}]):
            with self.subTest(legs=legs), self.assertRaises(TradePlanSemanticError):
                self.compile(**{**spec, "legs": legs})
        with self.assertRaises(TradePlanSemanticError):
            OpenOptions(target="ps", sizing=SizingSpec(Literal(1)),
                        legs=(self.compile(action="BUY", target="spy", sizing=1),))

    def test_option_contract_fields_are_required_at_compile_time(self):
        valid = dict(
            action="OPEN", target="single", sizing=1,
            legs=[{"side": "BUY", "symbol": "SPXW  261218P06000000",
                   "underlying": "SPX", "expiration": "2026-12-18T21:00:00+00:00",
                   "strike": 6000, "right": "PUT", "multiplier": 100,
                   "settlement_type": "CASH", "exercise_type": "EUROPEAN"}],
        )
        for field in ("underlying", "expiration", "strike", "right",
                      "multiplier", "settlement_type", "exercise_type"):
            leg = {k: v for k, v in valid["legs"][0].items() if k != field}
            with self.subTest(field=field), self.assertRaises((TradePlanSemanticError, ValueError, TypeError)):
                self.compile(**{**valid, "legs": [leg]})
        bad = {**valid["legs"][0], "expiration": "2026-12-18"}
        with self.assertRaises(ValueError):
            self.compile(**{**valid, "legs": [bad]})

    def test_invalid_actions_fail_closed(self):
        invalid = (
            {"action": "MAGIC"},
            {"action": "BUY", "target": "missing", "sizing": 1},
            {"action": "BUY", "target": "spy"},
            {"action": "BUY", "target": "spy", "sizing": -1},
            {"action": "BUY", "target": "spy", "sizing": "not-a-size"},
            {"action": "CLOSE", "target": "spy", "sizing": 1},
            {"action": "STOP", "message": "bad"},
            {"action": "LOG", "message": "ok", "level": "TRACE"},
        )
        for item in invalid:
            with self.subTest(item=item), self.assertRaises(TradePlanSemanticError):
                self.compile(**item)

    def test_full_plan_preserves_expression_typed_order(self):
        plan = YamlDocumentLoader().load("""
strategy:
  name: order_demo
  version: 1
  symbols:
    spy: {source: "BACKTEST:SPY", timeframe: "1h"}
plan:
  id: example
  entry: open
  blocks:
    open:
      when: {op: ">", args: [{ref: spy.close}, 600]}
      then:
        action: BUY
        target: spy
        sizing: {unit: USD, value: 1000}
        order:
          type: LIMIT
          limit_price: {ref: spy.close}
          tif: DAY
        next: done
    done:
      when: {op: "*"}
      then: {action: STOP}
""")
        trade = plan.steps[0].actions[0]
        self.assertIsInstance(trade, Buy)
        self.assertEqual(trade.order.limit_price, Reference("spy.close"))
        self.assertEqual(plan.strategy.rules[0].actions[0], trade)
        self.assertIsInstance(plan.strategy.rules[0].condition, Operation)


if __name__ == "__main__":
    unittest.main()
