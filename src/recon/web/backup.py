"""Database backup — the durability half of the Coolify deploy.

Coolify volumes are persistent but NOT snapshotted, and the data here is 14 years
of irreplaceable financial history. This makes a consistent, compressed snapshot
and keeps copies off the box. Run it on a schedule (Coolify Scheduled Task, daily):

    python -m recon.web.backup

Layers of protection:
  1. Local rotation — last ``BACKUP_KEEP`` (default 14) gzipped snapshots under
     ``<DATA_DIR>/backups`` on the volume. Cheap; protects against bad migrations
     and app bugs (the likeliest failure).
  2. Off-box (optional, either/both):
       * Email — if ``BACKUP_EMAIL_TO`` set, sends the snapshot as a Resend
         attachment (reuses the email infra already configured; no new creds).
       * rclone — if ``BACKUP_RCLONE_REMOTE`` set (e.g. ``b2:recon-backups``),
         copies the snapshot there. Protects against disk loss.

The snapshot uses SQLite's online backup API, so it's consistent even if the app
is mid-write.
"""

from __future__ import annotations

import base64
import gzip
import os
import sqlite3
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import httpx

from recon.web import config


def _snapshot(db_path: Path) -> bytes:
    """Consistent copy of the live DB via the online backup API, gzipped."""
    with tempfile.TemporaryDirectory() as tmp:
        dest = Path(tmp) / "snapshot.db"
        src = sqlite3.connect(db_path)
        dst = sqlite3.connect(dest)
        with dst:
            src.backup(dst)
        src.close()
        dst.close()
        return gzip.compress(dest.read_bytes())


def _rotate(backup_dir: Path, keep: int) -> None:
    snaps = sorted(backup_dir.glob("recon-*.db.gz"))
    for old in snaps[:-keep]:
        old.unlink()


def _email(blob: bytes, filename: str) -> None:
    to = os.environ.get("BACKUP_EMAIL_TO")
    if not to or not config.RESEND_API_KEY:
        return
    resp = httpx.post(
        "https://api.resend.com/emails",
        headers={"Authorization": f"Bearer {config.RESEND_API_KEY}"},
        json={
            "from": config.EMAIL_FROM,
            "to": [to],
            "subject": f"Recon backup {filename}",
            "text": f"Automated Recon database backup ({len(blob) / 1024:.0f} KB attached).",
            "attachments": [{"filename": filename,
                             "content": base64.b64encode(blob).decode()}],
        },
        timeout=60,
    )
    resp.raise_for_status()
    print(f"  emailed to {to}")


def _rclone(path: Path) -> None:
    remote = os.environ.get("BACKUP_RCLONE_REMOTE")
    if not remote:
        return
    subprocess.run(["rclone", "copy", str(path), remote], check=True)
    print(f"  rclone copied to {remote}")


def main() -> None:
    db_path = config.DB_PATH
    if not db_path.exists():
        raise SystemExit(f"no database at {db_path}")

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    filename = f"recon-{stamp}.db.gz"
    blob = _snapshot(db_path)

    backup_dir = config.DATA_DIR / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    local = backup_dir / filename
    local.write_bytes(blob)
    keep = int(os.environ.get("BACKUP_KEEP", 14))
    _rotate(backup_dir, keep)
    print(f"snapshot {filename} ({len(blob) / 1024:.0f} KB) -> {local}")

    _email(blob, filename)
    _rclone(local)


if __name__ == "__main__":
    main()
