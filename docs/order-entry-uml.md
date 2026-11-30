# Order-entry UML design

These are **proposed** class diagrams for the first equity bracket order in Schwab CLI. They document design discussions, not an implemented order-entry system. The later design supersedes the earlier idea of a separate `OrderIntent` and `CompiledStep`. Strategy steps and rules are already compiled.

## 1. Strategy semantics to broker instructions

This diagram shows the boundary between our existing strategy/action model and the proposed execution model. `OrderCompiler` consumes an already-compiled action plus execution context; it does not compile a second strategy or create a `CompiledStep`.

```mermaid
classDiagram
    direction TB

    class Strategy {
        +Rule[] rules
    }

    class Rule {
        +Expression condition
        +Action[] actions
    }

    class Action {
        <<abstract>>
    }

    class Buy {
        +Symbol target
        +SizingSpec sizing
        +OrderType order
        +BracketSpec bracket
    }

    class BracketSpec {
        +Expression stop_loss
        +Expression take_profit
    }

    class OrderInstruction {
        <<abstract>>
        +validate()
        +to_payload() dict
    }

    class SchwabOrderInstruction {
        +str orderStrategyType
        +str orderType
        +str duration
        +OrderLeg[] orderLegCollection
        +SchwabOrderInstruction[] childOrderStrategies
        +validate()
        +to_payload() dict
    }

    class OrderCompiler {
        +compile(action, context) OrderInstruction[]
    }

    class SchwabOrderAdapter {
        +submit(instruction)
        +get_order(order_id)
        +cancel(order_id)
    }

    Strategy *-- Rule
    Rule --> Action
    Action <|-- Buy
    Buy --> BracketSpec

    OrderInstruction <|-- SchwabOrderInstruction
    OrderCompiler ..> Action
    OrderCompiler ..> OrderInstruction
    SchwabOrderInstruction *-- "0..*" SchwabOrderInstruction : children
    SchwabOrderAdapter --> SchwabOrderInstruction
```

The concrete `SchwabOrderInstruction` is intentionally recursive. `SINGLE`, `OCO`, and `TRIGGER` describe Schwab order strategy types **within** that class, rather than requiring three additional subclasses. Quantity belongs to the order leg, not a shared property of every instruction. `OrderLeg` is a prospective broker payload element and needs separate design before options support.

## 2. Broker order structure for a simple equity bracket

An existing `Buy` action contains a market entry and `BracketSpec(stop_loss=725, take_profit=740)`. The proposed `OrderCompiler` turns the bracket into an OCO group under a trigger parent. This is the logical class-level composition, not a guarantee Schwab accepts the exact payload without schema and account-capability checks.

```mermaid
classDiagram
    direction TB

    class OrderInstruction {
        <<abstract>>
        +validate()
        +to_payload() dict
    }

    class SchwabOrderInstruction {
        +str orderStrategyType
        +str orderType
        +str duration
        +OrderLeg[] orderLegCollection
        +SchwabOrderInstruction[] childOrderStrategies
    }

    class OrderLeg {
        +Symbol symbol
        +str instruction
        +Decimal quantity
    }

    class OrderCompiler {
        +compile(action, context) OrderInstruction[]
    }

    class BracketSpec {
        +Expression stop_loss
        +Expression take_profit
    }

    OrderInstruction <|-- SchwabOrderInstruction
    SchwabOrderInstruction *-- "0..*" SchwabOrderInstruction : childOrderStrategies
    SchwabOrderInstruction *-- "0..*" OrderLeg : orderLegCollection
    OrderCompiler ..> BracketSpec
    OrderCompiler ..> SchwabOrderInstruction
```

An **example object tree** of the diagram:

```text
SchwabOrderInstruction(orderStrategyType="TRIGGER")
├── entry: BUY 1 SPY, MARKET, DAY
└── child: SchwabOrderInstruction(orderStrategyType="OCO")
    ├── SELL 1 SPY, LIMIT 740, GTC
    └── SELL 1 SPY, STOP 725, GTC
```

Here the bracket becomes an OCO **during order compilation**, not in the strategy YAML. The triggering rule (such as `spy.ask >= 735`) remains in the strategy evaluation layer, and the parent BUY should be submitted only when the rule fires.

## Implementation boundaries

The models above are planned, not implemented. Before live submission, verify Schwab's accepted `TRIGGER` / `OCO` nesting and duration combinations. The execution runtime also needs account authorization, buying-power and order validation, durable idempotency, ambiguous-submit reconciliation, fills/partial fills, and position/order state tracking. A broker-managed stop order may fill below its trigger price.

The design deliberately omits `OrderIntent` and `CompiledStep`: each existing compiled strategy step already contains the relevant actions, and order compilation yields the appropriate `OrderInstruction` objects.
