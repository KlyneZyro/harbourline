CREATE TABLE IF NOT EXISTS clients (
    id            INTEGER PRIMARY KEY,
    name          TEXT NOT NULL,
    phone_e164    TEXT UNIQUE,
    email         TEXT,
    postcode      TEXT,
    sms_opt_out   INTEGER NOT NULL DEFAULT 0,
    last_autoreply_at TEXT,
    created_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);

CREATE TABLE IF NOT EXISTS sessions (
    id              INTEGER PRIMARY KEY,
    client_id       INTEGER NOT NULL REFERENCES clients(id),
    starts_at       TEXT NOT NULL,            -- UTC ISO-8601
    service         TEXT NOT NULL,
    practitioner    TEXT NOT NULL,
    price_cents     INTEGER NOT NULL,
    status          TEXT NOT NULL DEFAULT 'booked'
                    CHECK (status IN ('booked','confirmed','cancelled','reschedule_requested')),
    paid            INTEGER NOT NULL DEFAULT 0,
    confirm_sent_at TEXT
);

-- Every SMS and email, both directions. provider_id is unique so a redelivered
-- webhook can never create a second row.
CREATE TABLE IF NOT EXISTS messages (
    id          INTEGER PRIMARY KEY,
    client_id   INTEGER REFERENCES clients(id),
    channel     TEXT NOT NULL CHECK (channel IN ('sms','email')),
    direction   TEXT NOT NULL CHECK (direction IN ('in','out')),
    address     TEXT NOT NULL,                -- phone or email of the other party
    subject     TEXT,
    body        TEXT NOT NULL,
    intent      TEXT,                          -- parsed keyword for inbound SMS
    provider_id TEXT UNIQUE,
    status      TEXT NOT NULL DEFAULT 'sent',
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);

CREATE TABLE IF NOT EXISTS payments (
    id                INTEGER PRIMARY KEY,
    session_id        INTEGER NOT NULL REFERENCES sessions(id),
    checkout_id       TEXT UNIQUE NOT NULL,
    checkout_url      TEXT NOT NULL,
    amount_cents      INTEGER NOT NULL,
    currency          TEXT NOT NULL DEFAULT 'aud',
    status            TEXT NOT NULL DEFAULT 'open'
                      CHECK (status IN ('open','paid','failed','refunded','expired')),
    payment_intent_id TEXT,
    created_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);

CREATE TABLE IF NOT EXISTS shipments (
    id            INTEGER PRIMARY KEY,
    client_id     INTEGER NOT NULL REFERENCES clients(id),
    item          TEXT NOT NULL,
    to_postcode   TEXT NOT NULL,
    service_code  TEXT NOT NULL,
    postage_cents INTEGER NOT NULL,
    tracking_id   TEXT UNIQUE NOT NULL,
    status        TEXT NOT NULL DEFAULT 'Created',
    events_json   TEXT NOT NULL DEFAULT '[]',
    delivered_notified INTEGER NOT NULL DEFAULT 0,
    updated_at    TEXT
);

-- Webhook idempotency ledger: (provider, event id) seen once, ever.
CREATE TABLE IF NOT EXISTS webhook_events (
    provider     TEXT NOT NULL,
    event_id     TEXT NOT NULL,
    event_type   TEXT,
    verified     INTEGER NOT NULL,
    outcome      TEXT,
    received_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    PRIMARY KEY (provider, event_id)
);

-- Rejected / duplicate webhook attempts, for the activity feed.
CREATE TABLE IF NOT EXISTS activity (
    id         INTEGER PRIMARY KEY,
    provider   TEXT NOT NULL,
    kind       TEXT NOT NULL,
    detail     TEXT NOT NULL,
    ok         INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);

CREATE TABLE IF NOT EXISTS kv (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
