"""Seed per-category budgets from the xlsm ``monthly expenes`` tab.

The Monthly tab has a header on row 3 with columns: Index (C) and Budgeted (D).
This reads (Index -> Budgeted) for every category row and upserts into ``budgets``.
Values are stored signed as in the sheet (negative = expense budget). Categories
not present in the DB (no transactions) are skipped and reported.

    python -m recon.web.seed_budgets "Original docs/Expense model - 23052026.xlsm"
"""

from __future__ import annotations

import sys

import openpyxl

from recon.web import db

COL_INDEX = 2      # column C (0-based)
COL_BUDGETED = 3   # column D
DATA_START_ROW = 4
DEFAULT_XLSM = "Original docs/Expense model - 23052026.xlsm"


def seed_budgets(xlsm_path: str) -> None:
    db.init_db()
    known = set(db.categories())
    wb = openpyxl.load_workbook(xlsm_path, read_only=True, data_only=True)
    ws = wb["monthly expenes"]

    seeded = skipped = 0
    for row in ws.iter_rows(min_row=DATA_START_ROW, values_only=True):
        idx, budget = row[COL_INDEX], row[COL_BUDGETED]
        if idx is None or budget is None:
            continue
        try:
            cid = int(idx)
            amount = float(budget)
        except (ValueError, TypeError):
            continue
        if cid not in known:
            skipped += 1
            continue
        db.set_budget(cid, amount)
        seeded += 1

    print(f"seeded {seeded} budgets; skipped {skipped} (category not in DB)")


if __name__ == "__main__":
    seed_budgets(sys.argv[1] if len(sys.argv) > 1 else DEFAULT_XLSM)
