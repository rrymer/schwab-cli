# Loading a TradePlan from a notebook

The public entry point is `get_loader(path).load()`. It returns a validated
`TradePlan` object, **not** a YAML mapping, and it never submits orders.

```python
from pathlib import Path
from schwab_cli.tradeplans import get_loader, TradePlan

plan: TradePlan = get_loader("myplan.yaml").load()
# or
plan = get_loader(Path("myplan.yml")).load()

print(plan.identifier)
print(plan.strategy.name)
print([step.identifier for step in plan.steps])
```

`get_loader()` selects `YamlDocumentLoader` for `.yaml` and `.yml`
case-insensitively. Override automatic selection when the extension is unusual:

```python
from schwab_cli.tradeplans import YamlDocumentLoader, get_loader

plan = get_loader("myplan.plan", loader="yaml").load()
plan = get_loader("myplan.plan", loader=YamlDocumentLoader).load()
plan = get_loader(
    "myplan.plan",
    loader=YamlDocumentLoader(max_bytes=256_000),
).load()
```

A `DocumentLoader` subclass can also be supplied as an explicit override.
The factory binds a filesystem path to that loader without opening the file.
Calling `.load()` opens and reads the file as bounded UTF-8 text and delegates
to the supplied `DocumentLoader`.

For cases involving YAML **source text** already in memory, retain the
lower-level interface:

```python
plan = YamlDocumentLoader().load(yaml_text)
```

## Target architecture: loading and marshalling UML

The diagrams below are the **proposed TradePlan architecture**, not a description of the current implementation. The notebook examples and YAML schema later in this document continue to describe the code on `main` until the restructuring PR. In particular, the existing `PlanStep` and `Transition` types have **not** yet been migrated.

### Loading pipeline

A loader owns file parsing, semantic marshalling and structural validation. The output is a `Strategy` whose topology is already resolved. The loader performs no broker I/O, state polling or order execution.

```mermaid
classDiagram
    direction LR

    class DocumentLoader {
        <<abstract>>
        +load(source) Strategy
    }

    class YamlDocumentLoader {
        +load(source) Strategy
        -parse(source) Mapping
        -marshal(document) Strategy
        -validate(strategy) None
    }

    class Strategy {
        +str id
        +str name
        +Mapping parameters
        +Stream[] streams
        +StrategyStep[] steps
        +StrategyStep entry
    }

    DocumentLoader <|-- YamlDocumentLoader
    YamlDocumentLoader ..> Strategy : returns
```

`YamlDocumentLoader.load()` conceptually performs `parse → marshal → validate → return`. Validation is enabled by default: the entry must refer to a declared StrategyStep, all declared destination references must resolve, and the selected topology policy (initially acyclic) must be satisfied for the reachable graph. Unreachable steps are permitted intentionally and are not traversed as part of the active topology. The loader can implement these as methods; they do **not** need standalone service classes. An immutable strategy is returned only after successful validation.

### Marshalled strategy model

A strategy holds streams, a **non-ordered collection** of declared steps, and an explicit `entry: StrategyStep` pointing to the starting node. The declaration order has no execution meaning. Steps can be intentionally present in the document without belonging to the reachable execution topology. The YAML loader resolves an entry identifier into the actual `StrategyStep` object during marshalling. **Each step owns an ordered rule stack**, and each rule couples its Boolean condition with an ordered sequence of actions. Rules are evaluated top-to-bottom; the **first true rule wins**. A false rule does not cause an implicit else-branch or progression. A step has at most one active instance per strategy runner.

```mermaid
classDiagram
    direction TB

    class Strategy {
        +str id
        +Stream[] streams
        +StrategyStep[] steps
        +StrategyStep entry
    }

    class Stream {
        +str alias
        +str source
        +str timeframe
    }

    class StrategyStep {
        +str name
        +Rule[] rules
        +str destination
    }

    class Rule {
        +Expression condition
        +Action[] actions
    }

    class Expression {
        <<abstract>>
    }
    class Literal {
        +value
    }
    class Reference {
        +str name
    }
    class Operation {
        +str operator
        +Expression[] operands
    }

    class Action {
        <<abstract>>
    }
    class Trade {
        <<abstract>>
        +Symbol target
        +OrderType order
    }
    class Buy {
        +SizingSpec sizing
        +BracketSpec bracket
    }
    class Sell {
        +SizingSpec sizing
        +BracketSpec bracket
    }
    class Close
    class Cancel {
        +Symbol target
    }
    class BracketSpec {
        +Expression stop_loss
        +Expression take_profit
    }

    Strategy *-- "0..*" Stream
    Strategy *-- "1..*" StrategyStep
    Strategy --> "1" StrategyStep : entry
    StrategyStep *-- "1..*" Rule
    StrategyStep --> StrategyStep : destination reference
    Rule --> Expression : condition
    Rule *-- "1..*" Action : ordered actions

    Expression <|-- Literal
    Expression <|-- Reference
    Expression <|-- Operation
    Operation *-- "0..*" Expression : operands

    Action <|-- Trade
    Trade <|-- Buy
    Trade <|-- Sell
    Trade <|-- Close
    Action <|-- Cancel
    Buy --> BracketSpec
    Sell --> BracketSpec
```

The arrow labeled `destination reference` represents a **step identifier**, not a Python object pointer. In contrast, `Strategy.entry` holds an actual `StrategyStep` reference, resolved during marshalling. Graph traversal starts from `strategy.entry` and follows destinations, not declaration order. Unreachable steps can be retained in the strategy without automatically failing reachability checks. A terminal step has no destination. The graph is directed through those identifiers; the loader checks the references and walks the graph during validation. No `Transition` objects, predecessor lists, or NetworkX dependency are required.

A `BracketSpec` remains in the semantic model as optional broker-managed protection. It is **not** an order implementation: mapping a bracket into a Schwab OCO belongs to the future runner/execution module, outside loading and marshalling.

**Scope:** These diagrams specify only the loading and semantic model boundary. They intentionally omit `StrategyRunner`, broker adapters, order instructions, runtime state, and database persistence. They also do not define a reverse YAML serializer; *marshalling* here means translating parsed YAML into typed strategy objects.

### Worked target example: short-squeeze escalation and staged profit-taking

This **design example is not valid for the current parser or executable by the current monitor**. It illustrates the agreed target semantics: one active step, ordered **first-true-rule-wins** evaluation, an explicit `Strategy.entry` resolved to a `StrategyStep`, and a single destination on each step. Steps may appear in any declaration order. Prices and share quantities are illustrative, not trading recommendations.

We enter short 100 shares of XYZ at an assumed fill near $100. At each position size, a fast adverse move has the **highest priority**: cancel existing orders and buy to cover the remaining short at market. If the squeeze threshold is not breached, a favorable move buys back 25 shares and advances to the next management step. The remaining position is gradually reduced as the ask falls from $95 to $90 to $85, then fully closed at $80. The first true condition wins; there is no implicit `else`.

```mermaid
flowchart TD
    E["entry: short 100 XYZ"] --> S100["manage_100: short ~100"]
    S100 -->|"ask >= 112: emergency"| X["cancel & reconcile; CLOSE remainder MARKET"]
    S100 -->|"ask <= 95: cover 25"| S75["manage_75: short ~75"]
    S75 -->|"ask >= 110: emergency"| X
    S75 -->|"ask <= 90: cover 25"| S50["manage_50: short ~50"]
    S50 -->|"ask >= 108: emergency"| X
    S50 -->|"ask <= 85: cover 25"| S25["manage_25: short ~25"]
    S25 -->|"ask >= 106: emergency"| X
    S25 -->|"ask <= 80: cover remainder"| D["done"]
    X --> D
```

The diagram shows **logical outcomes**. Because the proposed `StrategyStep` has only one `destination`, an emergency rule must **terminate after confirmed flattening** instead of falling through to the step's normal profit-stage destination. Here that termination is explicitly spelled out with `STOP` as an action-sequence control, whose detailed runtime semantics still need to be designed.

```yaml
# TARGET SYNTAX ONLY: not accepted by the current parser.
strategy:
  id: 90c0b766-3b58-4f84-aa19-0860fc2dfebc
  name: xyz_short_squeeze_with_scale_out
  parameters:
    initial_shares: 100
  streams:
    xyz: {source: "SCHWAB:XYZ", timeframe: quote}

  # Resolved by the loader into a StrategyStep instance, not kept as a str.
  entry: short_entry

  # Deliberately not in execution order: topology, not list position, governs.
  steps:
    manage_50:
      destination: manage_25
      rules:
        - when: {op: ">=", args: [{ref: xyz.ask}, 108]}
          actions:
            - {action: CANCEL, target: xyz, scope: PLAN_SYMBOL}
            - {action: CLOSE, target: xyz, order: {type: MARKET, tif: DAY}}
            - {action: STOP}
        - when: {op: "<=", args: [{ref: xyz.ask}, 85]}
          actions:
            - {action: CLOSE, target: xyz, quantity: 25,
               order: {type: MARKET, tif: DAY}}

    manage_25:
      destination: done
      rules:
        - when: {op: ">=", args: [{ref: xyz.ask}, 106]}
          actions:
            - {action: CANCEL, target: xyz, scope: PLAN_SYMBOL}
            - {action: CLOSE, target: xyz, order: {type: MARKET, tif: DAY}}
            - {action: STOP}
        - when: {op: "<=", args: [{ref: xyz.ask}, 80]}
          actions:
            - {action: CLOSE, target: xyz, order: {type: MARKET, tif: DAY}}

    short_entry:
      destination: manage_100
      rules:
        - when: {op: "<=", args: [{ref: xyz.bid}, 100]}
          actions:
            - {action: SELL, target: xyz, sizing: 100,
               order: {type: MARKET, tif: DAY}}

    done:
      rules: []  # Terminal step; no destination

    manage_100:
      destination: manage_75
      rules:
        - when: {op: ">=", args: [{ref: xyz.ask}, 112]}
          actions:
            - {action: CANCEL, target: xyz, scope: PLAN_SYMBOL}
            - {action: CLOSE, target: xyz, order: {type: MARKET, tif: DAY}}
            - {action: STOP}
        - when: {op: "<=", args: [{ref: xyz.ask}, 95]}
          actions:
            - {action: CLOSE, target: xyz, quantity: 25,
               order: {type: MARKET, tif: DAY}}

    manage_75:
      destination: manage_50
      rules:
        - when: {op: ">=", args: [{ref: xyz.ask}, 110]}
          actions:
            - {action: CANCEL, target: xyz, scope: PLAN_SYMBOL}
            - {action: CLOSE, target: xyz, order: {type: MARKET, tif: DAY}}
            - {action: STOP}
        - when: {op: "<=", args: [{ref: xyz.ask}, 90]}
          actions:
            - {action: CLOSE, target: xyz, quantity: 25,
               order: {type: MARKET, tif: DAY}}
```

**Execution semantics still to settle before implementing this syntax:** `CLOSE.quantity` means buying back *up to* the requested quantity of an existing short, not opening a new long. A bare `CLOSE` means flatten the **reconciled remaining** short quantity, never the original 100 shares. This example proposes `CANCEL.scope: PLAN_SYMBOL` (cancel only orders owned by this plan for XYZ), rather than indiscriminately canceling unrelated account orders.

The action list is ordered, **not** a burst of independent API requests. `CANCEL` must wait for confirmed cancellation or other terminal outcomes, then re-read broker orders and positions before `CLOSE`. If the cancel outcome is uncertain, or fills are partial or inconsistent, execution suspends **without** issuing a duplicate cover. The `STOP` after an emergency close is reached only if flattening is confirmed; it suppresses the usual step destination. The normal profit-scale action advances to its destination only after its requested reduction is reconciled. A limit-order replacement escalation would require additional state/outcome handling and is deliberately *not* implied here.

A working runner also needs a durable one-shot reservation for each selected action and exactly one active step per strategy instance. These requirements cannot be inferred from YAML syntax alone. This example is intended to expose those implementation decisions before live order entry.

---

## Example `myplan.yaml`

This is the **currently implemented qkt-inspired YAML subset**, not literal
qkt `.qkt` syntax and not a complete qkt implementation.

```yaml
strategy:
  name: example_workflow
  version: 1
  symbols:
    spy:
      source: BACKTEST:SPY
      timeframe: 1h

plan:
  id: example
  entry: open
  blocks:
    open:
      when:
        op: "="
        args:
          - ref: POSITION.spy
          - 0
      then:
        action: BUY
        target: spy
        sizing: 1
        next: close

    close:
      when:
        op: ">"
        args:
          - ref: POSITION.spy
          - 0
      then:
        action: CLOSE
        target: spy
        next: END

    END:
      when:
        op: "*"
      then:
        action: STOP
```

This can be parsed and validated, but **not executed**. The interpreter
currently supports a restricted action and expression vocabulary, explicit
named successors, and terminal `STOP` actions. Every block requires `when`; use `when: {op: "*"}` for unconditional execution. In a `when` clause, zero-argument `*` is the unconditional condition, whereas `*` with two arguments remains multiplication. A `STOP` block must use the unconditional condition and cannot specify `next`, a target, sizing, or a message. It does not yet implement qkt option
structures, qkt callbacks, full condition semantics, broker execution, or
runtime safeguards.

Invalid YAML raises `DocumentLoadError`; unsupported semantic forms or
invalid DAG structure raise `TradePlanSemanticError`; unreadable or missing
files raise normal filesystem exceptions. File contents are never interpreted
as Python code.


## Read-only WHEN monitoring

```bash
schwab monitor plan --plan ./myplan.yaml --once
schwab monitor plan --plan ./myplan.yaml --interval 5
schwab monitor plan --plan ./myplan.yaml --step close --once
```

The command polls the current **named** step (entry by default). It prints an
observation (`triggered`, `action`, and `next_step`) but **never executes,
advances, or persists** the workflow. Conditions must evaluate to a boolean;
missing/stale-unavailable inputs are errors, not false confirmations.

Live data references in this initial adapter are deliberately limited:
`strategy.symbols.<alias>.source: SCHWAB:<ticker>` exposes
`<alias>.close` (from Schwab's current quote `lastPrice`/mark) and
`POSITION.<alias>` (net quantity from the single account snapshot).
`BACKTEST:` streams do **not** silently become live feeds.
This early version does not verify exchange timestamps or quote freshness,
and is **not suitable as a live execution trigger** without additional safeguards.
The evaluation engine also accepts explicitly supplied immutable context
mappings for isolated tests, simulation and future data adapters.

Live quote streams must specify `timeframe: quote`. Candle timeframes such
as `1h` are not implemented in this adapter and are rejected rather
than silently mapped to spot prices.


## Typed qkt-inspired action semantics

`Action` remains an abstract interface in `contracts.py`; concrete semantic
implementations and the YAML compilers are in `semantics.py`. `Trade(Action)`
is itself abstract and is the common superclass for instrument-targeted
`Buy`, `Sell`, `Close` and `Resize`. Non-trade actions include
`Cancel`, `CancelAll`, `CloseAll`, `Flatten`, `Log`,
`OcoEntry`, and the TradePlan-only terminal `Stop`. More complex qkt
intent is represented by `OpenOptions` and `Latch`, but neither implies
implemented multi-leg or conditional execution at Schwab.

`ExpressionCompiler` builds `Literal`/`Reference`/`Operation` objects,
`ActionCompiler` builds concrete typed actions, and
`QktYamlPlanCompiler` combines actions and conditions into the finite
TradePlan graph. They perform no network I/O or order submission.

A BUY entry may specify typed qkt order and sizing clauses:

```yaml
then:
  action: BUY
  target: spy
  sizing: {unit: USD, value: 1000}
  order:
    type: LIMIT
    limit_price: {ref: spy.close}
    tif: DAY
  bracket:
    stop_loss: 590
    take_profit: 630
  next: END
```

Currently accepted `order.type` values: `MARKET`, `LIMIT`, `STOP`,
`STOP_LIMIT`, `TRAILING_BY`, `TRAILING_PCT`. Their price fields are
`limit_price`, `stop_price`, and `trail`, each parsed as an
`Expression`; `tif` supports `DAY`, `GTC`, `IOC`, `FOK`, or
`GTD` with a mandatory `until` expression. The YAML names are our
Python adapter design, **not** an upstream qkt AST serialization format.

`SELL` has upstream qkt short-exposure semantics, **not** the existing
Schwab CLI `SELL` meaning of selling long holdings. Any later broker adapter
must resolve position effect explicitly. `CLOSE` is a market flatten in qkt,
so this compiler does not accept an entry order clause on `CLOSE`.

Instrument identity is modeled explicitly: `Symbol(Reference)` has `Equity`
and `Option` subclasses. `Option` retains required immutable contract terms:
underlying symbol, timezone-aware expiration, decimal strike and multiplier,
put/call right, settlement and exercise conventions. `dte(as_of)` computes
fractional calendar days without accessing a clock or market feed.

**Option legs in YAML now specify only an option symbol and direction, plus an
optional positive integer ratio.** Contract fields are supplied by an injected
`ContractResolver`, which parses the OCC-style symbol and checks the
metadata-provided expiration date, strike and right against the encoded values.
The metadata lookup also supplies the underlying, expiration timestamp,
multiplier, settlement and exercise type. Unknown symbols, mismatches, and
missing resolver configuration fail closed. Symbol parsing alone does not
establish authoritative contract metadata, and no Schwab metadata adapter
is connected yet.

`OPEN OPTIONS` is a composite transaction, never independently submitted legs:

```yaml
then:
  action: OPEN
  target: credit_spread
  sizing: 1
  legs:
    - {side: SELL, symbol: "SPXW  261218P06000000"}
    - {side: BUY, symbol: "SPXW  261218P05950000"}
  next: END
```

For an offline test or injected loader, a lookup returns validated `Option`
objects keyed by the full broker symbol:

```python
from schwab_cli.tradeplans.resolver import ContractResolver
from schwab_cli.tradeplans.semantics import ActionCompiler, QktYamlPlanCompiler
from schwab_cli.tradeplans.loader import YamlDocumentLoader

# contracts: dict[str, Option], populated from trusted fixture metadata
resolver = ContractResolver(contracts.get)
compiler = QktYamlPlanCompiler(actions=ActionCompiler(resolver=resolver))
plan = YamlDocumentLoader(compiler=compiler).load(yaml_text)
```

This deliberately does **not** infer SPX contract conventions from the root,
use market quotes, or contact Schwab. Dynamic contract lookup will be
implemented through a provider adapter separately. For now, the default
loader rejects `OPEN OPTIONS` if no resolver is injected.

The monitor merged in #50 remains read-only. This PR **does not enable
`positions add --plan --submit`**; PR #51 is superseded. Runtime capabilities,
fill progression and order risk checks require
separate implementation.
