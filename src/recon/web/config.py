"""Runtime configuration, read once from the environment.

All paths default under ``DATA_DIR`` (``data/`` locally, a mounted volume in
production) so the database, the memory index and backups all live on durable
storage — never on the container's ephemeral filesystem.

Local dev needs none of these set: it falls back to the repo ``data/`` dir, a
dev signing secret, and ``DEV_LOGIN=1`` (magic-link bypass). Production sets
``SESSION_SECRET``, ``ALLOWED_EMAILS``, ``RESEND_API_KEY`` and ``BASE_URL`` as
locked Coolify env vars.
"""

from __future__ import annotations

import os
from pathlib import Path


def _load_dotenv() -> None:
    """Best-effort load of ~/.env (``KEY = value`` with spaces tolerated).

    Only fills variables not already set in the environment. Mirrors the
    convention used by ``recon.evaluate``.
    """
    env = Path.home() / ".env"
    if not env.exists():
        return
    for line in env.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        key, sep, val = line.partition("=")
        if not sep:
            continue
        key = key.strip()
        if key and key not in os.environ:
            os.environ[key] = val.strip().strip('"\'')


_load_dotenv()


def _bool(name: str, default: bool = False) -> bool:
    return os.environ.get(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


# --- storage ---------------------------------------------------------------
DATA_DIR = Path(os.environ.get("RECON_DATA_DIR", "data"))
DB_PATH = Path(os.environ.get("RECON_DB_PATH", DATA_DIR / "recon.db"))
MEMORY_PATH = Path(os.environ.get("RECON_MEMORY_PATH", DATA_DIR / "memory.pkl"))
PARQUET_PATH = Path(os.environ.get("RECON_PARQUET_PATH", DATA_DIR / "transactions.parquet"))

# --- auth ------------------------------------------------------------------
# itsdangerous signing secret for session cookies AND magic-link tokens.
SESSION_SECRET = os.environ.get("SESSION_SECRET", "dev-insecure-secret-change-me")
SESSION_MAX_AGE = int(os.environ.get("SESSION_MAX_AGE", 60 * 60 * 24 * 30))   # 30 days
MAGIC_LINK_MAX_AGE = int(os.environ.get("MAGIC_LINK_MAX_AGE", 60 * 15))        # 15 min
ALLOWED_EMAILS = {
    e.strip().lower()
    for e in os.environ.get("ALLOWED_EMAILS", "").split(",")
    if e.strip()
}
# When set, the login form logs you straight in (no email sent). Local dev only.
DEV_LOGIN = _bool("DEV_LOGIN", default=not ALLOWED_EMAILS)

# --- email (Resend) --------------------------------------------------------
RESEND_API_KEY = os.environ.get("RESEND_API_KEY", "")
EMAIL_FROM = os.environ.get("EMAIL_FROM", "Recon <recon@slantdata.co.za>")
BASE_URL = os.environ.get("BASE_URL", "http://localhost:8000").rstrip("/")

# --- app -------------------------------------------------------------------
GATE2_MODEL = os.environ.get("RECON_GATE2_MODEL", "claude-haiku-4-5")
