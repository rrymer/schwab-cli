"""Offline contract resolution and inconsistency tests."""
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal

from schwab_cli.tradeplans.contracts import (
    ExerciseType, Option, OptionRight, SettlementType, Symbol,
)
from schwab_cli.tradeplans.resolver import ContractResolutionError, ContractResolver
from schwab_cli.tradeplans.loader import YamlDocumentLoader
from schwab_cli.tradeplans.semantics import ActionCompiler, QktYamlPlanCompiler, OpenOptions, TradePlanSemanticError


NAME = "SPXW  261218P06000000"


def contract(**overrides):
    values = dict(
        name=NAME, underlying=Symbol("SPX"),
        expiration=datetime(2026, 12, 18, 21, tzinfo=timezone.utc),
        strike=Decimal("6000"), right=OptionRight.PUT,
        multiplier=Decimal("100"), settlement_type=SettlementType.CASH,
        exercise_type=ExerciseType.EUROPEAN,
    )
    values.update(overrides)
    return Option(**values)


class ContractResolverTests(unittest.TestCase):
    def test_metadata_supplies_contract_terms(self):
        resolver = ContractResolver({NAME: contract()}.get)
        result = resolver.resolve(NAME)
        self.assertEqual(result.underlying, Symbol("SPX"))
        self.assertEqual(result.multiplier, Decimal("100"))
        self.assertEqual(result.settlement_type, SettlementType.CASH)

    def test_unresolved_and_malformed_fail_closed(self):
        resolver = ContractResolver({}.get)
        for name in (NAME, "SPXW  261218P06000001", "garbage",
                     "SPXW  261332P06000000", "SPXW  261218P00000000", ""):
            with self.subTest(name=name), self.assertRaises(ContractResolutionError):
                resolver.resolve(name)

    def test_encoded_fields_must_match_provider(self):
        mismatches = (
            {"name": "SPXW  261218P05950000"},
            {"expiration": datetime(2026, 12, 19, 21, tzinfo=timezone.utc)},
            {"strike": Decimal("5950")},
            {"right": OptionRight.CALL},
        )
        for fields in mismatches:
            with self.subTest(fields=fields):
                resolver = ContractResolver(lambda _name: contract(**fields))
                with self.assertRaises(ContractResolutionError):
                    resolver.resolve(NAME)

    def test_bad_metadata_and_provider_errors(self):
        with self.assertRaises(ContractResolutionError):
            ContractResolver(lambda name: "not a contract").resolve(NAME)

        def broken(_name):
            raise RuntimeError("provider unavailable")

        with self.assertRaisesRegex(ContractResolutionError, "lookup failed"):
            ContractResolver(broken).resolve(NAME)

    def test_full_yaml_plan_resolves_options_from_symbols(self):
        metadata = {NAME: contract()}
        other_name = "SPXW  261218P05950000"
        metadata[other_name] = contract(name=other_name, strike=Decimal("5950"))
        source = """
strategy:
  name: uat_spx_spread
  version: 1
  symbols:
    spx: {source: "SCHWAB:SPX", timeframe: quote}
plan:
  id: hold_to_expiry
  entry: open
  blocks:
    open:
      when: {op: "*"}
      then:
        action: OPEN
        target: put_spread
        sizing: 1
        legs:
          - {side: SELL, symbol: "SPXW  261218P06000000"}
          - {side: BUY, symbol: "SPXW  261218P05950000"}
        next: END
    END:
      when: {op: "*"}
      then: {action: STOP}
"""
        compiler = QktYamlPlanCompiler(
            actions=ActionCompiler(resolver=ContractResolver(metadata.get))
        )
        plan = YamlDocumentLoader(compiler=compiler).load(source)
        trade = plan.steps[0].actions[0]
        self.assertIsInstance(trade, OpenOptions)
        self.assertEqual(tuple(leg.target.strike for leg in trade.legs),
                         (Decimal("6000"), Decimal("5950")))
        with self.assertRaisesRegex(TradePlanSemanticError, "requires an injected"):
            YamlDocumentLoader().load(source)

    def test_contract_is_immutable(self):
        original = contract()
        changed = replace(original, strike=Decimal("5950"))
        self.assertEqual(original.strike, Decimal("6000"))
        with self.assertRaises(ContractResolutionError):
            ContractResolver(lambda _: changed).resolve(NAME)


if __name__ == "__main__":
    unittest.main()
