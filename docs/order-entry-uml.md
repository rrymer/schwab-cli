# TradePlans architecture UML

This document covers the **implemented** strategy parsing/semantic marshalling pipeline and the **proposed** Schwab order-entry design. Mermaid diagrams render directly in GitHub Markdown.

## Historical parsing and marshalling design (legacy PlanStep)

> **Historical snapshot:** Legacy PlanStep/Transition and blocks are not the supported current model. The current model is Strategy → StrategyStep → Rule → Action. See [loading](tradeplan-loading.md) and [execution](execution.md). The diagrams in this section are retained for design history.

The class diagram follows the current code in `tradeplans/utils.py`, `loader.py`, `semantics.py`, `contracts.py`, and `formatting.py`. Here **marshalling** means constructing typed domain objects from YAML and formatting a `TradePlan` for display, **not** round-tripping it back to YAML or generating broker requests.

```mermaid
classDiagram
    direction TB

    class FileDocumentLoader {
        +Path path
        +DocumentLoader document_loader
        +load() TradePlan
    }
    class DocumentLoader {
        <<abstract>>
        +load(source) TradePlan
    }
    class YamlDocumentLoader {
        +SemanticInterpreter interpreter
        +PlanCompiler compiler
        +GraphValidator validator
        +load(source) TradePlan
    }
    class SemanticInterpreter {
        <<abstract>>
        +interpret(document) Strategy
    }
    class QktYamlSemanticInterpreter {
        +interpret(document) Strategy
    }
    class PlanCompiler {
        <<abstract>>
        +compile(strategy, document) TradePlan
    }
    class QktYamlPlanCompiler {
        +ExpressionCompiler expressions
        +ActionCompiler actions
        +compile(strategy, document) TradePlan
    }
    class ExpressionCompiler {
        +compile(raw) Expression
        +condition(raw) Expression
    }
    class ActionCompiler {
        +ContractResolver resolver
        +compile(raw, aliases) Action
    }
    class ContractResolver {
        +resolve(symbol) Option
    }
    class GraphValidator {
        <<abstract>>
        +validate(plan)
    }
    class AcyclicPlanValidator {
        +validate(plan)
    }
    class TradePlan {
        +str identifier
        +Strategy strategy
        +str entry
        +PlanStep[] steps
        +__str__() str
    }
    class Strategy {
        +str name
        +Stream[] streams
        +Rule[] rules
    }
    class PlanStep {
        +str identifier
        +Action[] actions
        +Transition[] transitions
    }

    DocumentLoader <|-- YamlDocumentLoader
    SemanticInterpreter <|-- QktYamlSemanticInterpreter
    PlanCompiler <|-- QktYamlPlanCompiler
    GraphValidator <|-- AcyclicPlanValidator

    FileDocumentLoader o-- DocumentLoader
    YamlDocumentLoader o-- SemanticInterpreter
    YamlDocumentLoader o-- PlanCompiler
    YamlDocumentLoader o-- GraphValidator
    QktYamlPlanCompiler o-- ExpressionCompiler
    QktYamlPlanCompiler o-- ActionCompiler
    ActionCompiler o-- ContractResolver

    QktYamlSemanticInterpreter ..> Strategy : constructs
    QktYamlPlanCompiler ..> TradePlan : constructs
    TradePlan *-- Strategy
    TradePlan *-- "1..*" PlanStep
    Strategy *-- "0..*" Rule
    PlanStep *-- "0..*" Transition
```

`get_loader(path)` creates a `FileDocumentLoader` that reads the YAML file and delegates to `YamlDocumentLoader.load(source)`. The YAML loader rejects duplicate keys, unsupported values and oversized or cyclic inputs, then calls `SemanticInterpreter.interpret()`, `PlanCompiler.compile()`, and `GraphValidator.validate()` in sequence. The validator checks reachability, terminal steps, references to successor steps and acyclic graph structure. Validation is on by default.

The semantic interpreter creates the `Strategy` and its `Stream` definitions. The plan compiler constructs `Rule`, `PlanStep`, `Transition`, and typed `Action` objects; `ExpressionCompiler` builds `Literal`, `Reference`, and `Operation` expression nodes. An `ActionCompiler` can use an injected `ContractResolver` to resolve option symbols; the default option compiler fails closed without one. Parsing does **not** submit an order.

### Intended strategy model (not yet implemented)

This is the conceptual model we're moving toward. In particular, `EntryTrade` and `CompiledStep` do not belong in this hierarchy, and entry/exit intent is supplied by the rule/action semantics, not a separate step wrapper.

```mermaid
classDiagram
    direction TB

    class Strategy {
        +str name
        +Stream[] streams
        +Rule[] rules
    }
    class Stream {
        +str alias
        +str source
        +str timeframe
    }
    class Rule {
        +Expression condition
        +Action[] actions
    }
    class Expression {
        <<abstract>>
    }
    class Literal
    class Reference
    class Operation
    class Action {
        <<abstract>>
    }
    class Trade {
        <<abstract>>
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
    class OrderCompiler {
        +compile(action, context) OrderInstruction[]
    }
    class OrderInstruction {
        <<abstract>>
    }

    Strategy *-- Stream
    Strategy *-- Rule
    Rule --> Expression : condition
    Rule --> Action : actions
    Expression <|-- Literal
    Expression <|-- Reference
    Expression <|-- Operation
    Action <|-- Trade
    Trade <|-- Buy
    Trade <|-- Sell
    Trade <|-- Close
    OrderCompiler ..> Action
    OrderCompiler ..> OrderInstruction
```

The actual refactor needs a decision about **where named transitions, terminal semantics, and graph validation live** if the separate step graph disappears. Removing `PlanStep` without replacing those guarantees would quietly weaken safety.

### Typed semantic model and human-readable marshalling (current implementation)

```mermaid
classDiagram
    direction TB

    class TradePlan {
        +Strategy strategy
        +PlanStep[] steps
        +__str__() str
    }
    class Strategy {
        +Stream[] streams
        +Rule[] rules
    }
    class Stream {
        +str alias
        +str source
        +str timeframe
    }
    class Rule {
        +Expression condition
        +Action[] actions
    }
    class PlanStep {
        +Action[] actions
        +Transition[] transitions
    }
    class Transition {
        +str destination
        +Expression condition
    }
    class Expression {
        <<abstract>>
        +references() set
    }
    class Literal
    class Reference {
        +str name
    }
    class Operation {
        +str name
        +Expression[] operands
    }
    class Action {
        <<abstract>>
        +verb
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
    class BracketSpec {
        +Expression stop_loss
        +Expression take_profit
    }
    class TradePlanFormatter {
        <<function>>
        +format_trade_plan(plan) str
    }

    TradePlan *-- Strategy
    TradePlan *-- PlanStep
    Strategy *-- Stream
    Strategy *-- Rule
    Rule --> Expression : condition
    Rule --> Action : actions
    PlanStep --> Action : actions
    PlanStep *-- Transition

    Expression <|-- Literal
    Expression <|-- Reference
    Expression <|-- Operation
    Operation *-- Expression : operands

    Action <|-- Trade
    Trade <|-- Buy
    Trade <|-- Sell
    Trade <|-- Close
    Buy --> BracketSpec
    Sell --> BracketSpec

    TradePlan ..> TradePlanFormatter : __str__ delegates
```

`TradePlanFormatter` is a **diagram label for the module-level function** `format_trade_plan(plan)`, **not a Python class**. `print(plan)` calls `TradePlan.__str__()` and that function to render the compiled plan's streams, rules, actions and transitions. No YAML serializer or reversible marshalling API is implemented. `repr(plan)` retains the standard dataclass representation.

---

## Implemented adoption path

```mermaid
classDiagram
    NamedAction <|-- Adopt
    class Adopt {
        +target: str
        +quantity: int
    }
    StrategyRunner --> AccountAdopter : adopt_position
    AccountAdopter --> SQLiteJournal : atomic ownership claim
    AccountAdopter --> SchwabReadAPI : holdings and orders GET
    AccountAdopter --> StrategyRunner : account and owned observations
```

ADOPT is not a Trade or an OrderInstruction. It emits POSITION_ADOPTED and updates strategy_owned_leg in one local transaction. ADVANCE remains a separate action. Adoption-only mode never installs an order factory or submits a broker order. The explicit restricted live runtime extends this service with a factory.

## Implemented live-close composition

~~~mermaid
classDiagram
    StrategyRunnerStartup --> StrategyRunner : start / resume
    StrategyRunner --> OrderFactory : build_order
    StrategyRunner --> Order : active_order
    Order <|-- SchwabOrder
    AccountAdopter <|-- LiveCloseRuntime
    LiveCloseRuntime --> OrderFactory : configures
    LiveCloseRuntime --> StrategyRunner : active invocation context
    LiveCloseRuntime --> SQLiteJournal : reconciled ownership
    SchwabOrder --> SQLiteJournal : reserve / link / observe / resolve
    SchwabOrder --> SchwabHTTPTransport : POST / GET
    OrderFactory ..> SchwabOrder : constructs
~~~

The existing factory contract and build_order method remain unchanged. LiveCloseRuntime supplies the transport, ownership resolver and active invocation context provider. StrategyRunner retains the active abstract Order and orchestrates its blocking lifecycle; recovery reconstructs the linked Order before the first update. This applies only to the restricted single-unit LIMIT GTC close path, not the proposed bracket design below. See [execution](execution.md#restricted-live-close-composition).

## Order-entry UML design (proposed)

These diagrams describe the proposed first equity bracket order. The later design supersedes the ideas of a separate `OrderIntent` and `CompiledStep`; strategy steps and rules are already compiled.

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
