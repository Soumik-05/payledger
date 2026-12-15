-- PayLedger initial schema.
-- All money is stored as BIGINT in the smallest currency unit (paise). Never floats.

-- 1. Raw webhook events: the append-only source of truth for what the gateway told us.
CREATE TABLE webhook_events (
    id                  BIGSERIAL PRIMARY KEY,
    event_id            TEXT        NOT NULL UNIQUE,          -- gateway's id: the idempotency key
    event_type          TEXT        NOT NULL,
    payment_id          TEXT        NOT NULL,
    payload             JSONB       NOT NULL,
    gateway_created_at  TIMESTAMPTZ NOT NULL,
    received_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX webhook_events_payment_idx ON webhook_events (payment_id);

-- 2. Transactional outbox: written in the same transaction as the event, drained by workers.
CREATE TABLE outbox (
    id                BIGSERIAL PRIMARY KEY,
    webhook_event_id  BIGINT      NOT NULL UNIQUE REFERENCES webhook_events (id),
    status            TEXT        NOT NULL DEFAULT 'pending'
                                  CHECK (status IN ('pending', 'done', 'dead')),
    attempts          INT         NOT NULL DEFAULT 0,
    next_attempt_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_error        TEXT,
    outcome           TEXT,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- Partial index: workers only ever scan pending rows.
CREATE INDEX outbox_ready_idx ON outbox (next_attempt_at, id) WHERE status = 'pending';
CREATE INDEX outbox_dead_idx  ON outbox (id) WHERE status = 'dead';

-- 3. Payments: current state, one row per payment, guarded by a state machine in code.
CREATE TABLE payments (
    payment_id       TEXT        PRIMARY KEY,
    status           TEXT        NOT NULL CHECK (status IN
                        ('created', 'authorized', 'captured', 'partially_refunded', 'refunded', 'failed')),
    amount           BIGINT      NOT NULL CHECK (amount > 0),
    currency         CHAR(3)     NOT NULL,
    captured_amount  BIGINT      NOT NULL DEFAULT 0 CHECK (captured_amount >= 0),
    refunded_amount  BIGINT      NOT NULL DEFAULT 0 CHECK (refunded_amount >= 0),
    fee              BIGINT      NOT NULL DEFAULT 0 CHECK (fee >= 0),
    last_event_at    TIMESTAMPTZ,
    version          INT         NOT NULL DEFAULT 0,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT refund_not_more_than_captured CHECK (refunded_amount <= captured_amount),
    CONSTRAINT captured_not_more_than_amount CHECK (captured_amount <= amount)
);

-- 4. Double-entry ledger (merchant's books).
CREATE TABLE accounts (
    code         TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    type         TEXT NOT NULL CHECK (type IN ('asset', 'liability', 'revenue', 'contra_revenue', 'expense')),
    normal_side  TEXT NOT NULL CHECK (normal_side IN ('debit', 'credit'))
);

INSERT INTO accounts (code, name, type, normal_side) VALUES
    ('gateway_receivable', 'Money the gateway owes us',        'asset',          'debit'),
    ('bank',               'Bank account',                     'asset',          'debit'),
    ('sales_revenue',      'Sales revenue',                    'revenue',        'credit'),
    ('sales_refunds',      'Refunds given to customers',       'contra_revenue', 'debit'),
    ('gateway_fees',       'Payment gateway fees',             'expense',        'debit');

CREATE TABLE journal_entries (
    id               BIGSERIAL PRIMARY KEY,
    idempotency_key  TEXT        NOT NULL UNIQUE,   -- e.g. capture:<payment_id>, refund:<refund_id>
    payment_id       TEXT,
    description      TEXT        NOT NULL,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX journal_entries_payment_idx ON journal_entries (payment_id);

CREATE TABLE journal_lines (
    id            BIGSERIAL PRIMARY KEY,
    entry_id      BIGINT NOT NULL REFERENCES journal_entries (id),
    account_code  TEXT   NOT NULL REFERENCES accounts (code),
    direction     TEXT   NOT NULL CHECK (direction IN ('debit', 'credit')),
    amount        BIGINT NOT NULL CHECK (amount > 0)
);
CREATE INDEX journal_lines_entry_idx   ON journal_lines (entry_id);
CREATE INDEX journal_lines_account_idx ON journal_lines (account_code);

-- The database itself refuses unbalanced entries. Lines for one entry must be inserted
-- in a single INSERT statement; this statement-level trigger checks every entry touched.
CREATE FUNCTION assert_entries_balanced() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    bad RECORD;
BEGIN
    SELECT n.entry_id,
           SUM(CASE WHEN l.direction = 'debit'  THEN l.amount ELSE 0 END) AS debits,
           SUM(CASE WHEN l.direction = 'credit' THEN l.amount ELSE 0 END) AS credits,
           COUNT(*) AS line_count
      INTO bad
      FROM (SELECT DISTINCT entry_id FROM new_lines) n
      JOIN journal_lines l ON l.entry_id = n.entry_id
     GROUP BY n.entry_id
    HAVING SUM(CASE WHEN l.direction = 'debit' THEN l.amount ELSE -l.amount END) <> 0
        OR COUNT(*) < 2
     LIMIT 1;

    IF FOUND THEN
        RAISE EXCEPTION 'Unbalanced journal entry %: debits=% credits=% lines=%',
            bad.entry_id, bad.debits, bad.credits, bad.line_count
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END;
$$;

CREATE TRIGGER journal_lines_balanced
    AFTER INSERT ON journal_lines
    REFERENCING NEW TABLE AS new_lines
    FOR EACH STATEMENT EXECUTE FUNCTION assert_entries_balanced();

-- The ledger is append-only: corrections are new entries, never edits.
CREATE FUNCTION forbid_ledger_mutation() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'Ledger tables are append-only (% on %)', TG_OP, TG_TABLE_NAME
        USING ERRCODE = 'insufficient_privilege';
END;
$$;

CREATE TRIGGER journal_entries_append_only
    BEFORE UPDATE OR DELETE ON journal_entries
    FOR EACH ROW EXECUTE FUNCTION forbid_ledger_mutation();

CREATE TRIGGER journal_lines_append_only
    BEFORE UPDATE OR DELETE ON journal_lines
    FOR EACH ROW EXECUTE FUNCTION forbid_ledger_mutation();
