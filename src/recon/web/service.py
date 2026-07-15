"""Suggestion service — owns the live Gate 1 memory and drives the two gates.

Holds one ``MerchantMemory`` for the process, loaded from disk at startup (or
built from the DB if no pickle exists yet). Wraps:

  * ``suggest`` — run the two-gate orchestrator over freshly-parsed rows.
  * ``learn``   — fold a human-confirmed category back into memory (online
                  learning) and persist, so the next similar row is auto-matched.

Persistence is a pickle on the durable volume; ``add`` + ``save`` after each
confirm is cheap at this scale (~42k keys).
"""

from __future__ import annotations

import pandas as pd

from recon.classify import Suggestion, suggest_batch
from recon.memory import MerchantMemory
from recon.web import config, db


def build_memory_from_db() -> MerchantMemory:
    """Rebuild the Gate 1 index from the confirmed transactions in the DB.

    The DB is the source of truth; ``memory.pkl`` is a derived cache. Incremental
    ``add`` on confirm keeps it live, but it's append-only — a *correction* to an
    already-confirmed row leaves the stale vote behind. A full rebuild from the
    confirmed rows reconciles those corrections. Confirmed = ``category_id`` set
    (seed history + human confirmations)."""
    rows = db.query(
        """SELECT account, clean_description, canonical_merchant, amount,
                  category_id, raw_description
           FROM transactions WHERE category_id IS NOT NULL"""
    )
    if not rows:
        return MerchantMemory()
    df = pd.DataFrame([dict(r) for r in rows])
    return MerchantMemory.build(df)


class Suggester:
    def __init__(self) -> None:
        self.memory = self._load_memory()

    def rebuild(self) -> int:
        """Recompute memory from the DB and persist. Returns the key count."""
        self.memory = build_memory_from_db()
        self.memory.save(config.MEMORY_PATH)
        return len(self.memory._dist)

    @staticmethod
    def _load_memory() -> MerchantMemory:
        if config.MEMORY_PATH.exists():
            return MerchantMemory.load(config.MEMORY_PATH)
        if config.PARQUET_PATH.exists():
            mem = MerchantMemory.build(pd.read_parquet(config.PARQUET_PATH))
            mem.save(config.MEMORY_PATH)
            return mem
        return MerchantMemory()   # empty; Gate 2 carries everything until data arrives

    def suggest(self, rows: list[dict]) -> dict[int, Suggestion]:
        """rows need: index, account, amount, raw_description, clean_description,
        canonical_merchant. Returns {index: Suggestion}."""
        return suggest_batch(rows, self.memory, db.categories())

    def learn(self, tx: dict, category_id: int) -> None:
        """Fold a confirmed transaction into memory and persist."""
        self.memory.add(
            tx["clean_description"],
            tx["canonical_merchant"],
            tx["account"],
            tx.get("amount"),
            category_id,
            raw_description=tx.get("raw_description"),
        )
        self.memory.save(config.MEMORY_PATH)

    def learn_many(self, rows: list[dict]) -> None:
        """Fold many confirmed transactions into memory with a single save.
        Each row must carry its confirmed ``category_id``."""
        for r in rows:
            self.memory.add(
                r["clean_description"], r["canonical_merchant"], r["account"],
                r.get("amount"), r["category_id"], raw_description=r.get("raw_description"),
            )
        if rows:
            self.memory.save(config.MEMORY_PATH)
