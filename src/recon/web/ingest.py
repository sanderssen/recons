"""CSV ingest: parse → clean → dedup → suggest → queue.

A *format-adaptive* parser rather than per-bank profiles: it sniffs the delimiter,
locates the real header row (skipping any ``ACCOUNT TRANSACTION HISTORY`` / Name /
Account / Balance preamble), and maps fuzzy column names to
(date, description, amount, balance), handling either a single signed ``amount`` or
split ``debit``/``credit`` columns and a range of date formats. This covers the
sampled accounts as-is — FNB exports (BHL/JCA/JCC: preamble, ``YYYY/MM/DD``,
Description-last) and the WWC card (``YYYYMMDD``, Description-second). A bank whose
export defeats the heuristics would need an explicit profile hook here.

Rows that already exist (same ``dedup_hash``) are silently skipped, so re-uploading
an overlapping statement is safe.
"""

from __future__ import annotations

import csv
import io
from datetime import datetime

from recon.clean import canonical_merchant, clean_description
from recon.web import db
from recon.web.service import Suggester

# Fuzzy header matching: first column whose name contains one of these tokens.
_DATE_KEYS = ("date", "posting", "transaction date")
_DESC_KEYS = ("description", "narrative", "details", "reference", "memo")
_AMOUNT_KEYS = ("amount", "value")
_DEBIT_KEYS = ("debit", "withdrawal", "money out", "paid out")
_CREDIT_KEYS = ("credit", "deposit", "money in", "paid in")
_BALANCE_KEYS = ("balance",)

_DATE_FORMATS = (
    "%Y-%m-%d", "%Y/%m/%d", "%d/%m/%Y", "%d-%m-%Y", "%d %b %Y", "%d %B %Y",
    "%m/%d/%Y", "%d/%m/%y", "%d-%b-%Y", "%Y%m%d",
)


def _find_col(header: list[str], keys: tuple[str, ...]) -> int | None:
    low = [h.strip().lower() for h in header]
    for i, h in enumerate(low):
        if any(k in h for k in keys):
            return i
    return None


def _to_amount(s: str) -> float | None:
    s = (s or "").strip().replace(",", "").replace("R", "").replace(" ", "")
    if not s:
        return None
    neg = s.startswith("(") and s.endswith(")")
    s = s.strip("()")
    try:
        v = float(s)
        return -v if neg else v
    except ValueError:
        return None


def _to_date(s: str) -> str | None:
    s = (s or "").strip()
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def _find_header(rows: list[list[str]]) -> int:
    """Index of the real header row. Some banks (e.g. Standard Bank exports) prefix
    the file with an ``ACCOUNT TRANSACTION HISTORY`` / Name / Account / Balance
    preamble, so the header isn't always row 0. The header is the first row that has
    a date column AND a description or amount column."""
    for i, row in enumerate(rows[:25]):
        has_date = _find_col(row, _DATE_KEYS) is not None
        has_item = any(_find_col(row, k) is not None
                       for k in (_DESC_KEYS, _AMOUNT_KEYS, _DEBIT_KEYS, _CREDIT_KEYS))
        if has_date and has_item:
            return i
    raise ValueError("could not find a header row with date + amount/description columns")


def parse_csv(content: str) -> list[dict]:
    """Parse raw CSV text to normalised rows: date, raw_description, amount, balance.
    Unparseable rows (no date or no amount) are dropped."""
    sample = content[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    reader = list(csv.reader(io.StringIO(content), dialect))
    if not reader:
        return []

    hdr = _find_header(reader)
    header = reader[hdr]
    reader = reader[hdr + 1:]
    di = _find_col(header, _DATE_KEYS)
    ni = _find_col(header, _DESC_KEYS)
    ai = _find_col(header, _AMOUNT_KEYS)
    debi = _find_col(header, _DEBIT_KEYS)
    credi = _find_col(header, _CREDIT_KEYS)
    bi = _find_col(header, _BALANCE_KEYS)
    if di is None or (ni is None and ai is None):
        raise ValueError("could not find date/description columns in the CSV header")

    rows: list[dict] = []
    for rec in reader:
        if len(rec) <= max(x for x in (di, ni, ai, debi, credi, bi) if x is not None):
            continue
        date = _to_date(rec[di])
        if date is None:
            continue
        if ai is not None:
            amount = _to_amount(rec[ai])
        else:
            debit = _to_amount(rec[debi]) if debi is not None else None
            credit = _to_amount(rec[credi]) if credi is not None else None
            amount = (credit or 0.0) - abs(debit) if (debit or credit) is not None else None
        if amount is None:
            continue
        rows.append({
            "date": date,
            "raw_description": rec[ni].strip() if ni is not None else "",
            "amount": amount,
            "balance": _to_amount(rec[bi]) if bi is not None else None,
        })
    return rows


def ingest(content: str, account: str, batch: str, suggester: Suggester) -> dict:
    """Full pipeline for one uploaded file. Returns a summary dict."""
    parsed = parse_csv(content)

    # Clean + dedup against what's already stored.
    staged: list[dict] = []
    duplicates = 0
    for r in parsed:
        clean = clean_description(r["raw_description"])
        h = db.dedup_hash(account, r["date"], r["amount"], clean)
        if db.query_one("SELECT 1 FROM transactions WHERE dedup_hash = ?", (h,)):
            duplicates += 1
            continue
        staged.append({
            "index": len(staged),
            "account": account,
            "date": r["date"],
            "raw_description": r["raw_description"],
            "clean_description": clean,
            "canonical_merchant": canonical_merchant(r["raw_description"]),
            "amount": r["amount"],
            "balance": r["balance"],
            "dedup_hash": h,
        })

    # Suggest a category for each new row, then insert as unconfirmed.
    suggestions = suggester.suggest(staged) if staged else {}
    inserted = 0
    for row in staged:
        s = suggestions.get(row["index"])
        tx = {
            "account": account,
            "date": row["date"],
            "raw_description": row["raw_description"],
            "clean_description": row["clean_description"],
            "canonical_merchant": row["canonical_merchant"],
            "amount": row["amount"],
            "balance": row["balance"],
            "suggested_category_id": s.category_id if s else None,
            "suggestion_source": s.source if s else None,
            "confidence": s.confidence if s else None,
            "recurring": 0,
            "rationale": s.rationale if s else None,
            "category_id": None,
            "confirmed_by": None,
            "confirmed_at": None,
            "dedup_hash": row["dedup_hash"],
            "source_batch": batch,
        }
        if db.insert_transaction(tx) is not None:
            inserted += 1
        else:
            duplicates += 1

    return {"parsed": len(parsed), "inserted": inserted, "duplicates": duplicates}
