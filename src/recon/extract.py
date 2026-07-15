"""Extract the labelled transaction corpus from the recon .xlsm.

Reads the ``transactions`` sheet, keeps the meaningful columns, drops the
header/lookup junk, uncategorised rows and numeric-garbage descriptions, and
writes ``data/transactions.parquet`` — the seed corpus for Gate 1 (memory) and
Gate 2 (few-shot examples).

Usage:
    python -m recon.extract                       # default paths
    python -m recon.extract <xlsm> <out.parquet>
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import openpyxl
import pandas as pd

from recon.clean import canonical_merchant, clean_description

# Column indices in the `transactions` sheet (0-based). Header lives on row 2.
COL_ACCOUNT = 0
COL_DATE = 1
COL_DESCRIPTION = 2
COL_AMOUNT = 4
COL_BALANCE = 5
COL_LISTITEM = 6  # e.g. "9 - Food/PnP"
COL_INDEX = 7
DATA_START_ROW = 3

_LISTITEM = re.compile(r"^\s*(\d+)\s*-\s*(.+?)\s*$")

DEFAULT_XLSM = "Expense model - 23052026.xlsm"
DEFAULT_OUT = "data/transactions.parquet"


def _to_float(v: object) -> float | None:
    """Coerce a cell to float; balances are sometimes strings like '-13,786.53'."""
    if v is None:
        return None
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    try:
        return float(str(v).replace(",", "").strip())
    except (ValueError, TypeError):
        return None


def _parse_category(list_item: object, index: object) -> tuple[int | None, str | None]:
    """Split "9 - Food/PnP" into (9, "Food/PnP"). Falls back to the index col."""
    if list_item is not None:
        m = _LISTITEM.match(str(list_item))
        if m:
            return int(m.group(1)), m.group(2).strip()
    if isinstance(index, (int, float)) and not isinstance(index, bool):
        return int(index), None
    return None, None


def extract(xlsm_path: str | Path, out_path: str | Path) -> pd.DataFrame:
    xlsm_path, out_path = Path(xlsm_path), Path(out_path)
    wb = openpyxl.load_workbook(xlsm_path, read_only=True, data_only=True)
    ws = wb["transactions"]

    rows: list[dict] = []
    skipped = {"no_account_or_date": 0, "uncategorised": 0, "bad_description": 0}

    for r in ws.iter_rows(min_row=DATA_START_ROW, values_only=True):
        account, date, amount = r[COL_ACCOUNT], r[COL_DATE], r[COL_AMOUNT]
        if account is None or date is None:
            skipped["no_account_or_date"] += 1
            continue

        cat_id, cat_name = _parse_category(r[COL_LISTITEM], r[COL_INDEX])
        if cat_id is None:
            skipped["uncategorised"] += 1
            continue

        desc = r[COL_DESCRIPTION]
        # Numeric / empty descriptions carry no signal — log and drop.
        if desc is None or isinstance(desc, (int, float)):
            skipped["bad_description"] += 1
            continue

        rows.append(
            {
                "account": str(account).strip(),
                "date": pd.to_datetime(date),
                "raw_description": str(desc),
                "clean_description": clean_description(desc),
                "canonical_merchant": canonical_merchant(desc),
                "amount": _to_float(amount),
                "balance": _to_float(r[COL_BALANCE]),
                "category_id": cat_id,
                "category_name": cat_name,
            }
        )

    df = pd.DataFrame(rows).sort_values("date").reset_index(drop=True)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    df.to_parquet(out_path, index=False)

    print(f"Extracted {len(df):,} labelled rows -> {out_path}")
    print(f"  date range: {df['date'].min():%Y-%m-%d} .. {df['date'].max():%Y-%m-%d}")
    print(f"  accounts:   {df['account'].nunique()}  categories: {df['category_id'].nunique()}")
    print(f"  skipped:    {skipped}")
    return df


def main(argv: list[str]) -> None:
    xlsm = argv[1] if len(argv) > 1 else DEFAULT_XLSM
    out = argv[2] if len(argv) > 2 else DEFAULT_OUT
    extract(xlsm, out)


if __name__ == "__main__":
    main(sys.argv)
