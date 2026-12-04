# Strategy runner: execution lifecycle and persistence

**Current implementation and design notes.** The immutable strategy model, synchronous runner, SQLite journal, Schwab transport/order adapter, conservative recovery and read-only adoption mode are implemented. Sections explicitly labeled idealized or proposed are future design, not a promise of current capability. Explicit close-only strategy submission is implemented; live API verification is pending. General automated order submission is disabled. V1 uses a single-host synchronous Python process and cooperative CLI scheduler; order status polling remains blocking.

An immutable **Strategy** defines permission and intent. A **StrategyRunner** owns evaluation and invocation. A durable **journal** records what we decided to do and correlates our requests to Schwab. The **broker** alone is authoritative for actual orders, cancellations and executions. Neither a successful HTTP response nor a local journal entry proves a fill.

## Implementation status: linear StrategyRunner

`src/tradeplans/execution/runner.py` implements the first synchronous orchestration slice. `StrategyRunner.update(context=None) -> bool` refreshes its own observation stream with `update_stream()` and then follows the strategy's hierarchy, with no `RunnerDecision` wrapper or separately maintained decision object. It returns **True** when the step is already terminal at the beginning of a pass; **False** for an ordinary active pass, including a pass that advances into a terminal step. Completion is reported on the following `update()`:

~~~python
step = self.get_step()
if step.is_terminal:
    return True
self.update_stream()  # Refreshes self._context using the observation source.
rule = self.evaluate_rules(step)
if rule is not None:
    actions = self.get_actions(rule)
    for action in actions:
        if isinstance(action, Advance):
            self.advance_step()
        else:
            self.act(action)
            if self.suspended:
                break
~~~

`get_step()` returns the restored active `StrategyStep`; `runner.step` exposes that same step and `StrategyStep.is_terminal` identifies a step with no destination. The runner checks terminal status before fetching observations, preserving the current implementation's next-pass completion signal after ADVANCE. A terminal step returns `True` without market or broker calls and does not execute its own rules. A nonterminal step with no matching rule returns `False`; `evaluate_rules()` evaluates **all** predicates with the shared Monitor evaluator and returns the first true `Rule` or `None`; `get_actions()` returns the rule's ordered actions. `update_stream()` owns the observation refresh and writes the in-progress `self._context`, defaulting to Monitor's `schwab_snapshot(strategy)` for the currently supported read-only quote/equity snapshot. A custom observation provider can be injected at construction, and `update(context=...)` remains a test override that skips the fetch. This preview adapter does **not** establish broker/plan ownership and cannot authorize live trading. The context is scoped to one update and cleared after failures; missing/invalid observations fail closed.

**Action dispatch:** `act(action)` routes `Trade` (BUY/SELL/OPEN/CLOSE) and `Cancel` through the configured factory into `active_order`, then calls `process_order(order)` (legacy diagnostic/simulation action dispatch is retained) and applies the action's `on_failure` policy to its typed outcome. It routes `Log` to `process_log(action)` and `Adopt` to `adopt_position(action)` using a configured durable adoption service. The explicit `ADVANCE` path stays in `update()` and calls `advance_step()`; unknown action types fail closed.

**Blocking order lifecycle implemented:** `process_order() -> OrderOutcome` calls `build_order(action)`, requires `order.reserve()` to succeed before submission, calls `order.submit()`, and repeatedly reads and records normalized broker status. Working/partially filled statuses wait and poll. An exception or unknown status suspends the runner and propagates the error; there is no blind retry.

| Terminal OrderStatus | Trade OrderOutcome | CANCEL OrderOutcome |
| --- | --- | --- |
| FILLED | SUCCEEDED | ALREADY_FILLED |
| CANCELED | CANCELED | SUCCEEDED |
| EXPIRED | EXPIRED | EXPIRED |
| REJECTED | REJECTED | REJECTED |

Use `outcome.succeeded`, not Boolean coercion of an enum. `act()` logs and continues for a resolved unsuccessful outcome with `on_failure: accept`; with `on_failure: suspend` (the default), it logs the reason and stops the rule. Neither policy allows unresolved broker state or failed journal writes to be ignored.

The configured `schwab_order_factory` and `SchwabOrder` adapter exist, with injected transport, context provider and ownership resolver. Production transport, atomic reservations and linked-order recovery primitives exist. Durable suspension is journaled when an execution identity is configured. Restricted live-close composition is implemented; broader authorization and reconciliation remain incomplete. External notifications are not wired. Real broker compatibility remains unverified.

**Rule-owned repeat:** `Rule.repeat` now defines `ONCE`, `ON_FALSE` or `ALWAYS` for the **whole ordered action list**. Actions have no repeat property. `evaluate_rules()` observes all predicates and selects the first eligible true rule; a consumed true rule does not hide later eligible rules. After invocation, `ONCE` disarms; `ON_FALSE` rearms only after a later observed false; `ALWAYS` can run again once the previous blocking pass is resolved. Durable runners record invocation, completion and false observations; startup restores eligibility. Repeated order reservations remain conservatively blocked. The runner marks a rule consumed before its first action so an exception does not immediately cause an in-process replay.

**Progression:** durable runners commit `STEP_ADVANCED` before changing the pointer; transient diagnostic runners do not persist state. The existing monitor remains read-only.

The CLI dispatcher now constructs finite monitoring tasks and drives them through `TaskGroup`. Strategy updates and companion dashboards use the cooperative scheduler; the runner itself does not require cron, an event queue or asyncio.
## Startup and recovery: construct a coherent runner

Runner construction is separate from steady-state evaluation. `StrategyRunnerStartup.start()` explicitly activates a fresh instance using an acquired journal; `resume()` restores an existing instance only. The caller supplies the exact YAML definition; the journal stores its hash, not its contents.

~~~mermaid
flowchart TD
    A["resume(instance_id)"] --> B["Recover journal state"]
    B --> C{"Identity, hash and step valid?"}
    C -- No --> X["Refuse recovery"]
    C -- Yes --> D{"Active rule or pending order?"}
    D -- Neither --> E["Reconcile account"]
    D -- Linked order with matching active rule --> F["Restore order and pointers"]
    D -- Other interrupted state --> X
    F --> E
    E -- Discrepancy --> X
    E -- OK --> G["Return initialized runner"]
    G --> H["Next update: fresh rules or poll restored order"]
~~~

A restored order skips reserve and submit. It retains the exact reserved payload and linked ID. After terminal resolution, only rule completion or a final ADVANCE is permitted; any other remaining actions suspend. Interrupted rules without linked orders, unlinked reservations, changed hashes and durably suspended instances fail closed. No automated discovery or replay of uncertain submissions.

The generic linked-order recovery path is available through the Python API with injected dependencies. CLI resume is available with `--adopt-only` at a clean rule boundary or with `--submit` for a clean boundary or a linked single-unit close. Adoption-only mode refuses pending broker orders. The journal session must remain acquired for the entire runner lifetime.

## 1. Idealized event loop

A tick means **one complete, synchronous pass** through reconciliation, fresh observation, rule selection, and (when eligible) a single ordered decision/dispatch sequence. The process remains running and calls `tick()` itself inside a plain `while` loop. It sleeps between passes to limit polling and API requests; it does not depend on an external scheduler, an event queue, callbacks, or background tasks. In v1, a later event-driven source can replace the simple polling/wait policy without changing `tick()`. Startup recovery is a distinct phase and must complete before any active tick.

~~~mermaid
flowchart TD
    A["Start / restart"] --> B["Acquire exclusive instance lock"]
    B --> C["Load pinned definition; replay journal"]
    C --> D["Reconcile broker orders, fills, positions, unknown submissions"]
    D --> E{"Reconciliation complete?"}
    E -- No --> S["Journal RUN_SUSPENDED; notify; block trading"]
    E -- Yes --> F["Synchronous wait / poll interval"]
    F --> G["Run next linear tick: fetch market + broker snapshot"]
    G --> H{"Fresh, complete, consistent?"}
    H -- No --> X["No decision; do not infer FALSE"]
    X --> F
    H -- Yes --> I["Apply fills; calculate owned and reserved exposure"]
    I --> J{"State safe?"}
    J -- No --> S
    J -- Yes --> K["Evaluate all predicates for ON_FALSE rearming"]
    K --> L["Scan rules of active step in YAML order"]
    L --> M{"First true rule with eligible actions?"}
    M -- No --> F
    M -- Yes --> N["Resume ordered action sequence"]
    N --> O{"Action is ADVANCE?"}
    O -- Yes --> P{"Orders settled; transition safe?"}
    P -- No --> S
    P -- Yes --> Q["Commit STEP_ADVANCED; switch step"]
    Q --> F
    O -- No --> T["Validate action, residual quantity and broker capability"]
    T --> U["Commit ACTION_RESERVED + recoverable instruction"]
    U --> V["Send one broker instruction"]
    V --> W{"Submission result unambiguous?"}
    W -- No --> Y["Search broker activity; suspend if unresolved"]
    Y --> D
    W -- Yes --> Z["Commit ORDER_LINKED / invocation result"]
    Z --> AA{"Prior action safely resolved?"}
    AA -- No --> F
    AA -- Yes --> AP{"Succeeded or on_failure: accept?"}
    AP -- No --> S
    AP -- Yes --> AB{"More actions in selected rule?"}
    AB -- Yes --> N
    AB -- No --> F
~~~

### V1 application skeleton (illustrative)

The entire program is a normal blocking application. **One function owns control flow.** No worker scheduler, actor system, subscription bus, or task framework is needed.

~~~python
import time


def run_forever(runner, *, poll_seconds: float = 5.0):
    runner.acquire_lock()
    try:
        runner.restore()
        runner.reconcile()  # May suspend instead of authorizing new orders.

        while not runner.should_stop:
            runner.tick()    # One finite, synchronous decision pass.
            time.sleep(poll_seconds)
    finally:
        runner.close()
~~~

The example illustrates **control flow**, not production-ready exception handling. Real code should use an interruptible monotonic-time wait, classify read errors separately from ambiguous submissions, honor Schwab API throttling, and ensure `close()` never substitutes for **durable reservation-before-submit**. Shutdown closes the SQLite connection cleanly, but trading safety depends on completed SQLite commits during the loop, not on shutdown.

**Future nonblocking design (not the current runtime): a broker order may live longer than a tick.** `tick()` submits at most an authorized instruction, journals its correlation, and returns. A later tick observes the still-working order. It must not wait inside an action for a fill or resubmit while unresolved.

**Sequential means one decision owner, not one blocking transaction lasting until fill.** Each new decision uses a fresh observation. A failed quote/broker fetch produces no new trading action, and an ambiguous submission is never retried blindly.
### Loop contract

1. **Lock and restore.** One runner may own an instance's submission path. Load the exact saved strategy definition and version/hash; replay durable events to recover the active step, action eligibility, ongoing selected-rule sequence, outstanding reservations and broker order IDs. Reconstruct handles, not mutable order status.
2. **Reconcile before trading.** Fetch Schwab orders, fills and account positions. A reservation without a known broker order ID requires careful order discovery. An ambiguous submission cannot be blindly retried. An unmatched option leg is not a flat spread.
3. **Observe.** Build a coherent snapshot for all required rule references and order/position checks. Invalid/stale/missing observations are **unknown**, never Boolean false and never rearm ON_FALSE.
4. **Update repeat policy.** Read every relevant rule predicate even if an earlier rule wins, to capture false observations. ONCE may reserve one invocation of a rule per instance/version; ON_FALSE requires a new observed false after invocation and then true; ALWAYS may initiate again only after the previous rule invocation resolves. A rearmed action with a working earlier order is **not executable**.
5. **Select a rule.** Check the current step's rules in authored order. Choose the first true rule with eligible work. A true rule with all actions consumed cannot shadow later eligible rules. No selected rule means remain on the same step.
6. **Execute sequentially.** An action list is an ordered, durably resumable continuation. Before an external operation, validate remaining exposure and instruction, commit an invocation reservation with the complete payload, then submit/cancel. **Future design:** do not block the loop until a working order fills. The current implementation polls synchronously. Record its linkage, then return to another synchronous tick to poll broker state; resume dependent actions only after their prerequisites are reconciled. An explicit CANCEL needs broker-confirmed terminal status and refreshed partial fills before a replacement CLOSE is sized. Continue after a resolved unsuccessful action only if its declared policy is accept; otherwise suspend.
7. **Advance explicitly.** Only argument-free ADVANCE, last in its rule, can select the declared destination. Persist STEP_ADVANCED before changing the active pointer. A working order or unknown submission may block progression. Trade actions never auto-advance. A terminal step ends the instance.
8. **Wait or suspend.** Working orders remain working even if a predicate turns false. No automatic cancel, retry, order splitting, or recovery trade. Suspended instances require reconciliation and potentially an operator decision.

**Invariant:** The journal is authoritative for *our reservations and causal ordering*; Schwab is authoritative for *external side effects*. There is no distributed transaction between the two. Exactly-once broker execution cannot be promised. No-blind-replay is the achievable safety guarantee.

### Decision cases

| Situation | Required behavior |
| --- | --- |
| ONCE true on many ticks | One durable reservation and at most one attempted broker submission |
| ON_FALSE true → false → true | Rearm only on observed false; next invocation waits for prior resolution |
| ALWAYS continually true | Fresh safety check and prior terminal reconciliation each time |
| Limit DAY expires | Terminal does not mean filled; does not rearm ON_FALSE on its own |
| Higher-priority true rule is exhausted | Evaluate lower rules normally |
| Snapshot missing, invalid or stale | No invocation, no false observation |
| Predicate becomes false with order working | Leave working until explicit CANCEL or broker expiry |
| CANCEL followed by CLOSE | Reconcile terminal order and fills; proceed on success or explicitly accepted resolved failure, then size residual close |
| Resolved unsuccessful action with on_failure: suspend (default) | Log reason and suspend before subsequent actions |
| Resolved unsuccessful action with on_failure: accept | Log failure and continue, subject to independent safety checks |
| Unknown broker state or failed journal commit | Suspend regardless of on_failure |
| Still-working close plus proposed new close | Do not overclose owned exposure |
| Spread left with an unmatched leg | Suspend, never automatically close one leg |
| Crash after reservation / lost HTTP response | Discover broker order or suspend; never blind retry |
| Edited or reordered YAML | Explicit migration; no accidental new action identity |
| Two processes request same instance | Exclusive lease/lock, single dispatcher |

## Monitor compatibility (required for v1)

The pure evaluator in `tradeplans.strategy.evaluator` and observation services in `tradeplans.monitoring.strategy` are **read-only** and must remain so. Their public interfaces are `SnapshotConditionEvaluator.evaluate(expression, context)`, `observe_step(strategy, context, *, step_name=None, evaluator=None) -> PlanObservation`, and `schwab_snapshot(strategy)`. The runner and monitor must accept the **same immutable `Strategy`, `StrategyStep`, `Rule`, `Action`, and `Expression` contracts**; no conversion to a second runtime AST or divergent interpretation of operators.

**Reuse predicate semantics:** The runner uses the same `ConditionEvaluator` contract and should reuse `SnapshotConditionEvaluator` (or a shared pure evaluator extracted from the monitor) to interpret rule expressions. No separate implementation of `AND`, comparisons, references, or wildcard predicates. Evaluation errors / missing references must fail closed, and a non-Boolean WHEN is invalid. Both paths preserve authored rule ordering and explicit `ADVANCE` destinations.

**Do not confuse preview with execution:** `observe_step()` selects the *first true rule* for a given step and context, without knowing repeat eligibility, journal history, selected-rule continuation or broker state. The live runner selects the first **true and eligible** rule and must additionally enforce reservations, ownership, current exposure, broker capability and active-step identity. Consequently, their *predicates and rule order* must agree, but their chosen action can differ when the previewed action has already been consumed. A monitor preview must never be interpreted as authorization to trade.

**Do not reuse `schwab_snapshot()` as an execution safety check:** It currently fetches supported quote fields and account-level **equity** quantities. Its docstring explicitly says account totals are **not strategy-owned positions**. Production `ObservationSource` may build a richer, freshness-validated snapshot for those same reference names, but must reconcile strategy-owned fills, working orders and option legs before executing. For an identical supplied context, the pure evaluator should produce the same Boolean results in both monitor and runner.

**One application, two modes:** The linear application can present a monitor/preview mode that only reads and reports using the existing API, and a runner mode that also loads SQLite history and may execute authorized actions. Monitor mode must not create action reservations, mutate the journal, or submit/cancel orders. It can optionally display a *read-only* status projection from SQLite if that is added as a separate reporting API; no dependency on SQLite is imposed on the existing `observe_step()`.

**Compatibility tests (stdlib `unittest`):** For the same strategy and deterministic context, assert identical predicate outcomes and authored rule priority; verify the runner skips a consumed first true rule while monitor still previews it; verify malformed/stale input blocks execution; ensure monitor never calls journal writes or broker submit/cancel; ensure monitoring continues to work with no journal configured.

## 2. UML class diagram

**Existing:** Strategy, StrategyStep, Rule, Action, ConditionEvaluator, Order and OrderInstruction (last two live in `tradeplans.execution.order`). **Proposed:** a synchronous StrategyRunner, journal, broker gateway, observation source, instance lock, Schwab concrete types and event record. The Order and OrderInstruction contracts now live in the execution package rather than the declarative strategy package. OrderSpec remains in declarative strategy definitions.

~~~mermaid
classDiagram
    direction LR
    class Strategy {
        <<existing immutable>>
        +str id
        +int version
        +StrategyStep entry
        +Mapping steps
        +Mapping positions
    }
    class StrategyStep {
        <<existing immutable>>
        +str key
        +str destination
        +Rule[] rules
    }
    class Rule {
        <<existing immutable>>
        +Expression condition
        +Action[] actions
    }
    class Action {
        <<existing abstract>>
        +str verb
    }
    class OrderSpec {
        <<existing immutable>>
        +OrderKind kind
        +TimeInForce tif
    }
    class StrategyRunner {
        <<proposed>>
        +start(instance_id)
        +restore()
        +tick()
        +reconcile()
        +suspend(reason)
    }
    class ConditionEvaluator {
        <<existing abstract>>
        +evaluate(expression, snapshot)
    }
    class ObservationSource {
        <<proposed interface>>
        +snapshot(requirements)
    }
    class BrokerGateway {
        <<proposed interface>>
        +submit(instruction)
        +cancel(order_id)
        +get_orders(account_id)
        +get_fills(account_id)
        +get_positions(account_id)
    }
    class OrderInstruction {
        <<existing abstract; relocate>>
        +to_payload()
    }
    class SchwabOrderInstruction {
        <<proposed>>
        +validate_capabilities()
        +to_payload()
    }
    class Order {
        <<existing abstract; relocate>>
        +source_action
        +get_state()
        +cancel()
    }
    class SchwabOrder {
        <<proposed>>
        +account_id
        +broker_order_id
        +get_state()
        +cancel()
    }
    class Journal {
        <<proposed abstract interface>>
        +append(event)
        +reserve(invocation, payload)
        +load(instance_id)
    }
    class SQLiteJournal {
        <<proposed sole v1 backend>>
        +transaction()
    }
    class InstanceLease {
        <<proposed interface>>
        +acquire(instance_id)
        +renew()
        +release()
    }
    class StrategyEvent {
        <<proposed immutable>>
        +int sequence
        +str kind
        +datetime occurred_at
        +str instance_id
        +str definition_hash
        +str action_path
        +dict data
    }
    Strategy *-- StrategyStep
    StrategyStep *-- Rule
    Rule *-- Action
    Action ..> OrderSpec : trades use
    StrategyRunner --> Strategy : pinned definition
    StrategyRunner --> ConditionEvaluator
    StrategyRunner --> ObservationSource
    StrategyRunner --> BrokerGateway
    StrategyRunner --> Journal
    StrategyRunner --> InstanceLease
    StrategyRunner ..> OrderInstruction : constructs
    StrategyRunner o-- Order : reconstructed handles
    Journal --> StrategyEvent : persists
    Journal <|.. SQLiteJournal
    OrderInstruction <|-- SchwabOrderInstruction
    Order <|-- SchwabOrder
    SchwabOrder --> BrokerGateway : broker reads
    SchwabOrder --> Action : source
~~~

The runner owns *coordination*, not a second mutable status class for each action or order. Order.get_state() retrieves broker authority; a handle is reconstructible from account, broker ID and source action. The broker adapter validates single, OCO and trigger order trees without silently converting an atomic spread into independent legs. SnapshotConditionEvaluator currently supports read-only preview; production snapshots require an explicit freshness and completeness contract.

### Suggested module layout

~~~text
src/tradeplans/
    tradeplans/      # immutable contracts, semantics, loader and validation
    execution/
        runner.py     # one serialized instance event loop
        journal.py    # journal ABC + SQLite implementation, projection and reservations
        broker.py     # gateway protocol + Order / OrderInstruction ABCs
        schwab.py     # Schwab-specific payloads, order handles and gateway
        observations.py
        locking.py
~~~

Module names are proposed, not an indication that these implementations exist.

### Diagnostic stdout journal (implemented)

`execution/state.py` provides `StdoutJournal` as a deliberately **non-durable** first journal implementation. It writes one JSON object per line, flushes output, and assigns **process-local**, per-instance sequence numbers for inspecting the event flow. Those numbers restart from 1 when the process restarts and must never be used for replay, deduplication, durable reservations or order authorization.

```python
from tradeplans.execution import EventKind, StdoutJournal, StrategyEvent

journal = StdoutJournal()  # stdout; or StdoutJournal(stream) for testing
event = StrategyEvent(
    kind=EventKind.LOG_EMITTED,
    instance_id="demo-instance",
    definition_hash="demo-definition",
    data={"message": "strategy started"},
)
journal.append(event)
```

`StrategyRunner(..., journal=StdoutJournal())` can also emit diagnostic events through `runner.emit_event(event)`. This is an **output acknowledgment, not a durable commit**. A runner configured with a non-durable journal rejects `process_order()` before constructing or submitting an order.

**macOS Console option (manual, no new dependency):** pipe a diagnostic CLI's stdout through the built-in `logger` utility, for example `python your_diagnostic_script.py | tee >(logger -t schwab-cli)` in zsh. This displays the output while forwarding it to the macOS logging facility; visibility and retention in Console.app can vary with OS logging configuration. Native, filterable Unified Logging integration with an explicit subsystem can be added later through an optional macOS-specific adapter, not by treating system logs as an execution database.

Never send tokens, account identifiers, or other secrets in diagnostic event data.

## 3. Historical proposed database schema ERD

The diagram below is retained as design history. The implemented schema is version 2 in [database.md](database.md); there is no strategy-definition table, lease table or separate observation table. YAML remains authoritative.

**Chosen journal backend: SQLite only for v1**, through Python's standard-library `sqlite3`, behind a small `Journal` ABC. No Git-backed journal, no optional production backend, and no extra event-sourcing framework. Use foreign keys, explicit transactions and an appropriately durable journal mode/settings. The database records definition identity, durable decisions and broker correlation; broker order state is **not** a locally writable authority. A materialized projection may be rebuilt from events, but must never discard an unresolved reservation.

~~~mermaid
erDiagram
    STRATEGY_DEFINITION ||--o{ STRATEGY_INSTANCE : pinned_by
    STRATEGY_INSTANCE ||--o{ STRATEGY_EVENT : records
    STRATEGY_INSTANCE ||--o{ ACTION_INVOCATION : reserves
    ACTION_INVOCATION ||--o{ BROKER_ORDER_LINK : identifies
    BROKER_ORDER_LINK ||--o{ BROKER_OBSERVATION : snapshots
    STRATEGY_EVENT ||--o| ACTION_INVOCATION : reserves
    STRATEGY_EVENT ||--o| BROKER_ORDER_LINK : links
    STRATEGY_INSTANCE ||--o| INSTANCE_LEASE : protected_by

    STRATEGY_DEFINITION {
        string definition_hash PK
        string strategy_id
        int version
        text canonical_source
        datetime created_at
    }
    STRATEGY_INSTANCE {
        string instance_id PK
        string definition_hash FK
        string account_id
        datetime activated_at
        datetime ended_at
    }
    STRATEGY_EVENT {
        string instance_id PK,FK
        int sequence PK
        string kind
        datetime occurred_at
        string definition_hash FK
        string action_path
        string invocation_id
        json event_data
    }
    ACTION_INVOCATION {
        string invocation_id PK
        string instance_id FK
        string definition_hash FK
        string action_path
        int invocation_number
        string reservation_key UK
        int reserved_sequence
        string broker_account_id
        string instruction_hash
        json instruction_payload
    }
    BROKER_ORDER_LINK {
        string link_id PK
        string invocation_id FK
        string broker_name
        string broker_account_id
        string broker_order_id
        string parent_link_id FK
        int linked_sequence
    }
    BROKER_OBSERVATION {
        string observation_id PK
        string link_id FK
        datetime observed_at
        string broker_status
        json broker_snapshot
        string snapshot_hash
    }
    INSTANCE_LEASE {
        string instance_id PK,FK
        string owner_token
        datetime lease_expires_at
        int generation
    }
~~~

The STRATEGY_EVENT key is composite (instance_id, sequence). Mermaid PK,FK labels are diagram annotations; the implementation must express composite primary and foreign keys explicitly. JSON means validated TEXT in SQLite; timestamps are stored in a documented UTC format.

### Proposed table responsibilities (historical)

| Table | Invariants / constraints |
| --- | --- |
| STRATEGY_DEFINITION | Canonical immutable serialized strategy; hash pins exact content and metadata. Do not silently reload edited files. |
| STRATEGY_INSTANCE | Runtime activation identifier (UUID), account, pinned definition; distinct from authored Strategy.id. |
| STRATEGY_EVENT | Append-only (instance_id, sequence), durable causal history; kinds include ACTION_RESERVED, ORDER_LINKED, ORDER_OBSERVED, CONDITION_FALSE_OBSERVED, ACTION_REARMED, STEP_ADVANCED, RUN_SUSPENDED, PLAN_VERSION_ACTIVATED. |
| ACTION_INVOCATION | Durable unique reservation: UNIQUE(instance_id, definition_hash, action_path, invocation_number), UNIQUE(reservation_key). Includes recoverable frozen instruction, account and hash. ONCE additionally enforces no second invocation by eligibility checks and a constraint covering its action identity. |
| BROKER_ORDER_LINK | Links invocation to broker/account/order ID; UNIQUE(broker_name, broker_account_id, broker_order_id); nullable parent_link_id for broker OCO/TRIGGER trees. Never infer plan ownership solely from ticker. |
| BROKER_OBSERVATION | Optional immutable snapshots/fill evidence. Auditable, not authoritative for future status; always refresh broker state on restart. |
| INSTANCE_LEASE | Exclusive dispatcher identity, expiry and fencing generation. A lock cannot cancel a request already in flight. |

### Original SQLite design policy (historical)

Use `sqlite3` from the Python standard library with one writer connection owned by the linear runner. Enable `PRAGMA foreign_keys=ON` on each connection; set an explicit lock wait (`busy_timeout`) and fail closed if a write cannot be committed. Use WAL for normal single-host operation where supported, and choose a durability policy (for example `PRAGMA synchronous=FULL`) that is tested against the deployment filesystem. No transaction may remain open while making a network request to Schwab.

A SQLite `database is locked` error is **not** permission to proceed without journaling. SQLite's file locks are generally released when a process exits; unexpected contention calls for diagnosing live connections, long-lived transactions or filesystem problems, not deleting an imagined stale lock. Keep write transactions short and serialize reservation and state-transition writes. A clean shutdown closes the connection; a crash is handled by SQLite recovery and the runner's broker reconciliation protocol.

Use SQLite indexes on `strategy_event(instance_id, sequence)`, `action_invocation(instance_id, action_path)` and `broker_order_link(broker_name, broker_account_id, broker_order_id)`; the primary keys and uniqueness rules defined below must be enforced by the database. Optional materialized active-strategy checkpoints are recoverable projections updated in the same transaction as the event boundary they represent. Do not introduce file byte offsets or a second, separately committed journal.
**Transactional reservation boundary:** acquire instance ownership; generate an invocation key; validate position and broker capability against a fresh snapshot; atomically append ACTION_RESERVED and insert ACTION_INVOCATION with full recoverable payload and account; **commit durably before any external request**. On broker acknowledgement, atomically append ORDER_LINKED and write BROKER_ORDER_LINK. A crash between the commits leaves an *ambiguous reservation*, not an invitation to repeat submission.

For ACTION_REARMED, CONDITION_FALSE_OBSERVED, STEP_ADVANCED and RUN_SUSPENDED, the journal event suffices as the durable decision. Do not create an independent writable action_state table. The selected-rule continuation is projected from action reservation and resolution events, so restarting mid-list does not repeat prior actions.

**No Git design:** SQLite is the durable local event journal, not an intermediate cache before a Git commit. Remote backup/export, if added later, is a separate operational concern and never required for safe order submission. The `Journal` ABC exists for test doubles, not because v1 needs multiple production storage implementations.

**Schema simplification for first delivery:** STRATEGY_DEFINITION, STRATEGY_INSTANCE, STRATEGY_EVENT, ACTION_INVOCATION and BROKER_ORDER_LINK are core. BROKER_OBSERVATION is optional if live broker queries and durable summary events suffice. INSTANCE_LEASE may be realized as a single-host process lock for v1, but dual-process dispatch must be impossible before enabling live submissions.

## 4. Recovery matrix (implemented conservative policy)

| Failure boundary | Safe continuation |
| --- | --- |
| Before ACTION_RESERVED commit | Resume fresh evaluation only if no active rule; otherwise refuse |
| Reservation committed, no linked ID | Refuse recovery; operator review |
| Response lost / timeout | Refuse recovery without linked ID |
| Broker accepted before ORDER_LINKED commit | Refuse recovery; manual linking is not yet exposed in CLI |
| After link commit, before final fill observed | Rebuild handle and fetch fresh broker state |
| CANCEL requested but not confirmed | Wait/reconcile; no replacement yet |
| STEP_ADVANCED committed but rule incomplete | Refuse recovery; clean rule boundary restores destination |
| Definition altered or reordered | Reject hash mismatch; no migration implemented |
| Lease lost during dispatch | Stop writes and dispatch; new owner reconciles first |

A matching order is not automatically an unambiguous order: account, full legs, side, quantity, time and price may still coincide with an unrelated manual trade. If attribution cannot be proven, suspend rather than guessing.

## 5. Implementation and verification order

Implement the single-process synchronous `run_forever()` loop and a deterministic, **finite** `tick()` with fixed snapshots and a fake broker, without live side effects. Add a durable journal, exact-version replay and exclusive instance ownership next. Then enable reservation-before-submit and build Schwab order instructions/handles, followed by cancellation, partial fills, repeat eligibility, multi-leg mismatch handling and explicit version migration. A later asyncio or event-driven adapter is optional, not a v1 prerequisite. Monitor compatibility and SQLite reservation/replay tests are required before broker submission is enabled.

Tests use **unittest** and unittest.mock with broker, clock and persistence dependencies injected or patched; no pytest, no live account actions. In particular, test each crash boundary, idempotency of journal replay, strict priority/eligibility behavior and suspension on ambiguous submissions.

Open choices to resolve during implementation: exact SQLite durability settings for the host filesystem, broker-specific order-tree identifiers and fill deduplication, coherent quote timestamps, verified correlation support, handling of operator-approved recovery, and whether cross-host fencing is required. None should weaken the durable-reservation-before-submit rule.


## Schwab HTTP transport

`tradeplans.brokers.schwab.transport.SchwabHTTPTransport` implements the
`SchwabTransport` protocol. Construct it with a specific encrypted account
identifier, or explicitly resolve the unique configured account with
`SchwabHTTPTransport.from_unique_account()`. The account binding is fixed
for subsequent requests; each request obtains a current access token.

The saved Schwab Trader API documentation specifies POST orders (201 with
Location), GET order by ID (200 with JSON), and DELETE order by ID (200 with
an empty body). The transport validates these response contracts, including
the account and positive int64 order ID in the creation Location header.
It does not follow redirects, retry writes, or log response bodies.

Documented HTTP client rejections raise `SchwabRequestRejected`. Network
failures, unexpected write responses, server failures, and missing or invalid
creation identifiers raise `SchwabOutcomeUnknown`. Neither exception is a
normalized order lifecycle status. The runner currently suspends on both;
no exception authorizes a blind retry. DELETE success is not terminal fill
or cancellation evidence; the order adapter must still observe status.

The transport is injectable through the existing Schwab order factory. The restricted live-close runtime supplies the account-bound HTTP transport, context provider and ownership resolver. Other strategy writes remain disabled.


### Cooperative CLI task dispatch

```bash
tradeplans dashboard --interval 15
tradeplans strategy run plan.yaml --dashboard --dashboard-interval 15
```

The internal TaskGroup schedules finite updates using monotonic time. The
dashboard is a companion to strategy run and stops when the strategy ends.
There is no public group command. Standalone dashboard supports --once,
--include-ids, --technicals and --in-place. The companion uses append-only
output so it does not erase strategy logs. Ctrl-C or unhandled failures stop
the loop. HTTP remains synchronous.

### Diagnostic strategy run

`tradeplans strategy run plan.yaml [--interval 5] [--once]` loads a validated definition and schedules a diagnostic StrategyRunner through the same cooperative task group. LOG and ADVANCE execute locally, and rule eligibility persists for the current process only. On reaching a trade or cancel action, the runner suspends and returns an error without inventing a fill, advancing past the action, reserving an order, or activating an instance. Observations are read-only account/quote snapshots, not ownership evidence. `--submit` is rejected before any task is dispatched. A diagnostic runner may display the account dashboard using `--dashboard`. Live startup, durable replay and nonblocking order continuation remain outstanding.

### Dry run and journal inspection

`tradeplans strategy run plan.yaml --dry-run` emits JSON lines through StdoutJournal. Each run starts with empty synthetic holdings, a unique instance ID and SHA-256 of the loaded YAML bytes. It uses live read-only quotes but never account holdings for strategy position references. Supported trades validate resolved Schwab payloads and assume immediate complete fills; no prices, liquidity, slippage, working orders or partial fills are simulated. CANCEL reports NO_TARGET. The journal is ephemeral and no real order IDs are generated. Plain strategy run retains its stop-at-trade diagnostic behavior. --dry-run and --submit are mutually exclusive; dashboard output is separate to preserve JSON lines.

`tradeplans db tail INSTANCE_ID -n 20 -f` reads committed SQLite events for one instance, using a read-only connection per poll and sequence cursors. Omit -f for a snapshot; use -n 0 -f for new events only. --source selects a database and --interval controls polling. No execution lock, migration or database creation is performed.

### Offline synthetic playback

`tradeplans strategy run plan.yaml --dry-run --data '{"xyz.bid":99,"xyz.ask":99.05}'`

`tradeplans strategy run plan.yaml --dry-run --data-file scenario.json.gz`

Inline data accepts a JSON object or array of objects. Files accept .json, .jsonl or .ndjson, with optional .gz suffix. JSON Lines files are streamed one snapshot at a time, including gzip files; ordinary JSON arrays are loaded in memory. Each flat snapshot contains finite numeric or boolean values keyed by reference name. Position references default to synthetic holdings; explicit position observations override the predicate snapshot only, never the simulated ownership ledger used for CLOSE. No live quote, account, credential or database access is required. Playback runs without polling sleeps, stops at terminal step or input exhaustion (or --once), and emits snapshot indices and a completion reason. Exhaustion does not imply completion of the strategy. Immediate assumed fills remain the simulation model; no resting limit orders or actual short-sale execution are tested.

Dry-run journal output defaults to indented JSON on an interactive terminal and compact JSON Lines when redirected or piped. Override with `--pretty` or `--jsonl`. The event schema is identical in either format.

### Simulation dashboard and journal files

`tradeplans strategy run plan.yaml --dry-run --data-file scenario.jsonl.gz --journal run.jsonl` writes a new compact JSONL journal instead of printing events. Existing files are never overwritten. Without --journal, stdout behavior is unchanged. --pretty is incompatible with a journal file.

`tradeplans dashboard --journal run.jsonl --in-place` follows the simulation journal without Schwab authentication; add --once for a final snapshot. `tradeplans strategy run plan.yaml --dry-run --data-file scenario.jsonl.gz --journal run.jsonl --dashboard` displays the same simplified dashboard in the running process. Offline playback stays unpaced, with periodic intermediate frames and a final frame. Synthetic quantities and assumed fills are shown, not account balances or real execution prices. The dashboard follows a single run and rejects sequence gaps or file replacement; a partial final line is deferred until complete.

### Persisted instance discovery

`tradeplans strategy run --list` lists durable SQLite instances. `tradeplans strategy run --list --plan plan.yaml` filters by the SHA-256 of the exact YAML bytes, or the recorded logical strategy ID when activation metadata is available. YAML remains the definition source of truth. Unfinished/unknown instances sort first, then newest journal activity within each group. A terminal step is recognized from activation terminal-step metadata or the exact matching YAML, and only when no incomplete rule, unresolved reservation, residual ownership or suspension exists; otherwise older records may be labeled unfinished. IDs display as unique prefixes (minimum eight characters), accepted by the read-only prefix resolver. Listing performs no broker calls or execution writes. Dry-run JSONL journals are not durable instances. Live order submission remains disabled. Read-only adoption activation and clean-boundary resume are available with `--adopt-only`.

### Conservative recovery (Python API)

StrategyRunnerStartup.start explicitly activates a new instance under an acquired SQLiteJournal session. resume restores a clean rule boundary or one linked unresolved trade with a matching active rule and canonical action path (`step/rule[0]/action[0]`). Inject a broker reconciler and an order restoration factory (SchwabOrder.restore with fresh transport and ownership dependencies). No reservation or submission is repeated. The first update polls the restored order without evaluating conditions; after terminal resolution it applies the pinned failure policy and permits only an empty remainder or a final ADVANCE. Other interrupted sequences and missing broker IDs fail closed. Polling remains synchronous. CLI linked-order resume and live submission remain disabled; clean-boundary adoption resume is available. No automatic order discovery or retry of ambiguous writes.

### Adopt existing holdings (read-only broker mode)

Use `tradeplans strategy run plan.yaml --adopt-only --once` to create a durable instance and evaluate one update. Use `--adopt-only --resume INSTANCE_ID` to resume a clean rule boundary. This mode does not install an order factory. All order actions fail closed. ADOPT requires an explicit positive quantity, ONCE entry rule and SUSPEND failure policy. Account position references use account.positions.ALIAS.quantity or is_flat; positions.ALIAS refers to attributed holdings. Adoption supports long equities and single long standard equity options. The journal commits POSITION_ADOPTED and ownership in one transaction, checks claims across all instances, and refuses unresolved reservations. Broker reads check account quantities and conflicting working orders within the available order history (364 days, reject capped results). Manual activity remains an external race and aggregate holdings cannot establish lot attribution. Do not trade manually in instruments under management. No broker writes are enabled. No abandonment/release operation yet.

The adoption service uses account-bound GET requests, verifies exact declared symbols and signed quantities, rejects conflicting working orders (including child orders), and checks existing claims against available holdings. Its snapshot injects separate account and journal-owned quantities into the common evaluator. The current adapter parameter is named `simulated_positions` even when passed real journal-owned quantities; this is an implementation naming artifact, not synthetic ownership. No POST or DELETE transport is installed. A trade action suspends. Use an isolated database for testing because ownership claims persist and cannot yet be released through the CLI.


### Restricted live-close composition

`LiveCloseRuntime` in `execution/live.py` is the account-bound composition root for the first live slice. It extends the adoption service, creates `SchwabHTTPTransport(account_hash)`, and configures the existing `schwab_order_factory(transport=..., ownership=..., context=...)`. The CLI acquires SQLiteJournal before startup and holds it throughout the run. Startup supplies observations and the factory to StrategyRunner; the runtime receives the resulting runner reference. `build_order()` and the two-argument factory interface are unchanged.

~~~mermaid
sequenceDiagram
    participant CLI
    participant Startup
    participant Runner
    participant Runtime as LiveCloseRuntime
    participant Order as SchwabOrder
    participant DB as SQLiteJournal
    participant Broker as Schwab
    CLI->>Startup: start or resume with dependencies
    Startup->>Runtime: reconcile
    Startup->>Runner: construct and initialize
    CLI->>Runtime: bind runner
    Runner->>Runtime: fresh observations
    Runner->>Runner: select rule and active action
    Runner->>DB: RULE_INVOKED
    Runner->>Runtime: factory(instruction, journal)
    Runtime-->>Runner: concrete Order
    Runner->>Order: reserve
    Order->>Runtime: reconcile owned quantity
    Runtime->>Broker: account, orders and quotes GET
    Order->>DB: ACTION_RESERVED
    Runner->>Order: submit
    Order->>Broker: POST once
    Order->>DB: ORDER_LINKED
    loop until terminal
        Runner->>Order: get_status and record_status
        Order->>Broker: GET order
        Order->>DB: ORDER_OBSERVED and fill projection
    end
    Order->>DB: ACTION_RESOLVED
    Runner->>Runner: clear active_order
    Runner->>DB: optional STEP_ADVANCED; RULE_COMPLETED
~~~

The factory receives the pinned active action and obtains a fresh invocation UUID plus the canonical step/rule/action path from the runner. Construction performs no broker I/O. The ownership resolver rechecks account holdings, conflicting orders, and referenced quote freshness before reading the journal-owned quantity and authorizing reservation. A new reservation commits before POST. The runner retains the order pointer until terminal resolution; failures suspend rather than blindly retry. Diagnostic and simulation callers retain the legacy process_order(Action) compatibility path.

**Initial scope:** exactly one declared position, long equity or one BUY option leg with ratio 1. Live adoption requires quantity 1; live closing requires exactly one owned unit and a resolved close quantity of one (or omitted to close that unit). Only LIMIT GTC CLOSE with SUSPEND in a non-entry ONCE rule is allowed, with optional final ADVANCE. ADOPT, LOG and ADVANCE remain available outside close rules. No OPEN, BUY, SELL, CANCEL, MARKET, STOP, multileg or synthetic data/dashboard/JSONL mode. These are conservative rollout limits, not universal strategy language restrictions.

**Freshness:** live snapshots require the Schwab top-level realtime flag and quoteTime for bid/ask or tradeTime for close, in milliseconds, no older than 60 seconds and no more than two seconds in the future. No fallback to stale or delayed quotes. The pre-reservation check fetches a fresh snapshot without reevaluating the rule or repricing the immutable instruction. Account reads and POST are not atomic with other broker activity.

**Recovery:** `--submit --resume INSTANCE_ID` may reconstruct one linked close from the pinned action, original payload and order ID. The runtime excludes only that linked order from its conflicting-order scan; it defers comparing ownership to broker holdings until the outstanding execution evidence can be projected. The restored order skips reservation and POST. No other action except final ADVANCE may be replayed. Unlinked reservations and incomplete rules without pending orders refuse resume; durable suspension also refuses resume. A Ctrl+C interruption can preserve a linked order for recovery, but an ordinary polling exception can durably suspend it. A GTC order may keep working after local exit. Do not start another instance or manually resubmit to bypass recovery.

The account scan checks up to 364 days of history and rejects truncated responses, but cannot prove absence of older working orders or prevent concurrent manual trades. The implementation has not been exercised against the live Schwab API. Run the mock lifecycle tests with `uv run python -m unittest tests.test_live_close -v`. A full close is evidenced by broker executions and the zeroed local ownership projection, not the POST response.
