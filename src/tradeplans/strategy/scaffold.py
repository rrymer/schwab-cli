"""Generate editable, credential-free strategy definitions."""
from pathlib import Path
import json

from .loader import YamlDocumentLoader


_TEMPLATE = """# TradePlans starter: illustrative equity workflow, NOT a trading recommendation.
# Edit symbol, size and all price levels before use.
# Preview only: initialization does not activate a journal instance or trade.
# Position references in the current live preview are ACCOUNT quantities,
# not strategy ownership. Automated execution is not enabled.
strategy:
  id: __ID__
  name: __ID__
  version: 1
  streams:
    market: {source: "SCHWAB:SPY", timeframe: quote}
  positions:
    shares: {type: EQUITY, symbol: SPY}
    # Alternative position declaration (requires a ContractResolver):
    # spread:
    #   type: OPTIONS
    #   legs:
    #     - {side: SELL, symbol: "SPXW  261218P06000000", ratio: 1}
    #     - {side: BUY, symbol: "SPXW  261218P05950000", ratio: 1}
  entry: enter
  steps:
    enter:
      destination: manage
      rules:
        - id: 10
          name: enter_below_threshold
          repeat: ONCE
          # AND/OR take two operands; NOT takes one.
          when:
            op: AND
            args:
              - {ref: positions.shares.is_flat}
              - {op: "<=", args: [{ref: market.ask}, 500]}
          actions:
            - {action: LOG, message: "Entry condition met"}
            - action: BUY
              target: shares
              sizing: 1
              on_failure: suspend
              order:
                type: LIMIT
                tif: GTC
                limit_price: {ref: market.ask}
            - {action: ADVANCE}
            # ADVANCE must be last and takes no other fields.
    manage:
      destination: done
      rules:
        # First eligible true rule wins; risk exit goes first.
        - id: 10
          name: stop_loss
          repeat: ONCE
          when:
            op: AND
            args:
              - {op: ">", args: [{ref: positions.shares.quantity}, 0]}
              - {op: "<=", args: [{ref: market.bid}, 490]}
          actions:
            - {action: LOG, message: "Stop condition met"}
            - {action: CLOSE, target: shares, on_failure: suspend,
               order: {type: MARKET, tif: DAY}}
            - {action: ADVANCE}
        - id: 20
          name: profit_target
          repeat: ONCE
          when:
            op: AND
            args:
              - {op: ">", args: [{ref: positions.shares.quantity}, 0]}
              - {op: ">=", args: [{ref: market.bid}, 520]}
          actions:
            - action: CLOSE
              target: shares
              on_failure: suspend
              # Omit quantity to close all reconciled strategy-owned units.
              order: {type: LIMIT, tif: GTC, limit_price: 520}
            - {action: ADVANCE}
        - id: 30
          name: flat
          repeat: ONCE
          when: {ref: positions.shares.is_flat}
          actions:
            - {action: LOG, message: "Position flat"}
            - {action: ADVANCE}
        - id: 40
          name: near_target
          # ON_FALSE rearms only after a later false observation.
          # ALWAYS repeats each eligible pass; ONCE runs only once.
          repeat: ON_FALSE
          when: {op: ">=", args: [{ref: market.close}, 515]}
          actions:
            - {action: LOG, message: "Approaching exit threshold"}
    done:
      rules: []
# Additional copy/paste patterns (not active):
# when: {op: "*"}  # unconditional
# when: {op: NOT, args: [{ref: positions.shares.is_flat}]}
# limit_price: {op: "-", args: [{ref: market.bid}, 0.05]}
# order: {type: STOP_LIMIT, tif: GTC, stop_price: 490, limit_price: 489}
# - {action: SELL, target: shares, sizing: 1, order: {type: MARKET, tif: DAY}}
# - {action: OPEN, target: spread, sizing: 1,
#    order: {type: LIMIT, tif: GTC, limit_price: 5, price_effect: CREDIT}}
# - {action: CANCEL, target: shares, scope: PLAN_POSITION, on_failure: accept}
# CANCEL continuation and durable repeat eligibility are not implemented yet.
# on_failure: accept never permits ignoring an uncertain broker outcome.
"""


def initialize_strategy(path: str | Path) -> Path:
    """Validate a starter definition and exclusively create its YAML file."""
    target = Path(path).expanduser()
    if target.suffix.lower() not in (".yaml", ".yml"):
        raise ValueError("Strategy path must end in .yaml or .yml")
    if not target.stem.strip():
        raise ValueError("Strategy name must not be empty")
    source = _TEMPLATE.replace("__ID__", json.dumps(target.stem, ensure_ascii=False))
    YamlDocumentLoader().load(source).validate_rules().raise_for_errors()
    with target.open("x", encoding="utf-8") as stream:
        stream.write(source)
    return target
