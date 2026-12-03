-- Current schema, version 2. Keep synchronized with migrations.
CREATE TABLE positions (
    id TEXT PRIMARY KEY,
    instrument_key TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_seen TEXT
);
CREATE UNIQUE INDEX active_instrument
    ON positions(instrument_key) WHERE active=1;
CREATE TABLE pending_orders (
    id TEXT PRIMARY KEY,
    instrument_key TEXT NOT NULL,
    schwab_location TEXT,
    state TEXT NOT NULL DEFAULT 'submitted_unknown',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Durable strategy execution, separate from the account position cache.
CREATE TABLE strategy_instance (
    instance_id TEXT PRIMARY KEY,
    definition_hash TEXT NOT NULL,
    account_key TEXT NOT NULL,
    active_step_key TEXT NOT NULL,
    suspended INTEGER NOT NULL DEFAULT 0 CHECK(suspended IN (0,1))
);
CREATE TABLE strategy_event (
    instance_id TEXT NOT NULL REFERENCES strategy_instance(instance_id),
    sequence INTEGER NOT NULL CHECK(sequence > 0),
    kind TEXT NOT NULL,
    step_key TEXT,
    action_path TEXT,
    invocation_id TEXT,
    occurred_at TEXT NOT NULL,
    data_json TEXT NOT NULL,
    PRIMARY KEY(instance_id, sequence)
);
CREATE TABLE action_invocation (
    instance_id TEXT NOT NULL REFERENCES strategy_instance(instance_id),
    invocation_id TEXT NOT NULL,
    step_key TEXT NOT NULL,
    action_path TEXT NOT NULL,
    action TEXT NOT NULL,
    target TEXT NOT NULL,
    payload_json TEXT,
    order_id INTEGER,
    resolved INTEGER NOT NULL DEFAULT 0 CHECK(resolved IN (0,1)),
    PRIMARY KEY(instance_id, invocation_id)
);
CREATE UNIQUE INDEX one_unresolved_invocation
    ON action_invocation(instance_id) WHERE resolved=0;
CREATE TABLE broker_order_link (
    account_key TEXT NOT NULL,
    order_id INTEGER NOT NULL CHECK(order_id > 0),
    instance_id TEXT NOT NULL,
    invocation_id TEXT NOT NULL,
    PRIMARY KEY(account_key, order_id),
    UNIQUE(instance_id, invocation_id),
    FOREIGN KEY(instance_id, invocation_id)
        REFERENCES action_invocation(instance_id, invocation_id)
);
CREATE TABLE strategy_owned_leg (
    instance_id TEXT NOT NULL REFERENCES strategy_instance(instance_id),
    target TEXT NOT NULL,
    asset_type TEXT NOT NULL,
    symbol TEXT NOT NULL,
    quantity INTEGER NOT NULL,
    PRIMARY KEY(instance_id, target, asset_type, symbol)
);
CREATE TABLE broker_fill_projection (
    account_key TEXT NOT NULL,
    order_id INTEGER NOT NULL,
    leg_index INTEGER NOT NULL,
    filled_quantity INTEGER NOT NULL CHECK(filled_quantity >= 0),
    PRIMARY KEY(account_key, order_id, leg_index),
    FOREIGN KEY(account_key, order_id)
        REFERENCES broker_order_link(account_key, order_id)
);
