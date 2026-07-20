"""Pairing for the Recon/Transfer category.

Category 25 neutralises transfers between accounts: each leg (a debit out of one
account) should have an opposite-sign, equal-magnitude partner (the matching
credit into another). This module pairs those legs so the review UI can flag the
ones left over — the "lonely" transactions whose partner was never tagged into
the category — and reconcile them.

Pure functions over plain dicts/rows; no DB or web imports, so it's easy to test.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from typing import Any, Iterable

WINDOW_DAYS = 3  # a transfer's two legs may clear a few days apart


def _to_date(value: str) -> date:
    return date.fromisoformat(str(value)[:10])


def pair_transfers(rows: Iterable[Any], window_days: int = WINDOW_DAYS) -> dict[int, dict]:
    """Greedily pair opposite-sign, equal-magnitude legs within ``window_days``.

    ``rows`` are mappings with ``id``, ``date`` (YYYY-MM-DD) and ``amount`` (signed;
    negative = money out). Returns ``{id: partner_row_as_dict}`` covering only the
    ids that found a partner; unpaired ids are absent.

    Equal magnitude is compared in integer cents to avoid float noise. Within each
    magnitude bucket, positives are matched to negatives nearest in date first, so a
    same-day partner beats one three days away when both are available.
    """
    buckets: dict[int, dict[str, list[dict]]] = defaultdict(lambda: {"pos": [], "neg": []})
    for r in rows:
        row = dict(r)
        cents = round(row["amount"] * 100)
        if cents == 0:
            continue
        buckets[abs(cents)]["pos" if cents > 0 else "neg"].append(row)

    partner: dict[int, dict] = {}
    for grp in buckets.values():
        pos = sorted(grp["pos"], key=lambda r: r["date"])
        neg = sorted(grp["neg"], key=lambda r: r["date"])
        used: set[int] = set()  # indices into neg already claimed
        for p in pos:
            pd = _to_date(p["date"])
            best_i, best_gap = None, None
            for i, n in enumerate(neg):
                if i in used:
                    continue
                gap = abs((pd - _to_date(n["date"])).days)
                if gap <= window_days and (best_gap is None or gap < best_gap):
                    best_i, best_gap = i, gap
                    if gap == 0:
                        break
            if best_i is not None:
                used.add(best_i)
                partner[p["id"]] = neg[best_i]
                partner[neg[best_i]["id"]] = p
    return partner


def window_bounds(day: str, window_days: int = WINDOW_DAYS) -> tuple[str, str]:
    """ISO (from, to) date strings spanning ``day`` ± ``window_days``."""
    d = _to_date(day)
    return (
        (d - timedelta(days=window_days)).isoformat(),
        (d + timedelta(days=window_days)).isoformat(),
    )
