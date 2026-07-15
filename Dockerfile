# Recon — FastAPI review app for Coolify.
# Single foreground process (uvicorn), one exposed port, /healthz for the orchestrator.
# DATA_DIR must point at a mounted Coolify volume so the SQLite DB, memory index and
# backups survive redeploys — never the image layer.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    RECON_DATA_DIR=/data

WORKDIR /app

# rclone is optional (only used if BACKUP_RCLONE_REMOTE is set); curl for HEALTHCHECK.
RUN apt-get update && apt-get install -y --no-install-recommends curl rclone \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir -e ".[web]"

# Volume for durable state (DB, memory.pkl, backups). Coolify mounts over this.
RUN mkdir -p /data
VOLUME ["/data"]

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD curl -fsS http://localhost:8000/healthz || exit 1

CMD ["uvicorn", "recon.web.app:app", "--host", "0.0.0.0", "--port", "8000"]
