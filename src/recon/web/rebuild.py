"""Rebuild the Gate 1 memory index from the confirmed transactions in the DB.

Run after bulk corrections (or on a schedule) so recategorised rows fully
propagate — incremental ``add`` on confirm is append-only and can't unlearn a
corrected vote.

    python -m recon.web.rebuild
"""

from __future__ import annotations

from recon.web import config, db
from recon.web.service import build_memory_from_db


def main() -> None:
    db.init_db()
    mem = build_memory_from_db()
    mem.save(config.MEMORY_PATH)
    print(f"rebuilt memory: {len(mem._dist):,} keys from confirmed rows -> {config.MEMORY_PATH}")


if __name__ == "__main__":
    main()
