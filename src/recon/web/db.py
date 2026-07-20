"""Thin SQLite data-access layer.

Deliberately small and dependency-free: plain ``sqlite3`` with row factory and a
handful of query helpers. All SQL lives here, written in standard SQL so the day
this needs Postgres it's a driver swap, not a rewrite.

Connections are per-thread (FastAPI runs sync handlers in a threadpool), opened
lazily and reused. WAL mode + a busy timeout keep the review-and-confirm write
path happy under the app's light concurrency.
"""

from __future__ import annotations

import hashlib
import sqlite3
import threading
from pathlib import Path
from typing import Any, Iterable

from recon.web import config

_SCHEMA = Path(__file__).with_name("schema.sql")
_local = threading.local()


def _connect() -> sqlite3.Connection:
    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(config.DB_PATH, check_same_thread=False, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def conn() -> sqlite3.Connection:
    c = getattr(_local, "conn", None)
    if c is None:
        c = _local.conn = _connect()
    return c


def init_db() -> None:
    """Create tables if absent. Idempotent."""
    conn().executescript(_SCHEMA.read_text())
    conn().commit()


# --- small helpers ---------------------------------------------------------
def query(sql: str, params: Iterable[Any] = ()) -> list[sqlite3.Row]:
    return conn().execute(sql, tuple(params)).fetchall()


def query_one(sql: str, params: Iterable[Any] = ()) -> sqlite3.Row | None:
    return conn().execute(sql, tuple(params)).fetchone()


def execute(sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor:
    cur = conn().execute(sql, tuple(params))
    conn().commit()
    return cur


def dedup_hash(account: str, date: str, amount: float | None, clean_description: str) -> str:
    """Stable identity for a transaction. ``amount`` normalised to 2dp so float
    noise doesn't defeat dedup. ``date`` is the ISO date (YYYY-MM-DD)."""
    amt = f"{float(amount):.2f}" if amount is not None else ""
    raw = f"{account}|{date[:10]}|{amt}|{clean_description}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


# --- reference data --------------------------------------------------------
def categories() -> dict[int, str]:
    return {r["id"]: r["name"] for r in query("SELECT id, name FROM categories ORDER BY id")}


def category_rows() -> list[sqlite3.Row]:
    return query("SELECT id, name, is_discretionary FROM categories ORDER BY id")


def discretionary_ids() -> set[int]:
    return {r["id"] for r in query("SELECT id FROM categories WHERE is_discretionary = 1")}


def accounts() -> list[str]:
    return [r["code"] for r in query("SELECT code FROM accounts ORDER BY code")]


def budgets() -> dict[int, float]:
    return {r["category_id"]: r["monthly_budget"]
            for r in query("SELECT category_id, monthly_budget FROM budgets")}


def set_budget(category_id: int, monthly_budget: float) -> None:
    execute(
        """INSERT INTO budgets (category_id, monthly_budget) VALUES (?, ?)
           ON CONFLICT(category_id) DO UPDATE SET monthly_budget = excluded.monthly_budget""",
        (category_id, monthly_budget),
    )


# --- transactions ----------------------------------------------------------
def insert_transaction(tx: dict) -> int | None:
    """Insert one transaction. Returns the new id, or None if it's a duplicate
    (``dedup_hash`` already present). Caller supplies dedup_hash via this module."""
    cur = conn().execute(
        """INSERT OR IGNORE INTO transactions
           (account, date, raw_description, clean_description, canonical_merchant,
            amount, balance, suggested_category_id, suggestion_source, confidence,
            recurring, rationale, category_id, confirmed_by, confirmed_at,
            dedup_hash, source_batch)
           VALUES (:account, :date, :raw_description, :clean_description,
                   :canonical_merchant, :amount, :balance, :suggested_category_id,
                   :suggestion_source, :confidence, :recurring, :rationale,
                   :category_id, :confirmed_by, :confirmed_at, :dedup_hash, :source_batch)""",
        tx,
    )
    conn().commit()
    return cur.lastrowid if cur.rowcount else None


def confirm(tx_id: int, category_id: int, user: str) -> sqlite3.Row | None:
    """Confirm/override a transaction's category. Returns the updated row."""
    conn().execute(
        """UPDATE transactions
           SET category_id = ?, confirmed_by = ?, confirmed_at = datetime('now')
           WHERE id = ?""",
        (category_id, user, tx_id),
    )
    conn().commit()
    return query_one("SELECT * FROM transactions WHERE id = ?", (tx_id,))


def confirm_bulk(ids: list[int], mode: str, category_id: int | None,
                 user: str) -> list[sqlite3.Row]:
    """Confirm many transactions at once. mode='as_suggested' copies each row's
    suggested_category_id (skipping rows with no suggestion); mode='set_category'
    sets them all to ``category_id``. Returns the rows actually confirmed (for
    memory learning)."""
    if not ids:
        return []
    ph = ",".join("?" * len(ids))
    if mode == "set_category":
        if category_id is None:
            return []
        conn().execute(
            f"""UPDATE transactions
                SET category_id = ?, confirmed_by = ?, confirmed_at = datetime('now')
                WHERE id IN ({ph})""",
            (category_id, user, *ids),
        )
    else:  # as_suggested
        conn().execute(
            f"""UPDATE transactions
                SET category_id = suggested_category_id, confirmed_by = ?,
                    confirmed_at = datetime('now')
                WHERE id IN ({ph}) AND suggested_category_id IS NOT NULL""",
            (user, *ids),
        )
    conn().commit()
    return query(
        f"SELECT * FROM transactions WHERE id IN ({ph}) AND category_id IS NOT NULL", ids
    )


# Sortable columns on the Review page. Same allowlist discipline as SORT_COLUMNS;
# "suggestion" sorts by the suggested category name (groups like suggestions together).
REVIEW_SORT_COLUMNS = {
    "date": "t.date",
    "account": "t.account",
    "description": "t.raw_description",
    "amount": "t.amount",
    "suggestion": "c.name",
}
# Default (no column chosen): most-uncertain-first for active learning —
# gate2 before gate1, then lowest confidence, then newest.
_REVIEW_DEFAULT_ORDER = ("ORDER BY (t.suggestion_source = 'gate2') DESC, "
                         "COALESCE(t.confidence, 0) ASC, t.date DESC")


def review_queue(limit: int = 50, offset: int = 0,
                 sort: str = "", direction: str = "asc") -> list[sqlite3.Row]:
    """Unconfirmed transactions. Default order is most-uncertain-first; passing a
    column from REVIEW_SORT_COLUMNS overrides it with that column asc/desc."""
    if sort in REVIEW_SORT_COLUMNS:
        dir_sql = "ASC" if str(direction).lower() == "asc" else "DESC"
        order = f"ORDER BY {REVIEW_SORT_COLUMNS[sort]} {dir_sql}, t.id DESC"
    else:
        order = _REVIEW_DEFAULT_ORDER
    return query(
        f"""SELECT t.*, c.name AS suggested_name
           FROM transactions t
           LEFT JOIN categories c ON c.id = t.suggested_category_id
           WHERE t.category_id IS NULL
           {order}
           LIMIT ? OFFSET ?""",
        (limit, offset),
    )


def queue_count() -> int:
    return query_one("SELECT COUNT(*) AS n FROM transactions WHERE category_id IS NULL")["n"]


# --- transactions search (Transactions page + monthly drill-down) ----------
def _search_where(f: dict) -> tuple[str, list]:
    """Build a parameterised WHERE clause from filter dict. Empty/absent keys are
    ignored. Keys: q, account, category_id, month, date_from, date_to, status, source."""
    clauses: list[str] = []
    params: list = []
    if f.get("q"):
        clauses.append("(t.raw_description LIKE ? OR t.clean_description LIKE ?)")
        params += [f"%{f['q']}%", f"%{f['q']}%"]
    if f.get("account"):
        clauses.append("t.account = ?"); params.append(f["account"])
    if f.get("category_id"):
        clauses.append("t.category_id = ?"); params.append(int(f["category_id"]))
    if f.get("month"):
        clauses.append("substr(t.date, 1, 7) = ?"); params.append(f["month"])
    if f.get("date_from"):
        clauses.append("t.date >= ?"); params.append(f["date_from"])
    if f.get("date_to"):
        clauses.append("t.date <= ?"); params.append(f["date_to"])
    if f.get("source"):
        clauses.append("t.suggestion_source = ?"); params.append(f["source"])
    status = f.get("status")
    if status == "pending":
        clauses.append("t.category_id IS NULL")
    elif status == "confirmed":
        clauses.append("t.category_id IS NOT NULL")
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    return where, params


# Sortable columns on the Transactions page. Maps a UI sort key to a safe SQL
# expression — never interpolate a user-supplied column name directly.
SORT_COLUMNS = {
    "date": "t.date",
    "account": "t.account",
    "description": "t.raw_description",
    "amount": "t.amount",
    "status": "(t.category_id IS NULL)",   # 0 = confirmed, 1 = pending
    "category": "cc.name",
}
DEFAULT_SORT = ("date", "desc")


def _order_by(sort: str, direction: str) -> str:
    """Validated ORDER BY clause: allowlisted column + asc/desc, stable id tiebreak."""
    col = SORT_COLUMNS.get(sort, SORT_COLUMNS[DEFAULT_SORT[0]])
    dir_sql = "ASC" if str(direction).lower() == "asc" else "DESC"
    return f"ORDER BY {col} {dir_sql}, t.id DESC"


def search_transactions(f: dict, sort: str = "date", direction: str = "desc",
                        limit: int = 100, offset: int = 0) -> list[sqlite3.Row]:
    where, params = _search_where(f)
    return query(
        f"""SELECT t.*, cs.name AS suggested_name, cc.name AS confirmed_name
            FROM transactions t
            LEFT JOIN categories cs ON cs.id = t.suggested_category_id
            LEFT JOIN categories cc ON cc.id = t.category_id
            {where}
            {_order_by(sort, direction)}
            LIMIT ? OFFSET ?""",
        params + [limit, offset],
    )


def count_transactions(f: dict) -> int:
    where, params = _search_where(f)
    return query_one(f"SELECT COUNT(*) AS n FROM transactions t {where}", params)["n"]


def transaction_months() -> list[str]:
    """Distinct YYYY-MM present across all transactions, most recent first —
    populates the Transactions page month filter."""
    return [r["ym"] for r in query(
        "SELECT DISTINCT substr(date, 1, 7) AS ym FROM transactions ORDER BY ym DESC")]


# --- recon / transfer reconciliation ---------------------------------------
# Category 25 ("Recon / Transfer") neutralises transfers between accounts: every
# leg should have an opposite-sign, equal-magnitude partner. See recon_match.py.
RECON_CATEGORY_ID = 25


def recon_rows() -> list[sqlite3.Row]:
    """All confirmed Recon/Transfer transactions, for pairing across the full
    history (partners can straddle a month boundary)."""
    return query(
        """SELECT id, date, account, amount, raw_description
           FROM transactions
           WHERE category_id = ?
           ORDER BY date, id""",
        (RECON_CATEGORY_ID,),
    )


def recon_months() -> list[str]:
    """Distinct YYYY-MM present in Recon/Transfer, oldest first."""
    return [r["ym"] for r in query(
        """SELECT DISTINCT substr(date, 1, 7) AS ym
           FROM transactions WHERE category_id = ? ORDER BY ym""",
        (RECON_CATEGORY_ID,),
    )]


def recon_candidates(amount: float, date_from: str, date_to: str) -> list[sqlite3.Row]:
    """Possible missing partners for a lonely Recon leg: transactions NOT already
    in Recon/Transfer whose amount is the exact opposite magnitude (≈ -amount) and
    whose date falls within the window. Includes pending rows (category_id NULL)."""
    return query(
        """SELECT t.id, t.date, t.account, t.amount, t.raw_description,
                  t.category_id, cc.name AS category_name, t.suggestion_source
           FROM transactions t
           LEFT JOIN categories cc ON cc.id = t.category_id
           WHERE (t.category_id IS NULL OR t.category_id != ?)
             AND ABS(t.amount + ?) < 0.005
             AND substr(t.date, 1, 10) BETWEEN ? AND ?
           ORDER BY t.date, t.id""",
        (RECON_CATEGORY_ID, amount, date_from, date_to),
    )


def monthly_pivot() -> tuple[list[str], list[dict]]:
    """Category × month spend of confirmed transactions.

    Returns (months, rows) where months is the sorted list of YYYY-MM present and
    each row is {category_id, category, total, by_month: {YYYY-MM: sum}}.
    """
    raw = query(
        """SELECT substr(t.date, 1, 7) AS ym,
                  t.category_id AS cid,
                  c.name AS cname,
                  SUM(t.amount) AS total
           FROM transactions t
           JOIN categories c ON c.id = t.category_id
           WHERE t.category_id IS NOT NULL
           GROUP BY ym, t.category_id
           ORDER BY t.category_id, ym"""
    )
    months = sorted({r["ym"] for r in raw})
    by_cat: dict[int, dict] = {}
    for r in raw:
        row = by_cat.setdefault(
            r["cid"], {"category_id": r["cid"], "category": r["cname"], "total": 0.0, "by_month": {}}
        )
        row["by_month"][r["ym"]] = r["total"]
        row["total"] += r["total"] or 0.0
    rows = sorted(by_cat.values(), key=lambda x: x["category_id"])
    return months, rows


def stats() -> dict:
    total = query_one("SELECT COUNT(*) AS n FROM transactions")["n"]
    confirmed = query_one(
        "SELECT COUNT(*) AS n FROM transactions WHERE category_id IS NOT NULL"
    )["n"]
    return {"total": total, "confirmed": confirmed, "pending": total - confirmed}
