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


class Suggester:
    def __init__(self) -> None:
        self.memory = self._load_memory()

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
