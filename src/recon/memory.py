"""Gate 1 — merchant memory.

Builds an index from the labelled corpus that maps a transaction to its dominant
historical category. Keys are tried most-specific first:

    (account, clean_description) -> (clean_description)
        -> (account, canonical_merchant) -> (canonical_merchant)

For each key we keep the full category *distribution* (not just the mode) so the
confidence is the dominant category's share. A transaction is auto-labelled only
when a key has enough support and a dominant-enough category. A light
recurring-payment check boosts confidence when the amount matches the historical
amount for that merchant+category (the fixed monthly bills).
"""

from __future__ import annotations

import pickle
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from statistics import median

import pandas as pd


@dataclass
class Match:
    category_id: int
    confidence: float          # dominant category share at the matched key
    support: int               # number of past samples behind the match
    level: str                 # which key matched (e.g. "account+description")
    recurring: bool            # amount matched a recurring historical amount
    examples: list[str]        # representative raw descriptions for the UI


# Key levels, most specific first. Each is (name, key-builder).
_LEVELS = [
    ("account+description", lambda row: ("ad", row["account"], row["clean_description"])),
    ("description",         lambda row: ("d", row["clean_description"])),
    ("account+merchant",    lambda row: ("am", row["account"], row["canonical_merchant"])),
    ("merchant",            lambda row: ("m", row["canonical_merchant"])),
]


class MerchantMemory:
    def __init__(self, min_support: int = 3, min_share: float = 0.8,
                 amount_tol: float = 0.02):
        self.min_support = min_support
        self.min_share = min_share          # dominant share needed to auto-label
        self.amount_tol = amount_tol        # +/- fraction for "recurring" amount
        self._dist: dict = defaultdict(Counter)        # key -> Counter(category_id)
        self._amounts: dict = defaultdict(lambda: defaultdict(list))  # key -> cat -> [amt]
        self._examples: dict = defaultdict(list)       # key -> [raw_description]

    # ------------------------------------------------------------------ build
    @classmethod
    def build(cls, df: pd.DataFrame, **kwargs) -> "MerchantMemory":
        mem = cls(**kwargs)
        for row in df.to_dict("records"):
            cat = int(row["category_id"])
            amt = row.get("amount")
            for _name, keyfn in _LEVELS:
                key = keyfn(row)
                # Skip keys whose text component is empty.
                if any(part == "" for part in key[1:]):
                    continue
                mem._dist[key][cat] += 1
                if amt is not None:
                    mem._amounts[key][cat].append(float(amt))
                if len(mem._examples[key]) < 3:
                    mem._examples[key].append(str(row["raw_description"]).strip())
        return mem

    # ----------------------------------------------------------------- lookup
    def lookup(self, clean_description: str, canonical_merchant: str,
               account: str, amount: float | None = None) -> Match | None:
        row = {
            "account": account,
            "clean_description": clean_description,
            "canonical_merchant": canonical_merchant,
        }
        for name, keyfn in _LEVELS:
            key = keyfn(row)
            if any(part == "" for part in key[1:]):
                continue
            dist = self._dist.get(key)
            if not dist:
                continue
            total = sum(dist.values())
            cat, count = dist.most_common(1)[0]
            share = count / total
            if total < self.min_support or share < self.min_share:
                continue
            recurring = self._is_recurring(key, cat, amount)
            confidence = min(1.0, share + 0.05) if recurring else share
            return Match(
                category_id=cat,
                confidence=round(confidence, 4),
                support=total,
                level=name,
                recurring=recurring,
                examples=self._examples.get(key, []),
            )
        return None

    def hint(self, clean_description: str, canonical_merchant: str,
             account: str, categories: dict[int, str] | None = None) -> str:
        """A short summary of sub-threshold past matches, for Gate 2 context.

        Returns the category distribution of the most specific matching key (even
        if it didn't meet the auto-label bar), e.g. "Food/PnP x4, Going away x1".
        Empty string when nothing matched.
        """
        row = {
            "account": account,
            "clean_description": clean_description,
            "canonical_merchant": canonical_merchant,
        }
        for _name, keyfn in _LEVELS:
            key = keyfn(row)
            if any(part == "" for part in key[1:]):
                continue
            dist = self._dist.get(key)
            if not dist:
                continue
            parts = []
            for cat, n in dist.most_common(3):
                label = categories.get(cat, str(cat)) if categories else str(cat)
                parts.append(f"{label} x{n}")
            return ", ".join(parts)
        return ""

    def _is_recurring(self, key, cat: int, amount: float | None) -> bool:
        if amount is None:
            return False
        amounts = self._amounts.get(key, {}).get(cat)
        if not amounts or len(amounts) < self.min_support:
            return False
        med = median(amounts)
        if med == 0:
            return False
        return abs(amount - med) <= abs(med) * self.amount_tol

    # ------------------------------------------------------------- online add
    def add(self, clean_description: str, canonical_merchant: str, account: str,
            amount: float | None, category_id: int,
            raw_description: str | None = None) -> None:
        """Fold a freshly confirmed transaction into the index (no full rebuild)."""
        row = {
            "account": account,
            "clean_description": clean_description,
            "canonical_merchant": canonical_merchant,
        }
        cat = int(category_id)
        for _name, keyfn in _LEVELS:
            key = keyfn(row)
            if any(part == "" for part in key[1:]):
                continue
            self._dist[key][cat] += 1
            if amount is not None:
                self._amounts[key][cat].append(float(amount))
            if raw_description and len(self._examples[key]) < 3:
                self._examples[key].append(raw_description.strip())

    # --------------------------------------------------------------- persist
    def save(self, path: str | Path) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "wb") as f:
            pickle.dump(
                {
                    "min_support": self.min_support,
                    "min_share": self.min_share,
                    "amount_tol": self.amount_tol,
                    "dist": {k: dict(v) for k, v in self._dist.items()},
                    "amounts": {k: dict(v) for k, v in self._amounts.items()},
                    "examples": dict(self._examples),
                },
                f,
            )

    @classmethod
    def load(cls, path: str | Path) -> "MerchantMemory":
        with open(path, "rb") as f:
            d = pickle.load(f)
        mem = cls(d["min_support"], d["min_share"], d["amount_tol"])
        for k, v in d["dist"].items():
            mem._dist[k] = Counter(v)
        for k, v in d["amounts"].items():
            mem._amounts[k] = defaultdict(list, v)
        for k, v in d["examples"].items():
            mem._examples[k] = v
        return mem


if __name__ == "__main__":
    # Build the Gate 1 index from the labelled corpus and persist it.
    #   python -m recon.memory [parquet] [out.pkl]
    import sys

    import pandas as pd

    parquet = sys.argv[1] if len(sys.argv) > 1 else "data/transactions.parquet"
    out = sys.argv[2] if len(sys.argv) > 2 else "data/memory.pkl"
    df = pd.read_parquet(parquet)
    mem = MerchantMemory.build(df)
    mem.save(out)
    print(f"Built memory from {len(df):,} rows over {len(mem._dist):,} keys -> {out}")
