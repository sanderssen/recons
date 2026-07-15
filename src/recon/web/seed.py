"""Seed the database from the labelled spreadsheet history.

One-shot import that turns ``data/transactions.parquet`` (the 14-year hand-labelled
corpus) into the app's starting state:

  * ``categories``  — every category id/name seen, discretionary ones flagged.
  * ``accounts``    — every account code seen.
  * ``transactions``— every historical row, loaded *already confirmed* (they were
                      hand-categorised), deduped by ``dedup_hash``.

It also (re)builds and persists the Gate 1 ``MerchantMemory`` so the running app
starts with the full memory index. Safe to re-run: categories/accounts upsert and
transactions use INSERT OR IGNORE on the dedup hash.

    python -m recon.web.seed                 # uses configured paths
"""

from __future__ import annotations

import pandas as pd

from recon.classify import DISCRETIONARY_IDS
from recon.memory import MerchantMemory
from recon.web import config, db


def _seed_categories(frame: pd.DataFrame) -> int:
    # Authoritative name per id = most common non-null category_name.
    names: dict[int, str] = {}
    named = frame.dropna(subset=["category_name"])
    for cid, grp in named.groupby("category_id"):
        names[int(cid)] = str(grp["category_name"].mode().iloc[0])
    for cid in frame["category_id"].dropna().unique():
        cid = int(cid)
        names.setdefault(cid, f"Category {cid}")
    for cid, name in sorted(names.items()):
        db.execute(
            """INSERT INTO categories (id, name, is_discretionary) VALUES (?, ?, ?)
               ON CONFLICT(id) DO UPDATE SET name = excluded.name,
                                             is_discretionary = excluded.is_discretionary""",
            (cid, name, 1 if cid in DISCRETIONARY_IDS else 0),
        )
    return len(names)


def _seed_accounts(frame: pd.DataFrame) -> int:
    codes = sorted(frame["account"].dropna().unique())
    for code in codes:
        db.execute(
            "INSERT INTO accounts (code) VALUES (?) ON CONFLICT(code) DO NOTHING",
            (str(code),),
        )
    return len(codes)


def _seed_transactions(frame: pd.DataFrame) -> tuple[int, int]:
    inserted = skipped = 0
    for r in frame.to_dict("records"):
        date = pd.Timestamp(r["date"]).strftime("%Y-%m-%d")
        amount = None if pd.isna(r["amount"]) else float(r["amount"])
        balance = None if pd.isna(r.get("balance")) else float(r["balance"])
        clean = r["clean_description"]
        tx = {
            "account": str(r["account"]),
            "date": date,
            "raw_description": str(r["raw_description"]),
            "clean_description": clean,
            "canonical_merchant": r["canonical_merchant"],
            "amount": amount,
            "balance": balance,
            "suggested_category_id": int(r["category_id"]),
            "suggestion_source": "seed",
            "confidence": 1.0,
            "recurring": 0,
            "rationale": "imported from spreadsheet history",
            "category_id": int(r["category_id"]),       # already confirmed
            "confirmed_by": "import",
            "confirmed_at": date,
            "dedup_hash": db.dedup_hash(str(r["account"]), date, amount, clean),
            "source_batch": "seed",
        }
        if db.insert_transaction(tx) is not None:
            inserted += 1
        else:
            skipped += 1
    return inserted, skipped


def seed() -> None:
    if not config.PARQUET_PATH.exists():
        raise SystemExit(
            f"{config.PARQUET_PATH} not found — run `python -m recon.extract` first."
        )
    df = pd.read_parquet(config.PARQUET_PATH)
    db.init_db()

    ncat = _seed_categories(df)
    nacc = _seed_accounts(df)
    ins, skip = _seed_transactions(df)

    print(f"categories: {ncat}   accounts: {nacc}")
    print(f"transactions: inserted {ins:,}, skipped (dup) {skip:,}")

    mem = MerchantMemory.build(df)
    mem.save(config.MEMORY_PATH)
    print(f"memory: {len(mem._dist):,} keys -> {config.MEMORY_PATH}")


if __name__ == "__main__":
    seed()
