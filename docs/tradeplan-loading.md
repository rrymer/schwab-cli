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

A loader owns file parsing, semantic marshalling and structural validation. The output is a `Strategy` whose topology is already resolved, with a required, nonempty set of named position definitions for trading strategies. The loader performs no broker I/O, state polling or order execution.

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
        +PositionDefinition[] positions
        +StrategyStep[] steps
        +StrategyStep entry
    }

    DocumentLoader <|-- YamlDocumentLoader
    YamlDocumentLoader ..> Strategy : returns
```

`YamlDocumentLoader.load()` conceptually performs `parse → marshal → validate → return`. Validation is enabled by default: all position references must resolve to declared positions and supported attributes, the entry must refer to a declared StrategyStep, all declared destination references must resolve, and the selected topology policy (initially acyclic) must be satisfied for the reachable graph. Unreachable steps are permitted intentionally and are not traversed as part of the active topology. The loader can implement these as methods; they do **not** need standalone service classes. An immutable strategy is returned only after successful validation.

### Marshalled strategy model

A strategy holds streams, a **non-ordered collection** of declared steps, and an explicit `entry: StrategyStep` pointing to the starting node. The declaration order has no execution meaning. Steps can be intentionally present in the document without belonging to the reachable execution topology. The YAML loader resolves an entry identifier into the actual `StrategyStep` object during marshalling. **Each step owns an ordered rule stack**, and each rule couples its Boolean condition with an ordered sequence of actions. Rules are evaluated top-to-bottom; the **first true rule wins**. A false rule does not cause an implicit else-branch or progression. A step has at most one active instance per strategy runner.

```mermaid
classDiagram
    direction TB

    class Strategy {
        +str id
        +Stream[] streams
        +PositionDefinition[] positions
        +StrategyStep[] steps
        +StrategyStep entry
        +validate_rules() None
    }

    class Stream {
        +str alias
        +str source
        +str timeframe
    }

    class PositionDefinition {
        <<abstract>>
        +str name
    }
    class EquityPosition {
        +Equity symbol
    }
    class OptionsPosition {
        +OptionLeg[] legs
    }
    class OptionLeg {
        +Option contract
        +str side
        +int ratio
    }

    class StrategyStep {
        +int id (optional)
        +str name
        +Rule[] rules
        +str destination
    }

    class Rule {
        +int id (optional)
        +str name (optional)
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
        +int id (optional)
        +str name (optional)
        +Repeat repeat
    }
    class Advance {
        <<control action>>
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
    Strategy *-- "1..*" PositionDefinition
    PositionDefinition <|-- EquityPosition
    PositionDefinition <|-- OptionsPosition
    OptionsPosition *-- "1..*" OptionLeg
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

    Action <|-- Advance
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

### Rule identifiers, optional names, and explicit validation (target design)

A `Rule` may specify an **optional integer `id`** and an **optional string `name`**. Rules execute in **their YAML list order**, not numeric-ID order. `name` is a human-readable label; its uniqueness is scoped to a single `StrategyStep`, not the whole strategy. `id` is for documentation and diagnostics, and does not alter priority.

```yaml
manage:
  destination: done
  rules:
    - id: 10
      name: position_flat
      when: {op: "=", args: [{ref: positions.short_xyz.quantity}, 0]}
      actions: [{action: ADVANCE}]
    - id: 20
      name: squeeze_market
      when: {op: ">=", args: [{ref: xyz.ask}, 112]}
      actions:
        - {id: 10, name: market_cover, action: CLOSE, target: xyz,
           order: {type: MARKET, tif: DAY}, repeat: ONCE}
    - name: optional_unumbered_rule
      when: {op: "<=", args: [{ref: xyz.ask}, 85]}
      actions:
        - {id: 10, name: cover_85, action: BUY, target: xyz, sizing: 25,
           order: {type: MARKET, tif: DAY}, repeat: ONCE}
```

The marshaller checks that `id`, if supplied, is a genuine integer (not a Boolean or numeric string) and that `name`, if supplied, is a nonempty string. **Rule IDs do not have to exist or be contiguous.** A separate, explicitly callable `strategy.validate_rules()` method performs additional author-facing checks: supplied IDs within a step must be **strictly increasing in declared list order** (ignoring unnumbered rules), and supplied names must be **unique within the step**. Validation reports the step and offending rule. Unlike mandatory semantic/type validation, these ordering and naming conventions can be checked later without affecting evaluation behavior.

For example, IDs `10, 20, 30` pass, while `20, 10` fail the optional ordering check. An unnumbered rule remains valid and retains its position in the stack; its displayed ID defaults to its **zero-based rule-list index**. Repeated rule names within one step fail the optional uniqueness check, but the same rule name in different steps is allowed.

**Runtime identity is separate:** optional numeric IDs and human-readable names help locate a rule or action in a plan, but do not independently guarantee stable execution identity across edited versions. For safe migrations, the runner must retain unambiguous identity for executed actions; missing or renumbered IDs require explicit migration handling rather than silently inheriting the wrong state.

### Action identifiers and event provenance (target design)

Trading, cancellation, and logging actions may each specify an **optional integer `id`** and an **optional string `name`**, just like rules. The actual action type remains the mandatory `action` key. For example, `name: cover_85` labels the `action: BUY`; it does not change its trading semantics. Numeric IDs are for visually checking the **order of actions within a rule**, while names are intended for readable tracing and need not sort lexically.

```yaml
- id: 20
  name: squeeze_market
  when: {op: ">=", args: [{ref: xyz.ask}, 112]}
  actions:
    - {id: 10, name: cancel_emergency, action: CANCEL, target: xyz,
       scope: PLAN_SYMBOL, repeat: ONCE}
    - {id: 20, name: market_cover, action: CLOSE, target: xyz,
       order: {type: MARKET, tif: DAY}, repeat: ONCE}
```

Marshalling rejects action IDs that are not integers (including Boolean values) and invalid supplied names. An explicitly callable `strategy.validate_rules()` also verifies that **supplied action IDs increase strictly in their declared order** and that **supplied action names are unique within their containing rule**. Missing IDs or names are permitted. The same action name in a different rule is allowed. As with rules, the list order defines actual execution order, never the number. For display, an omitted ID resolves to the item's **zero-based list position**; omitted names produce no suffix.

`StrategyStep` names are already given by YAML step mapping keys (for example, `manage`); a step may also declare an optional integer `id` as human-facing metadata. If absent, its display ID is the **zero-based declaration position** in the `steps` mapping, not an execution sequence. Step ID ordering is **not** checked because steps are a graph, not an ordered execution list. Step names remain unique mapping keys.

**Exception:** `ADVANCE` remains strictly `{action: ADVANCE}`. It has **no** `id`, `name`, `repeat`, or other modifier keys, despite appearing in the same `actions` sequence. The abstract `Action` diagram shows optional metadata for ordinary executable actions; `Advance` deliberately rejects it.

The event journal should emit a human-readable **provenance path** in each event header. Each segment is `id` or `id:name`: **omit absent names entirely**, and derive missing IDs from zero-based declaration/list indices, even for argument-free control actions:

```text
<strategy id:name>.<strategy step id:name>.<rule id:name>.<action id:name>
90c0b766-3b58-4f84-aa19-0860fc2dfebc:xyz_short_squeeze_with_scale_out.20:manage.20:squeeze_market.10:cancel_emergency
90c0b766-3b58-4f84-aa19-0860fc2dfebc:xyz_short_squeeze_with_scale_out.20:manage.20:squeeze_market.20:market_cover
90c0b766-3b58-4f84-aa19-0860fc2dfebc:xyz_short_squeeze_with_scale_out.0.0.0
```

This is a readable **locator**, not the sole event identity: the journal separately records strategy version/hash, runner instance, event sequence and action invocation/reservation identifier for idempotency and replay. No placeholder such as `-:unnamed`, `10:-`, or `-:ADVANCE` appears: an unnamed `ADVANCE` at action index zero is simply `.0`, just like any unnamed action. The final example above shows a minimal strategy whose step, rule, and action IDs all default to index zero. The event payload still states the action type (`ADVANCE`, `BUY`, and so on). Indices are **locators for the exact plan version**, not guaranteed stable across edits: if items are inserted, reordered, or renamed, the saved definition hash identifies the original source document and version migration must reconcile any changed identities explicitly.

### Declared positions and position references (target design)

A trading strategy must declare a nonempty `positions` mapping under `strategy`. This declares **what the strategy manages**, not what the broker currently holds. The runner determines actual signed quantities, P&L, and flat status from reconciled broker holdings and the strategy's execution history. Streams provide prices; positions provide named exposure, including composite instruments.

An equity example:

```yaml
strategy:
  name: xyz_short
  streams:
    xyz: {source: "SCHWAB:XYZ", timeframe: quote}
  positions:
    short_xyz:
      type: EQUITY
      symbol: XYZ
```

An options spread example (contract metadata must be validated by the option resolver):

```yaml
strategy:
  name: spx_put_spread
  streams:
    spx: {source: "SCHWAB:$SPX", timeframe: quote}
  positions:
    put_spread:
      type: OPTIONS
      legs:
        - {side: SELL, symbol: "SPXW  261218P06000000", ratio: 1}
        - {side: BUY, symbol: "SPXW  261218P05950000", ratio: 1}
```

Use the **preferred, readable** `positions.<name>.<attribute>` reference path:

```yaml
- when: {op: "=", args: [{ref: positions.short_xyz.quantity}, -100]}
  actions: [{action: ADVANCE}]

- when: {ref: positions.put_spread.is_flat}
  actions: [{action: ADVANCE}]
```

Backwards compatibility is preserved by normalizing the legacy uppercase `POSITION` namespace to the same canonical reference:

| Preferred | Legacy alias | Meaning |
| --- | --- | --- |
| `positions.short_xyz.quantity` | `POSITION.short_xyz.quantity` | Signed shares: negative means short |
| `positions.put_spread.is_flat` | `POSITION.put_spread.is_flat` | No managed legs remain open |
| `positions.put_spread.quantity` | `POSITION.put_spread.quantity` | Number of complete spread units |
| `positions.short_xyz.quantity` | `POSITION.short_xyz` | Legacy equity shorthand, resolved to quantity |

The legacy shorthand `POSITION.<name>` is accepted only for a declared **equity** position and resolves to `positions.<name>.quantity`. It is **not** inferred for spreads. Unknown names, unsupported attributes, or ambiguous shorthand fail semantic validation. Normalization happens once during marshalling; there are not two separate runtime evaluation engines.

For a spread, `quantity` counts **complete spread units**, and can be zero even if one unmatched option leg remains. Prefer `positions.put_spread.is_flat` for completion; it requires **every owned leg** to be flat. Even `is_flat: true` cannot permit `ADVANCE` while plan-owned live orders or ambiguous submissions could recreate exposure. Neither `positions` nor its runtime attributes are an alternative broker position ledger.

These declarations and expression paths are **proposed syntax**; existing `POSITION.xyz` behavior on `main` remains unchanged until the implementation PR.

### Worked target example: managing a short with a priority rule stack

This is **target-design YAML**, not syntax the current parser or monitor can execute. It follows the attached `testplan.yaml` example: **one `manage` step** governs the entire short position, with priority-ordered squeeze exits and incremental profit-taking. Step declarations need not be in execution order.

The example shorts 100 XYZ shares near $100. A squeeze first attempts progressively more aggressive cover orders as the ask rises: a buy-to-cover limit at $102 when ask reaches $106, a limit at $108 when ask reaches $108, and finally a market close if ask reaches $112. If instead the stock declines, it covers 25 shares at $85, another 25 at $80, and closes whatever remains at $75. All quantities and thresholds are illustrative.

```mermaid
flowchart TD
    E["short_entry: SELL 100 XYZ"] -->|"confirmed short = -100; ADVANCE"| M["manage: evaluate priority rules each tick"]
    M -->|"ask >= 112"| X["Cancel / reconcile, then MARKET close"]
    M -->|"ask >= 108"| L108["Cancel / reconcile, then LIMIT cover 108"]
    M -->|"ask >= 106"| L102["Cancel / reconcile, then LIMIT cover 102"]
    M -->|"ask <= 75"| P75["Close remaining short"]
    M -->|"ask <= 80"| P80["Cover 25 once"]
    M -->|"ask <= 85"| P85["Cover 25 once"]
    L102 -->|"order remains working"| M
    L108 -->|"order remains working"| M
    P85 -->|"reconciled partial cover"| M
    P80 -->|"reconciled partial cover"| M
    X -->|"reconcile"| M
    P75 -->|"reconcile"| M
    M -->|"positions.short_xyz.quantity = 0; ADVANCE"| D["done"]
```

Rules are evaluated **top to bottom**. The first true rule with eligible actions wins. Disarmed `ONCE` actions do not keep their rule eligible or shadow the lower-priority thresholds. The `manage` step **does not advance simply because a rule fires**. Its highest-priority rule explicitly checks `positions.short_xyz.quantity = 0` and performs `ADVANCE` to `done`. Otherwise the runner stays in `manage`, including when no rules match. Similarly, `short_entry` advances only when the broker-confirmed plan-owned short reaches the entry quantity. `ADVANCE` is the **only** way to leave a step; `destination` identifies where it goes, not when.

```yaml
# PROPOSED TRADEPLAN SYNTAX: not accepted by the current parser.
strategy:
  id: 90c0b766-3b58-4f84-aa19-0860fc2dfebc
  name: xyz_short_squeeze_with_scale_out
  version: 1
  parameters:
    initial_shares: 100
  streams:
    xyz: {source: "SCHWAB:XYZ", timeframe: quote}
  positions:
    short_xyz:
      type: EQUITY
      symbol: XYZ

  # Resolved during marshalling into a StrategyStep reference.
  entry: short_entry

  steps:
    manage:
      id: 20
      destination: done
      # First eligible true rule wins. Completion precedes exit orders.
      rules:
        - id: 10
          name: position_flat
          when: {op: "=", args: [{ref: positions.short_xyz.quantity}, 0]}
          actions:
            - {action: ADVANCE}

        - id: 20
          name: squeeze_market
          when: {op: ">=", args: [{ref: xyz.ask}, 112]}
          actions:
            - {id: 10, name: cancel_emergency, action: CANCEL, target: xyz,
               scope: PLAN_SYMBOL, repeat: ONCE}
            - {id: 20, name: market_cover, action: CLOSE, target: xyz,
               order: {type: MARKET, tif: DAY}, repeat: ONCE}

        - id: 30
          name: squeeze_limit_108
          when: {op: ">=", args: [{ref: xyz.ask}, 108]}
          actions:
            - {id: 10, name: cancel_108, action: CANCEL, target: xyz,
               scope: PLAN_SYMBOL, repeat: ONCE}
            - {id: 20, name: limit_cover_108, action: CLOSE, target: xyz,
               order: {type: LIMIT, tif: DAY, limit_price: 108}, repeat: ONCE}

        - id: 40
          name: squeeze_limit_102
          when: {op: ">=", args: [{ref: xyz.ask}, 106]}
          actions:
            - {id: 10, name: cancel_102, action: CANCEL, target: xyz,
               scope: PLAN_SYMBOL, repeat: ONCE}
            - {id: 20, name: limit_cover_102, action: CLOSE, target: xyz,
               order: {type: LIMIT, tif: DAY, limit_price: 102}, repeat: ONCE}

        # Most favorable price first: <=75 also satisfies <=80 and <=85.
        - id: 50
          name: take_profit_75
          when: {op: "<=", args: [{ref: xyz.ask}, 75]}
          actions:
            - {id: 10, name: final_cover, action: CLOSE, target: xyz,
               order: {type: MARKET, tif: DAY}, repeat: ONCE}

        - id: 60
          name: take_profit_80
          when: {op: "<=", args: [{ref: xyz.ask}, 80]}
          actions:
            - {id: 10, name: cover_80, action: BUY, target: xyz, sizing: 25,
               order: {type: MARKET, tif: DAY}, repeat: ONCE}

        - id: 70
          name: take_profit_85
          when: {op: "<=", args: [{ref: xyz.ask}, 85]}
          actions:
            - {id: 10, name: cover_85, action: BUY, target: xyz, sizing: 25,
               order: {type: MARKET, tif: DAY}, repeat: ONCE}

    # The declaration order is irrelevant to topology.
    done:
      id: 30
      rules: []   # Terminal when the short is fully closed.

    short_entry:
      id: 10
      destination: manage
      rules:
        - id: 10
          name: entry_confirmed
          when: {op: "=", args: [{ref: positions.short_xyz.quantity}, -100]}
          actions:
            - {action: ADVANCE}

        - id: 20
          name: short_at_100
          when: {op: "<=", args: [{ref: xyz.bid}, 100]}
          actions:
            - {id: 10, name: initial_short, action: SELL, target: xyz, sizing: 100,
               order: {type: MARKET, tif: DAY}, repeat: ONCE}
```

#### How gradual profit-taking survives repeated evaluations

The `repeat` attribute belongs to **each action**. `ONCE` means that a durable reservation disarms the action for this plan instance, even if its Boolean condition stays true. The runner must persist the disarming and reservation events **before** submitting any broker order and must reconcile each order before allowing the next decision. Neither an order acknowledgement nor a rejected remainder establishes how many shares filled.

| Observation | Selected eligible profit action | Expected short after confirmed fills |
| --- | --- | --- |
| Ask $100 | None | 100 |
| Ask $84 | `cover_85`, buy 25 | 75 |
| Ask $83 (next poll) | None; `cover_85` is disarmed | 75 |
| Ask $79 | `cover_80`, buy 25 | 50 |
| Ask $78 (next poll) | None; both reductions are disarmed | 50 |
| Ask $74 | `final_cover`, cover remaining short | 0; remain in `manage` until next confirmed state check |
| Subsequent poll: positions.short_xyz.quantity = 0 | `position_flat` → `ADVANCE` | 0; enter `done` |

If ask gaps straight to $74, `take_profit_75` wins and the runner closes the whole residual short instead of mechanically executing the $85 and $80 reductions. If a limit cover already filled during a squeeze, the runner must reconcile that fill before any later action sizes a cover.

#### ADVANCE: argument-free explicit progression

`ADVANCE` is a structural control-flow action, not a broker order, repeatable trade, or implicit consequence of a true condition. It has **no arguments whatsoever**, including `id`, `repeat`, `target`, or `message`. The parser must reject any extra keys, and the action must be the **last** action in its rule. Logging requires a separate `LOG` action placed before it:

```yaml
- id: 10
  name: position_flat
  when: {op: "=", args: [{ref: positions.short_xyz.quantity}, 0]}
  actions:
    - {action: LOG, message: "Managed short is flat", repeat: ONCE}
    - {action: ADVANCE}
```

These are invalid and must fail parsing/validation:

```yaml
- {action: ADVANCE, repeat: ONCE}
- {action: ADVANCE, target: xyz}
- {action: ADVANCE, message: "done"}
- {action: ADVANCE, id: next_step}
```

Executing `ADVANCE` requires a declared destination and a reconciled, nonambiguous broker/action state. The runner durably records a `STEP_ADVANCED` event before activating the destination. The rule stack itself is re-evaluated on future ticks if no `ADVANCE` occurs. For the `done` terminal step, there is no destination and no `ADVANCE` rule.

#### Order-state and repeat-policy requirements

The example deliberately uses action-level `repeat: ONCE` for trade and cancellation actions; `ADVANCE` is expressly exempt and rejects all metadata including `id`, `name`, and `repeat`. The target architecture also contemplates `ON_FALSE` (rearm only after observing a **fresh false evaluation** followed by true) and `ALWAYS` (allow another distinct invocation once the previous one is resolved). These policies are **not implemented**. Optional integer rule/action IDs and readable names support diagnostics and event provenance. Durable execution identity also depends on the immutable definition hash, rule/action locator and invocation ledger; a future version migration must explicitly reconcile identity when IDs or names change.

A cancel request does not imply successful cancellation. The runner must confirm terminal states of matching orders, refresh the broker position, then submit a cover only for the reconciled remaining short. Pending or ambiguous submissions suspend trading; there is no automatic retry of a reserved instruction. `PLAN_SYMBOL` is a proposed order ownership scope, not an account-wide `CANCEL_ALL`.

There is a deliberate tension in this example: a `CLOSE` **limit** order can remain working after its one-shot action is disarmed. A higher-priority emergency rule must still be able to cancel that working order, reconcile any partial fills, and replace the residual with a more aggressive order. This is why order/position observation is part of the runner's state, rather than an assumption baked into rule evaluation.

The example does **not** specify when or how an unfilled lower-priority limit cover should be canceled absent a higher-priority trigger, nor does it guarantee a fill at the limit price. Those behaviors must be designed before live trading.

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
