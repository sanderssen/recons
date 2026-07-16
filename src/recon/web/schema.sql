-- Recon schema (SQLite). Standard SQL kept portable to Postgres:
-- no SQLite-only types, autoincrement via INTEGER PRIMARY KEY, ISO-8601 text dates.

CREATE TABLE IF NOT EXISTS accounts (
    code  TEXT PRIMARY KEY,           -- e.g. "SCC", "WWC"
    name  TEXT                         -- friendly label, optional
);

CREATE TABLE IF NOT EXISTS categories (
    id              INTEGER PRIMARY KEY,   -- matches the recon's category index
    name            TEXT NOT NULL,
    is_discretionary INTEGER NOT NULL DEFAULT 0   -- 1 = human-judgement bucket
);

CREATE TABLE IF NOT EXISTS transactions (
    id                   INTEGER PRIMARY KEY,
    account              TEXT NOT NULL REFERENCES accounts(code),
    date                 TEXT NOT NULL,          -- ISO-8601 (YYYY-MM-DD)
    raw_description      TEXT NOT NULL,
    clean_description    TEXT NOT NULL,
    canonical_merchant   TEXT NOT NULL,
    amount               REAL,
    balance              REAL,

    -- suggestion (what a gate proposed)
    suggested_category_id INTEGER REFERENCES categories(id),
    suggestion_source     TEXT,                  -- 'gate1' | 'gate2' | 'seed'
    confidence            REAL,
    recurring             INTEGER NOT NULL DEFAULT 0,
    rationale             TEXT,

    -- confirmation (what a human decided); NULL until reviewed
    category_id          INTEGER REFERENCES categories(id),
    confirmed_by         TEXT,
    confirmed_at         TEXT,

    dedup_hash           TEXT NOT NULL UNIQUE,    -- sha1(account|date|amount|clean_desc)
    source_batch         TEXT,                    -- upload/import provenance
    created_at           TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Per-category monthly budget (seeded from the xlsm Monthly tab col D; editable).
-- Stored signed like amounts (negative = expense budget).
CREATE TABLE IF NOT EXISTS budgets (
    category_id     INTEGER PRIMARY KEY REFERENCES categories(id),
    monthly_budget  REAL NOT NULL
);

-- Review queue scans unconfirmed rows, ordered by uncertainty.
CREATE INDEX IF NOT EXISTS ix_tx_unconfirmed ON transactions(category_id, confidence);
-- Monthly pivot groups confirmed rows by date.
CREATE INDEX IF NOT EXISTS ix_tx_confirmed ON transactions(category_id, date);
-- Transactions page filters by account and date range.
CREATE INDEX IF NOT EXISTS ix_tx_account_date ON transactions(account, date);
CREATE INDEX IF NOT EXISTS ix_tx_date ON transactions(date);
