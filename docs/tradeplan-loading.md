# TradePlan: strategy definitions, execution, and recovery

TradePlan is a small, explicit state machine for self-hosted trading automation using the [Qkt design specification](https://www.tryqkt.com/). The normal scope is **one strategy instance managing one underlying**, possibly with multiple option legs, multiple orders, and different exit rules. Its purpose is to enforce clear strategy definitions and reliable execution. The public loader, current YAML subset, and read-only monitor are described under [Current implementation and usage](#current-implementation-and-usage). The library is intended for use with any broker, but the current implementation only covers Charles Schwab via their individual trader API. See [developer.schwab.com](https://developer.schwab.com) for details and enrollment instructions.

This document is the **design contract** for the TradePlan architecture. Some of it is not yet implemented, but is intended to be, and you can depend on NotImplementedErrors to pop up when appropriate. The strategy definition is declarative; the runner owns evaluation and execution; Schwab is authoritative for broker orders and fills; a durable journal is authoritative for *our decisions and submissions*. A market observation alone never submits an order outside this lifecycle.

## 1. Objects and ownership

`DocumentLoader` parses a document and marshals it into an immutable `Strategy`, resolving declared references and rejecting malformed expressions. Loading performs **no broker requests** and never executes an action. `YamlDocumentLoader` can implement `parse()`, `marshal()`, and `validate()` itself; we do not need a class per transformation.

A `Strategy` holds an ID, name, parameters, named streams, named position definitions, declared steps, and a reference to its entry step. The YAML `steps` mapping is **not an execution sequence**. Its values are `StrategyStep` objects, and `entry` is resolved to the actual `StrategyStep` by the loader. Unreachable steps may exist. Every active strategy instance has exactly **one active step**.

A `StrategyStep` contains an **ordered** list of `Rule` objects and at most one `destination` step identifier. A `Rule` contains a Boolean `Expression` and an **ordered** list of `Action` definitions. `Action` is an immutable abstract instruction, with `Trade(Action)` covering `BUY`, `SELL`, and `CLOSE`; other actions include `CANCEL`, `LOG`, and the special control instruction `ADVANCE`. A `BracketSpec` is an optional semantic pattern in order specification, not a separate execution engine.

`StrategyRunner` is the main runtime class. It owns the evaluation clock, active-step pointer, broker snapshot, order handles, action repetition bookkeeping, reconciliation, and journal append operations. The strategy object itself has **no changing order, rule, or action state**. A runner can derive `get_action_state(action)` from journal events and current broker order observations; there is **no `ActionState` class**.

`Order` is an ABC for a broker-backed **handle**. `SchwabOrder` is its concrete implementation, for example. A handle stores the broker/account/order identity, a pointer to the originating `Action`, and a client dependency. `get_state()` fetches an authoritative broker snapshot (status, quantities, fills, child orders) in one call; `cancel()` requests cancellation but never assumes it succeeded. We do **not** keep an independently authoritative mutable `Order.status`. An order handle can be discarded and reconstructed after a restart.

An **order instruction** is distinct from an **order handle**. `OrderInstruction` (ABC) and `SchwabOrderInstruction` (concrete) live in the runner/execution layer, not in the strategy parser. The instruction converts an action and reconciled quantity into an immutable broker submission payload; a `SchwabOrder` exists only once its broker identity is known. `SchwabOrderInstruction` can represent a Schwab `SINGLE`, `OCO`, or `TRIGGER` order tree and validates complex-order capabilities. It is not a status-tracking object, and does not bypass reservation-before-submit.

### Definition model

```mermaid
classDiagram
    direction TB
    class DocumentLoader {
        <<abstract>>
        +load(source) Strategy
    }
    class YamlDocumentLoader {
        -parse(source) Mapping
        -marshal(document) Strategy
        -validate(strategy) None
    }
    class Strategy {
        +str id
        +str name
        +Stream[] streams
        +PositionDefinition[] positions
        +StrategyStep[] steps
        +StrategyStep entry
        +validate_rules() Report
    }
    class Stream {
        +str alias
        +str source
        +str timeframe
    }
    class PositionDefinition {
        <<abstract>>
        +str alias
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
        +str key
        +int id?
        +str name?
        +Rule[] rules
        +str destination?
    }
    class Rule {
        +int id?
        +str name?
        +Repeat repeat
        +Expression condition
        +Action[] actions
    }
    class Action {
        <<abstract>>
        +int id?
        +str name?
    }
    class Trade {
        <<abstract>>
        +PositionDefinition target
        +OrderType order
    }
    class Open
    class Buy
    class Sell
    class Close
    class Cancel
    class Log
    class Advance {
        <<control>>
    }
    class Expression {
        <<abstract>>
    }
    DocumentLoader <|-- YamlDocumentLoader
    YamlDocumentLoader ..> Strategy : marshals
    Strategy *-- Stream
    Strategy *-- PositionDefinition
    PositionDefinition <|-- EquityPosition
    PositionDefinition <|-- OptionsPosition
    OptionsPosition *-- OptionLeg
    Strategy *-- StrategyStep
    Strategy --> StrategyStep : entry
    StrategyStep *-- Rule
    StrategyStep --> StrategyStep : destination key
    Rule --> Expression : when
    Rule *-- Action : ordered
    Action <|-- Trade
    Trade <|-- Open
    Trade <|-- Buy
    Trade <|-- Sell
    Trade <|-- Close
    Action <|-- Cancel
    Action <|-- Log
    Action <|-- Advance
```

`Advance` inherits the *role* of an action but explicitly forbids the metadata shown on ordinary actions. Likewise, a `StrategyStep.destination` is a string identifier, while `Strategy.entry` is a resolved object reference. No `Transition` class, predecessor list, or implicit graph progression is required.

### Execution model

```mermaid
classDiagram
    direction LR
    class StrategyRunner {
        +Strategy strategy
        +Order[] orders
        +dict action_marks
        +StrategyStep active_step
        +evaluate()
        +execute(action)
        +get_action_state(action)
        +reconcile()
        +restore()
    }
    class Order {
        <<abstract>>
        +Action source_action
        +get_state() OrderSnapshot
        +cancel()
    }
    class SchwabOrder {
        +str account_id
        +str broker_order_id
        -SchwabClient client
        +get_state() OrderSnapshot
        +cancel()
    }
    class OrderInstruction {
        <<abstract>>
        +to_payload() Mapping
    }
    class SchwabOrderInstruction {
        +to_payload() Mapping
        +validate_capabilities()
    }
    class StrategyEvent {
        +int sequence
        +str kind
        +str strategy_instance
        +str plan_hash
        +str action_path
        +dict data
    }
    class Strategy
    class Action
    StrategyRunner --> Strategy
    StrategyRunner o-- Order : reconstructed handles
    StrategyRunner --> StrategyEvent : append / replay
    Order <|-- SchwabOrder
    OrderInstruction <|-- SchwabOrderInstruction
    StrategyRunner ..> OrderInstruction : creates before submit
    Order --> Action : source_action
```

`OrderSnapshot` above means a single immutable result of a broker fetch, **not another durable domain class that we must build**; a structured mapping is sufficient. Schwab's complex orders may contain child orders and per-leg execution activity. The broker adapter translates Schwab's native order tree without requiring one Python class for every nested shape.

## 2. Market streams, positions, and instrument identity

A trading strategy declares a **nonempty `strategy.positions` mapping**. This is the contract for exposure *belonging to this strategy*, not a second source of truth about account holdings. Streams supply market observations. A position declaration supplies instrument membership and a name by which rules and actions can find exposure. Normally one underlying is used, but an options position can have multiple legs.

Single equity:

```yaml
strategy:
  name: xyz_short
  streams:
    xyz: {source: "SCHWAB:XYZ", timeframe: quote}
  positions:
    short_xyz: {type: EQUITY, symbol: XYZ}
```

Two-leg put-credit spread (illustrative symbols; the contract resolver validates them):

```yaml
strategy:
  name: spx_put_credit
  streams:
    spx: {source: "SCHWAB:$SPX", timeframe: quote}
  positions:
    credit_spread:
      type: OPTIONS
      legs:
        - {side: SELL, symbol: "SPXW  261218P06000000", ratio: 1}
        - {side: BUY, symbol: "SPXW  261218P05950000", ratio: 1}
```

The preferred reference syntax is `{ref: positions.<alias>.<attribute>}`. The backwards-compatible `POSITION.<alias>.<attribute>` normalizes to the same reference. For a declared equity position only, legacy `POSITION.<alias>` means `positions.<alias>.quantity`; the shorthand is **not** supported for a spread.

| Reference | Meaning |
| --- | --- |
| `positions.short_xyz.quantity` | Signed equity shares, negative for short |
| `positions.short_xyz.is_flat` | No shares owned by the strategy |
| `positions.credit_spread.quantity` | Number of complete spread units |
| `positions.credit_spread.is_flat` | **Every** managed option leg is flat |
| `positions.credit_spread.pnl` | Aggregate P&L of the managed legs, once supported |

`quantity == 0` for a spread **does not** prove flatness: one leg could remain. Use `is_flat` as the closing condition. Before acting on any flat condition, the runner must also reconcile outstanding plan-owned orders and ambiguous submissions that could change the exposure.

For consistency, `target` on a managed trading action names a declared **position alias**. `BUY` and `SELL` on an equity position resolve to that equity; `OPEN` on a multileg options position opens the structure with the declared long/short leg directions, independent of whether its net premium is a credit or debit. `CLOSE` reduces the position up to its reconciled residual, never opens the reverse position. `CLOSE quantity: 25` closes **up to** 25 shares of a short; `CLOSE` without quantity closes its remaining exposure. On an options position, `CLOSE` refers to a broker-supported multileg closing order, with `quantity` counted in **complete spread units**. The runner does not independently leg into or out of a spread unless the strategy explicitly specifies such risk.

Broker account net positions alone cannot always identify ownership if other strategies or manual trades share the exact contracts. The runner therefore reconciles order executions linked to its strategy and account positions. If those sources disagree or allocation is ambiguous, it **suspends** rather than guesses.

## 3. Steps, rules, actions, and progression

The runner evaluates the one active step using a fresh, internally consistent market/account/order snapshot. **Rules are checked in YAML order; the first eligible true rule wins.** A condition that is false simply permits examination of the next rule. A true rule with all of its ordinary actions already disarmed cannot permanently shadow lower rules. A rule with no eligible work is skipped.

An evaluation with **no selected rule** does nothing. The runner remains on the same step and evaluates again at the next tick. A trade firing also does **not** advance the step.

Only `{action: ADVANCE}` changes the active step, to its single declared `destination`. It must be the **last action in its rule** and takes **zero arguments**: no `id`, `name`, `repeat`, `target`, `message`, or `on_failure`. All extras fail parsing/validation. To log something first, use a separate `LOG` action. Advancing is blocked while related executions/orders have unresolved outcomes; record `STEP_ADVANCED` durably before switching the active step. Entering a terminal step with no destination ends that strategy instance.

One example of explicit progression:

```yaml
manage:
  destination: done
  rules:
    - id: 10
      name: flat
      repeat: ONCE
      when: {ref: positions.short_xyz.is_flat}
      actions:
        - {action: LOG, message: "Position is flat"}
        - {action: ADVANCE}
```

`ADVANCE` gets an automatically derived event-path index but is never mutated to hold an `id`. Evaluation checks for false observations across **all rule predicates** where needed for `ON_FALSE` rearming, even if a higher-priority rule wins. Only the first eligible true rule executes actions.

### Action failure policy

Ordinary actions accept an optional `on_failure` field. The allowed values
are `accept` and `suspend` (case-insensitive); the default is `suspend`.
The policy applies to a **resolved unsuccessful action**, not to a rule's
repeat eligibility or the raw broker order status.

| Policy | Behavior |
| --- | --- |
| `accept` | Log the unsuccessful outcome and continue the ordered action list |
| `suspend` | Log the reason, suspend the runner and stop the action list |

For example, a cancellation may lose a race with a fill. A plan author can
explicitly tolerate that resolved failure and proceed to close the remaining
strategy-owned exposure:

```yaml
actions:
  - {action: CANCEL, target: short_xyz, scope: PLAN_POSITION, on_failure: accept}
  - {action: CLOSE, target: short_xyz, on_failure: suspend,
     order: {type: MARKET, tif: DAY}}
```

Acceptance does not turn a failed action into a success, authorize an
overlapping close, or waive ownership reconciliation. Unknown broker state,
ambiguous submission, or journal failure still suspends regardless of policy.
A confirmed absence of a cancellation target is intended to produce
`NO_TARGET`, but the current ownership resolver does not yet implement that
distinction. The runner currently logs suspension; durable suspension and
external notification remain future work. `LOG` accepts the field but does
not yet return a typed outcome. `ADVANCE` remains argument-free.

### Rule repeat policies

Every nonterminal rule specifies `repeat` explicitly. It governs re-invocation of the **entire ordered action sequence**, not individual actions; `ADVANCE` rules also declare a repeat policy. This is invocation policy, not proof of an order fill.

| Policy | When it may initiate another invocation |
| --- | --- |
| `ONCE` | Only one durable invocation reservation per strategy instance; never automatically retry |
| `ON_FALSE` | Initially eligible; after invoking, require a **new observed false** evaluation of its containing rule followed by true |
| `ALWAYS` | Eligible on each true evaluation, after its previous invocation has resolved |

A false observation can rearm an `ON_FALSE` rule while its previous order remains working, but **rearmed is not executable** until the rule's previous invocation has a resolved outcome. The runner must distinguish "armed" from "broker order has reached terminal status." A working order is not automatically canceled when the price condition turns false.

The runner builds and validates a broker-specific `OrderInstruction` from the immutable action and its current reconciled position, then reserves each action durably **before** any broker submission/cancellation call, and records order linkage and terminal outcomes separately. It executes an action list **in order**, allowing each action to resolve before moving to the next; cancellations must be confirmed before replacement orders are submitted. An interrupted rule sequence resumes from its durable action history, never blindly restarts at the first action. A rejected, expired, or canceled order can be terminal without having delivered the intended quantity: do not confuse *invoked*, *accepted*, *filled*, and *completed*. Apply the declared action failure policy only after a resolved outcome; unresolved effects always block progression.

All trading rules affecting the same position are serialized by the runner. A new rule may explicitly cancel a working order from another action, but it must first settle that cancellation and reconcile its fills before submitting overlapping close quantity. There is no automatic cancellation based merely on rule selection.

A `LIMIT + DAY + ONCE` trade is a **validation error**, because the limit can expire unfilled while the action stays permanently disarmed. Use `LIMIT + DAY + ON_FALSE` for a price-triggered retry *after* a false-to-true cycle, or `LIMIT + GTC + ONCE` when a persistent working order is wanted. `ON_FALSE` is **not** `ON_EXPIRE`: if the condition stays continuously true across an expiry, the rule does not automatically retry. `MARKET + DAY + ONCE` is allowed; an unusual rejection or failure is logged and notified, not silently resubmitted. An ambiguous broker response always suspends the affected execution.

For a `when: ask >= 106` threshold, a new false observation means **ask < 106**, not `<= 106`. The next rise to `>= 106` can execute again if the previous order has reached a safe terminal state.

## 4. Worked example: one equity, competing squeeze and profit exits

This example shorts 100 XYZ shares. Its **single `manage` step** contains competing squeeze escalation and favorable-price exit rules. Price thresholds and share counts are illustrative, not trading advice. The step declaration order is deliberately different from execution order. All explicit metadata is optional except the strategy identity, position definition, rule conditions, actions, and mandatory repeat policy on every rule.

```mermaid
flowchart TD
    E["short_entry: SELL 100"] -->|"resolved fill, ADVANCE"| M["manage: evaluate priority rules"]
    M -->|"position flat: ADVANCE"| D["done"]
    M -->|"ask >= 112"| X["CANCEL, reconcile, MARKET CLOSE"]
    M -->|"ask >= 108"| H["CANCEL, reconcile, LIMIT 108"]
    M -->|"ask >= 106"| L["CANCEL, reconcile, LIMIT 102"]
    M -->|"ask <= 75"| P["CLOSE residual"]
    M -->|"ask <= 80"| P80["CLOSE up to 25"]
    M -->|"ask <= 85"| P85["CLOSE up to 25"]
    X -->|"reconcile"| M
    H -->|"order may remain working"| M
    L -->|"order may remain working"| M
    P -->|"reconcile"| M
    P80 -->|"reconcile"| M
    P85 -->|"reconcile"| M
```

```yaml
strategy:
  id: 90c0b766-3b58-4f84-aa19-0860fc2dfebc
  name: xyz_short_squeeze_with_scale_out
  version: 1
  streams:
    xyz: {source: "SCHWAB:XYZ", timeframe: quote}
  positions:
    short_xyz: {type: EQUITY, symbol: XYZ}

  entry: short_entry

  steps:
    manage:
      id: 20
      name: manage
      destination: done
      rules:
        - id: 10
          name: position_flat
          repeat: ONCE
          when: {ref: positions.short_xyz.is_flat}
          actions:
            - {action: ADVANCE}

        - id: 20
          name: squeeze_market
          repeat: ONCE
          when: {op: ">=", args: [{ref: xyz.ask}, 112]}
          actions:
            - {id: 10, name: cancel_emergency, action: CANCEL, target: short_xyz,
               scope: PLAN_POSITION, on_failure: accept}
            - {id: 20, name: market_cover, action: CLOSE, target: short_xyz, on_failure: suspend,
               order: {type: MARKET, tif: DAY}}

        - id: 30
          name: squeeze_limit_108
          repeat: ON_FALSE
          when: {op: ">=", args: [{ref: xyz.ask}, 108]}
          actions:
            - {id: 10, name: cancel_108, action: CANCEL, target: short_xyz,
               scope: PLAN_POSITION, on_failure: accept}
            - {id: 20, name: limit_cover_108, action: CLOSE, target: short_xyz, on_failure: suspend,
               order: {type: LIMIT, tif: DAY, limit_price: 108}}

        - id: 40
          name: squeeze_limit_102
          repeat: ON_FALSE
          when: {op: ">=", args: [{ref: xyz.ask}, 106]}
          actions:
            - {id: 10, name: cancel_102, action: CANCEL, target: short_xyz,
               scope: PLAN_POSITION, on_failure: accept}
            - {id: 20, name: limit_cover_102, action: CLOSE, target: short_xyz, on_failure: suspend,
               order: {type: LIMIT, tif: DAY, limit_price: 102}}

        # Deepest profit threshold goes first: <=75 also meets <=80 and <=85.
        - id: 50
          name: take_profit_75
          repeat: ONCE
          when: {op: "<=", args: [{ref: xyz.ask}, 75]}
          actions:
            - {id: 10, name: cancel_working, action: CANCEL, target: short_xyz,
               scope: PLAN_POSITION, on_failure: accept}
            - {id: 20, name: final_cover, action: CLOSE, target: short_xyz, on_failure: suspend,
               order: {type: MARKET, tif: DAY}}

        - id: 60
          name: take_profit_80
          repeat: ONCE
          when: {op: "<=", args: [{ref: xyz.ask}, 80]}
          actions:
            - {id: 10, name: cancel_working, action: CANCEL, target: short_xyz,
               scope: PLAN_POSITION, on_failure: accept}
            - {id: 20, name: cover_80, action: CLOSE, target: short_xyz, quantity: 25, on_failure: suspend,
               order: {type: MARKET, tif: DAY}}

        - id: 70
          name: take_profit_85
          repeat: ONCE
          when: {op: "<=", args: [{ref: xyz.ask}, 85]}
          actions:
            - {id: 10, name: cancel_working, action: CANCEL, target: short_xyz,
               scope: PLAN_POSITION, on_failure: accept}
            - {id: 20, name: cover_85, action: CLOSE, target: short_xyz, quantity: 25, on_failure: suspend,
               order: {type: MARKET, tif: DAY}}

    # The steps form a graph; declaration order is irrelevant.
    done:
      rules: []

    short_entry:
      id: 10
      name: short_entry
      destination: manage
      rules:
        - id: 10
          name: entry_confirmed
          repeat: ONCE
          when: {op: "<", args: [{ref: positions.short_xyz.quantity}, 0]}
          actions:
            - {action: ADVANCE}
        - id: 20
          name: open_short
          repeat: ONCE
          when: {op: "<=", args: [{ref: xyz.bid}, 100]}
          actions:
            - {id: 10, name: initial_short, action: SELL, target: short_xyz,
               sizing: 100, order: {type: MARKET, tif: DAY}}
```

The `short_entry` completion rule deliberately accepts **any confirmed short quantity**, not only exactly -100. It may advance only after the entry order has resolved and all working/pending entry instructions are reconciled. A partially filled entry must still reach `manage` rather than becoming an unmanaged short; the profit `CLOSE quantity: 25` actions already cap closure to the actual residual. If the entry action is consumed but leaves **no position** (for example, a rejected market order), the runner reports an unfulfilled/stalled entry rather than assuming completion or submitting again.

The runner stays in `manage` even if XYZ sits at $100 and no rule fires. If ask falls to $84 it covers up to 25 shares **once**, leaving 75; a later $79 observation covers another 25; at $74 the more urgent `<=75` rule covers **the reconciled remainder**. A gap directly to $74 skips the intermediate covers. The next confirmed flat observation selects `position_flat` and performs `ADVANCE`. No step change happens merely because an order was submitted or filled.

The working squeeze limit order **stays open** until filled, explicitly canceled, or expired according to its TIF. Higher squeeze thresholds replace it through ordered `CANCEL → reconcile → CLOSE`. Profit-taking rules explicitly cancel any still-working conflicting cover first, so their market closes cannot stack with prior limit covers. A `DAY` squeeze order that expires unfilled can be eligible after a later false-to-true price cycle only if its failure was accepted or the suspended runner was explicitly recovered; it does **not** auto-retry solely because it expired. The examples deliberately suspend on unsuccessful CLOSE actions.

If any entry, cover, or cancellation is only partially filled or is ambiguous, the runner reconciles broker order and position state before permitting subsequent quantity-dependent actions. It must never overcover an equity short or turn it long. More than one active rule or independent timer cannot trade this strategy simultaneously.

## 5. Multileg strategy pattern

A multileg position is **one named position with multiple contracts**. Entry and exit actions refer to that position alias. The `SchwabOrderInstruction` adapter creates one supported complex order tree (including OCO/trigger child instructions where requested); **independent leg submissions are not an acceptable silent fallback**. The position resolver uses authoritative option contract metadata rather than guessing from strings.

```yaml
strategy:
  id: 90c0b766-3b58-4f84-aa19-0860fc2dfebd
  name: spx_put_credit_example
  streams:
    spx: {source: "SCHWAB:$SPX", timeframe: quote}
  positions:
    credit_spread:
      type: OPTIONS
      legs:
        - {side: SELL, symbol: "SPXW  261218P06000000", ratio: 1}
        - {side: BUY, symbol: "SPXW  261218P05950000", ratio: 1}
  entry: enter
  steps:
    enter:
      destination: manage
      rules:
        - repeat: ONCE
          when: {ref: positions.credit_spread.is_flat}
          actions:
            - {action: OPEN, target: credit_spread, sizing: 1, on_failure: suspend,
               order: {type: LIMIT, tif: GTC, limit_price: 5.00,
                       price_effect: CREDIT}}
        - repeat: ONCE
          when: {op: ">", args: [{ref: positions.credit_spread.quantity}, 0]}
          actions: [{action: ADVANCE}]
    manage:
      destination: done
      rules:
        - name: flat
          repeat: ONCE
          when: {ref: positions.credit_spread.is_flat}
          actions: [{action: ADVANCE}]
        - name: risk_exit
          repeat: ONCE
          when: {op: "<=", args: [{ref: spx.close}, 5950]}
          actions:
            - {action: CANCEL, target: credit_spread, scope: PLAN_POSITION, on_failure: accept}
            - {action: CLOSE, target: credit_spread, on_failure: suspend,
               order: {type: MARKET, tif: DAY}}
        - name: profit_exit
          repeat: ONCE
          when: {op: ">=", args: [{ref: spx.close}, 6100]}
          actions:
            - {action: CANCEL, target: credit_spread, scope: PLAN_POSITION, on_failure: accept}
            - {action: CLOSE, target: credit_spread, on_failure: suspend,
               order: {type: LIMIT, tif: GTC, limit_price: 1.00,
                       price_effect: DEBIT}}
    done:
      rules: []
```

The example is a **shape of a strategy**, not a promise that every broker accepts every order combination. `OPEN` of an options position opens the declared long/short structure; the concrete broker adapter constructs the appropriate buy/sell-to-open instructions for each leg. The explicit `price_effect: CREDIT` or `DEBIT` disambiguates net limit prices (broker-specific signs are an adapter responsibility), and this field is part of the new design rather than currently implemented syntax. An entry order still working must not be submitted again; the action reservation and broker reconciliation enforce that. Different exit rules can close the same position, but an unresolved exit blocks another close until a higher-priority rule explicitly cancels and reconciles the earlier order. A flat completion rule must check **all legs** and all outstanding related orders before advancing.

### Unmatched legs and degraded positions

A complete-spread quantity is **not** a complete exposure inventory. If an externally changed position, corporate action, failed broker combination, or partial settlement leaves a residual single option leg, `positions.credit_spread.quantity` may be zero while `positions.credit_spread.is_flat` is false. At that point a whole-spread `CLOSE` may be invalid, and mechanically retrying it could increase rather than reduce risk.

The runner detects per-leg mismatches from the broker and its linked fills, records a notification, and **suspends automatic trading** for that position unless the document contains an explicitly validated leg-specific recovery instruction. We do not silently replace an atomic spread exit with independent leg orders. How to express manual/explicit leg cleanup is a separate supported workflow, not an implicit meaning of `CLOSE`.

## 6. Order lifetime, broker authority, and reconciliation

`SchwabOrder.get_state()` retrieves current broker state for one account/order ID, including fill quantities, execution history, and child-order information when applicable. The runner can also fetch account orders and positions to reconcile orders without an ID. Native broker status (working, filled, canceled, expired, rejected, pending cancel, partial, etc.) is authoritative; a submitted cancellation is **not** a completed cancellation.

Orders should remain working after the triggering condition becomes false. **No cancellation without an explicit `CANCEL` action** or the order's own broker lifetime. `CANCEL scope: PLAN_POSITION` selects only known plan-owned orders linked to the named position. `CANCEL scope: PLAN_SYMBOL` is the broader plan-owned, same-underlying scope; neither means "cancel every order in the account for this ticker." Ownership is determined from the journal's broker-ID links, not inferred from symbol matching. A broker lacking a scope-wide cancel primitive must cancel the linked IDs individually and reconcile each outcome. Higher priority rules can execute a cancel/replace sequence, but it must wait for confirmed terminal status and refreshed fills before calculating the replacement size. An expired `DAY` order counts as terminal, not filled.

The runner does not place independent overlapping closing orders that could exceed remaining exposure. With partial fills it calculates residual against current strategy-owned fills and any still-working close reservations. Before `CLOSE` or `ADVANCE` it confirms position ownership and pending-order effects are unambiguous. A broker-side protective OCO/bracket may stay managed by Schwab, but its child-order state must also be reconciled.

## 7. Durable history and restart (minimal contract)

The journal's job is to preserve **decisions and correlation**, not to compete with Schwab as the order-status authority. The journal must persist enough of the validated order instruction (account, instrument/legs, side, quantity, TIF, and price fields or an immutable payload hash plus recoverable payload) to reconcile an unknown submission after a crash; the live `SchwabOrder` object alone cannot supply that information. A single append-only `StrategyEvent` record can hold sequence number, event kind, strategy instance, definition version/hash, path to the action, timestamp, and structured data. The minimum events to support safe recovery are:

| Event | Why it is durable |
| --- | --- |
| `ACTION_RESERVED` | Establishes that an external instruction **might** have been issued |
| `ORDER_LINKED` | Maps our invocation to broker, account, and order ID |
| `ORDER_OBSERVED` | Optional audit snapshot of broker outcomes/fills |
| `CONDITION_FALSE_OBSERVED` / `ACTION_REARMED` | Restores `ON_FALSE` eligibility across restarts |
| `STEP_ADVANCED` | Restores the active step unambiguously |
| `RUN_SUSPENDED` / `PLAN_VERSION_ACTIVATED` | Documents a safety stop or explicit version migration |

The critical ordering is **durably commit `ACTION_RESERVED` before sending a broker request** (for example, a committed append in SQLite or a file append with appropriate durability guarantees), then link the broker order ID as soon as known. A crash after reservation but before receiving the ID leaves an **ambiguous submission**, not permission to retry. Reconciliation searches account orders/executions with instrument, parameters, account, and submission time, but an ambiguous match leads to suspension and notification.

On restart, the runner loads the **exact saved strategy version**, replays its events to find the active step, reservations, and last false observations, reconstructs each known `SchwabOrder` from the recorded broker identifiers and its immutable source `Action`, and fetches fresh Schwab order and position state. It also investigates reservations without a linked broker ID. **Only after reconciliation succeeds** does rule evaluation resume. Nothing automatically reruns simply because an in-memory object was lost.

This avoids relying on a broker-provided *idempotency key* or an elaborate transactional order database. It **does not** magically guarantee exactly-once external side effects across an unknowable network failure: when the result cannot be proven, the runner fails closed instead of resubmitting. Journal writes, broker HTTP posts, and Git synchronization are not one atomic transaction. Git can receive asynchronous backups, but the primary reservation journal must be durably available **locally before submission**.

### Readable event locators

Event headers use `<strategy id:name>.<step id:name>.<rule id:name>.<action id:name>`. Each optional name is omitted if absent. Rule/action IDs are optional integers; if omitted, the journal derives the **zero-based list index**. A step ID defaults to its zero-based declaration index in the `steps` mapping. Step mapping keys resolve topology; an optional step `name` is for display.

```text
90c0b766-3b58-4f84-aa19-0860fc2dfebc:xyz_short_squeeze_with_scale_out.20:manage.30:squeeze_limit_108.20:limit_cover_108
90c0b766-3b58-4f84-aa19-0860fc2dfebc:xyz_short_squeeze_with_scale_out.0.0.0
```

Even `{action: ADVANCE}` receives a *derived* action-index locator, without gaining any metadata fields. These are human navigation aids, **not stable identities across modified plan versions**. The journal additionally retains the plan hash, instance identity, invocation/reservation key, broker IDs, and event sequence; unnumbered items that move in YAML cannot silently inherit an older action's one-shot state.

When a strategy that has already executed is edited, its new definition hash **requires an explicit operator-approved migration**: compare the definitions and broker state, review current step and action eligibility, preserve or intentionally rearm prior actions, and record `PLAN_VERSION_ACTIVATED`. Reordering or renumbering is not silently interpreted as new opportunities to trade.

## 8. Validation and implementation boundaries

Mandatory load-time validation covers parse/semantic types, declared references, destination and entry resolution, leg ratios and contract metadata, supported action/order fields, one terminal destination policy, and an acyclic initial step topology. Terminal steps have no destination. The loader should not pretend the broker supports an order type without broker-capability validation at activation.

`Rule.id`, `Rule.name`, `Action.id`, and `Action.name` are optional. An explicit `id` must be an integer (not `bool` or numeric string); a `name` must be a nonempty string. `StrategyStep.id` and `StrategyStep.name` are likewise optional; its mapping key is the mandatory structural identifier.

An explicit, later `strategy.validate_rules()` method checks author-facing correctness. An item's **effective ID** is its supplied integer or, if omitted, its zero-based declaration index. Within each step, effective rule IDs must be **strictly increasing** in evaluation order; within each rule, effective action IDs must be **strictly increasing** in execution order. This includes the positional ID of argument-free `ADVANCE`. Effective IDs must therefore also be unique in their respective scopes. Step IDs need not increase (steps form a graph), but their effective IDs must be unique within the strategy. Supplied rule names must be unique within their step, action names within their rule, and optional step display names within the strategy. IDs may have gaps or be omitted entirely. These checks do **not** reorder execution.

For example, rule IDs `0, 1, 2` (all implicit) pass, as do explicit `10, 20, 30`. A rule with `id: 10` followed by an unnumbered rule at index one has effective IDs `10, 1` and **fails** the optional ordering check; choose consistent explicit numbering or omit the IDs throughout. An explicit action ID `1` followed by an unnumbered `ADVANCE` at action index one also fails because the two actions would share the event path. `ADVANCE` accepts no metadata and cannot be followed by another action.

The strategy validator also flags unsafe repeat/TIF combinations such as `LIMIT + DAY + ONCE`, unknown position fields, contradictory/overlapping order definitions, and unresolved symbols. Authors can call `strategy.validate_rules()` at any time, but **live `StrategyRunner.start()` must run the safety-relevant validation and refuse activation on errors**. Validation is not merely a lint command users can forget. Runtime activation additionally verifies broker-supported complex order shapes, current orders/positions, quote freshness, and ownership. Unknown or stale price data is an **error**, never a false condition used to rearm `ON_FALSE`.

For a modest strategy, the delivery boundary is deliberately narrow: one underlying, one active step, serial action execution, one runner, broker-authoritative order snapshots, and a durable event stream. Do not add concurrent state machines, a mutable state subclass per action, hidden transitions, automatic repricing, or silent duplicate submissions.

---

## 9. Acceptance cases for the runner

These are observable behaviors to implement and test with **broker calls patched out**. Tests should run against an immutable plan, deterministic snapshots, an append-only in-memory/test journal, and a fake broker whose orders can move through working, partial, filled, canceled, expired, and unknown states.

| Given | Required behavior |
| --- | --- |
| Position open, no `when` true | Keep the current step; submit nothing |
| `ONCE` condition true on ten successive ticks | Exactly one reservation and at most one broker submission |
| `ON_FALSE` condition true, then false, then true | Rearm after an observed false; submit again **only** when the previous invocation is resolved |
| Earlier `ON_FALSE` order still working | A newly true condition does not create a second overlapping order |
| `LIMIT + DAY` expires, condition remains true | Do not retry merely because of expiry; report expiration |
| `LIMIT + DAY` expires, later false then true | Eligible for a new invocation under `ON_FALSE` |
| Higher squeeze threshold while lower limit working | Execute explicit `CANCEL`, confirm broker terminal status, reconcile fills, then cover only residual exposure |
| Partial fill before cancel confirmation | Recalculate remaining position from broker executions; never overcover |
| Entry resolves with a partial short | Advance into position management after reconciliation; never strand an unmanaged exposure in entry |
| Entry is rejected or expires without any fill | Notify and mark the strategy/action stalled; no blind retry or silent completion |
| True higher-priority rule whose actions were consumed | Skip it, allowing a later eligible rule to fire |
| `ADVANCE` after confirmed flat position | Journal the step change and activate destination; without `ADVANCE`, stay |
| Crash after durable reservation, before broker ID | Query recent broker activity; **never** blind-retry; suspend if identification is ambiguous |
| Crash after broker ID recorded | Reconstruct a fresh `SchwabOrder` handle, retrieve its current state, resume only after reconciliation |
| Strategy YAML reordered/changed after execution | Demand explicit migration; never inherit action eligibility by coincidental array index |
| Option spread with unmatched residual leg | Do not declare flat, submit an implicit leg order, or advance; notify/suspend |
| Duplicate effective event IDs, unordered IDs, duplicate names | Report exact step/rule/action locations in `validate_rules()` |

A single runner owns the order-submission path for a strategy instance; if two processes can run the same instance, enforce an exclusive process/lease lock before starting either. The journal is only useful if simultaneous runners cannot both replay the same state and submit independently.

### Practical implementation order

First implement the typed immutable definition + loader/validation, then the simple runner with **no broker side effects** and deterministic snapshots. Add the durable reservation journal and one-runner locking **before** turning on Schwab submissions. Next add `Order` / `SchwabOrder` with recovery by broker ID and ambiguity suspension. Then implement repeated-action policies, cancel-and-replace, partial fills, and multileg snapshots with explicit validation of broker capabilities. Finally add operator-approved plan version migration. The CLI remains a thin interface to the same callable Python runner methods; it must not implement a separate execution state machine.

---

## Current implementation and usage

The commands and API examples below describe what is implemented today. They are retained here as migration guidance; the strategy schema above is the architectural design and is not yet accepted by the current parser.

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
      repeat: ONCE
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
      repeat: ONCE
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
      repeat: ONCE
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

For an offline test or notebook, define each option with full contract
metadata and inject a lookup that returns the matching `Option`. The timestamp
and convention values below are **illustrative fixture values**, not verified
Schwab contract metadata. For live trading, replace them with authoritative
contract terms.

```python
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from schwab_cli.tradeplans import get_loader
from schwab_cli.tradeplans.contracts import Option, Symbol
from schwab_cli.tradeplans.resolver import ContractResolver

expiry = datetime(2026, 12, 18, 21, 0, tzinfo=timezone.utc)
underlying = Symbol("SPX")

metadata = {
    "SPXW  261218P06000000": Option(
        name="SPXW  261218P06000000",
        underlying=underlying,
        expiration=expiry,
        strike=Decimal("6000"),
        right=Option.Right.PUT,
        multiplier=Decimal("100"),
        settlement_type=Option.Settlement.CASH,
        exercise_type=Option.Exercise.EUROPEAN,
    ),
    "SPXW  261218P05950000": Option(
        name="SPXW  261218P05950000",
        underlying=underlying,
        expiration=expiry,
        strike=Decimal("5950"),
        right=Option.Right.PUT,
        multiplier=Decimal("100"),
        settlement_type=Option.Settlement.CASH,
        exercise_type=Option.Exercise.EUROPEAN,
    ),
}

resolver = ContractResolver(metadata.get)
strategy = get_loader(Path("spx_put_credit.yaml"), resolver=resolver).load()

print(strategy.name)
print([leg.contract.strike for leg in strategy.positions["credit_spread"].legs])
# [Decimal('6000'), Decimal('5950')]
```

The YAML file must define `strategy.positions.credit_spread` with the same
two option symbols, as shown in the multileg example above. You can also
load already-read YAML **text** directly:

```python
from schwab_cli.tradeplans.loader import YamlDocumentLoader

strategy = YamlDocumentLoader(resolver=resolver).load(yaml_text)
```

This deliberately does **not** infer SPX contract conventions from the root,
use market quotes, or contact Schwab. Dynamic contract lookup will be
implemented through a provider adapter separately. For now, the default
loader rejects `OPEN OPTIONS` if no resolver is injected.

The monitor merged in #50 remains read-only. This PR **does not enable
`positions add --plan --submit`**; PR #51 is superseded. Runtime capabilities,
fill progression and order risk checks require
separate implementation.

### Loading a TradePlan from a notebook

The public entry point is `get_loader(path).load()`. It returns a validated
`Strategy` object, **not** a YAML mapping, and it never submits orders.
For equity-only plans, no contract resolver is needed; for options, use the
fully defined `metadata` and `resolver` above.

```python
from pathlib import Path
from schwab_cli.tradeplans import get_loader, Strategy

strategy: Strategy = get_loader("myplan.yaml").load()
# or
strategy = get_loader(Path("myplan.yml")).load()

print(strategy.id)
print(strategy.name)
print(list(strategy.steps))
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

