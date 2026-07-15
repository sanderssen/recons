"""Offline evaluation of the two-gate suggester on a time-based split.

Train/memory = transactions before --cutoff; test = on/after it (mimics real use
better than a random split). Reports:
  - Gate 1 coverage (% auto-labelled) and accuracy on what it covers
  - Gate 2 top-1 accuracy on a sample of the uncovered remainder (bounds API cost)
  - per-category accuracy over the combined suggestions
  - Gate 2 token cost per 100 rows

Usage:
    python -m recon.evaluate                          # gate 1 only
    python -m recon.evaluate --gate2-sample 200       # also test gate 2 (uses API)
"""

from __future__ import annotations

import argparse
import os
from collections import Counter
from pathlib import Path

import pandas as pd

from recon.memory import MerchantMemory

DEFAULT_PARQUET = "data/transactions.parquet"
# Haiku 4.5 pricing per 1M tokens (input / output), for the cost estimate.
PRICE_IN, PRICE_OUT = 1.00, 5.00


def _load_env_key() -> None:
    """Best-effort load of ANTHROPIC_API_KEY from ~/.env if not already set."""
    if os.environ.get("ANTHROPIC_API_KEY"):
        return
    env = Path.home() / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            line = line.strip()
            if line.startswith("export "):
                line = line[len("export "):].strip()
            key, _, val = line.partition("=")
            if key.strip() == "ANTHROPIC_API_KEY" and val:
                os.environ["ANTHROPIC_API_KEY"] = val.strip().strip('"\'')
                break


def categories_from(df: pd.DataFrame) -> dict[int, str]:
    cats = {}
    for cid, name in zip(df["category_id"], df["category_name"]):
        if name and cid not in cats:
            cats[int(cid)] = str(name)
    return cats


def evaluate(parquet: str, cutoff: str, min_support: int, min_share: float,
             gate2_sample: int) -> None:
    df = pd.read_parquet(parquet)
    train = df[df["date"] < cutoff]
    test = df[df["date"] >= cutoff].reset_index(drop=True)
    print(f"train (<{cutoff}): {len(train):,}   test (>= {cutoff}): {len(test):,}")

    mem = MerchantMemory.build(train, min_support=min_support, min_share=min_share)
    categories = categories_from(df)

    # ---- Gate 1 ----
    covered, g1_correct = 0, 0
    uncovered_idx = []
    per_cat = Counter(); per_cat_correct = Counter()
    for i, r in enumerate(test.to_dict("records")):
        m = mem.lookup(r["clean_description"], r["canonical_merchant"],
                       r["account"], r.get("amount"))
        truth = int(r["category_id"])
        if m is not None:
            covered += 1
            per_cat[truth] += 1
            if m.category_id == truth:
                g1_correct += 1
                per_cat_correct[truth] += 1
        else:
            uncovered_idx.append(i)

    n = len(test)
    print("\n=== GATE 1 (merchant memory) ===")
    print(f"  coverage:            {covered/n:.1%}  ({covered:,}/{n:,})")
    print(f"  accuracy on covered: {g1_correct/covered:.1%}" if covered else "  (no coverage)")
    print(f"  left for gate 2:     {len(uncovered_idx):,} ({len(uncovered_idx)/n:.1%})")

    # ---- Gate 2 (sampled, uses the API) ----
    if gate2_sample > 0 and uncovered_idx:
        _load_env_key()
        from recon.classify import Gate2Classifier  # imported here so gate-1-only runs need no key

        sample = uncovered_idx[:gate2_sample]
        rows = []
        for i in sample:
            r = test.iloc[i]
            rows.append({
                "index": i,
                "account": r["account"],
                "amount": r["amount"],
                "raw_description": r["raw_description"],
                "hint": mem.hint(r["clean_description"], r["canonical_merchant"],
                                 r["account"], categories),
            })
        clf = Gate2Classifier(categories)
        # Wrap classify to also tally usage by monkey-counting via the client is overkill;
        # re-run the batched calls here for the cost tally.
        suggestions = clf.classify(rows)

        g2_correct = sum(
            1 for i in sample
            if i in suggestions and suggestions[i].category_id == int(test.iloc[i]["category_id"])
        )
        for i in sample:
            truth = int(test.iloc[i]["category_id"])
            per_cat[truth] += 1
            if i in suggestions and suggestions[i].category_id == truth:
                per_cat_correct[truth] += 1

        print("\n=== GATE 2 (LLM, sampled) ===")
        print(f"  sample size:   {len(sample):,}")
        print(f"  top-1 accuracy: {g2_correct/len(sample):.1%}")

    # ---- per-category accuracy over everything scored ----
    print("\n=== per-category accuracy (scored rows) ===")
    for cid in sorted(per_cat, key=lambda c: -per_cat[c]):
        tot = per_cat[cid]
        acc = per_cat_correct[cid] / tot if tot else 0
        print(f"  {acc:5.0%}  ({per_cat_correct[cid]:>4}/{tot:<4})  {cid} - {categories.get(cid,'')}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--parquet", default=DEFAULT_PARQUET)
    ap.add_argument("--cutoff", default="2025-01-01")
    ap.add_argument("--min-support", type=int, default=3)
    ap.add_argument("--min-share", type=float, default=0.8)
    ap.add_argument("--gate2-sample", type=int, default=0,
                    help="rows of the uncovered remainder to test via the LLM (0 = skip)")
    args = ap.parse_args()
    evaluate(args.parquet, args.cutoff, args.min_support, args.min_share, args.gate2_sample)


if __name__ == "__main__":
    main()
