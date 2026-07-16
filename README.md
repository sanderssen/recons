# Recon — household budget automation

Automates the manual "recon" budgeting spreadsheet: ingest bank transactions,
suggest a category for each, let a human confirm/override, and aggregate spend
by category and month. See `project_outline.md` for the goal and the approved
plan for the full design.

## Status

- **Phase 0 — data extraction**: ✅ done
- **Phase 1 — two-gate suggester**: ✅ done, validated offline
- **Phase 2 — web app (FastAPI/Coolify/SQLite)**: ✅ built, runs locally
- **Phase 3 — CSV upload + dedup**: generic parser working; per-bank profiles still to do

## The model: two gates

Every transaction gets a *suggestion* + confidence; a human confirms or overrides
(no blind auto-filing). The suggestion comes from one of two gates:

1. **Gate 1 — merchant memory** (`src/recon/memory.py`): if a transaction closely
   matches enough past samples (by cleaned description / canonical merchant, optionally
   per-account) with a dominant-enough category, it's auto-labelled. Includes a
   recurring-payment amount check. Abstains when no category dominates (e.g. Woolworths,
   which splits Food vs Transfer) and falls through to Gate 2.
2. **Gate 2 — LLM suggestion** (`src/recon/classify.py`): `claude-haiku-4-5` is given
   the descriptor, account, amount, the category list (discretionary categories flagged),
   and sub-threshold memory matches as hints, and proposes a category. Rows are batched and
   the category list is prompt-cached. Discretionary categories are capped at low confidence.

## Offline results (time split: train < 2025-01-01, test ≥ 2025-01-01)

- Gate 1: **49.8% coverage at 94.4% accuracy** on the 4,625-row test set.
- Gate 2: handles the other ~50%; ~48% top-1 on that hardest remainder (novel/discretionary
  rows) — surfaced as recommendations for human review.

## Layout

```
src/recon/
  clean.py      clean_description() + canonical_merchant()  (shared everywhere)
  extract.py    xlsm -> data/transactions.parquet (labelled corpus)
  memory.py     Gate 1 index: build / lookup / hint / add / save / load
  classify.py   Gate 2 LLM + suggest_batch() two-gate orchestrator
  evaluate.py   time-split evaluation
data/           gitignored — financial data + built artifacts
```

## Run it

```bash
pip install -e .                              # or: pip install pandas openpyxl pyarrow anthropic

# 1. Extract the labelled corpus from the spreadsheet
python -m recon.extract                       # -> data/transactions.parquet

# 2. Build + persist the Gate 1 memory index
python -m recon.memory                        # -> data/memory.pkl

# 3. Evaluate (Gate 1 only)
python -m recon.evaluate

# 4. Evaluate including Gate 2 on a sample (uses the Anthropic API)
python -m recon.evaluate --gate2-sample 200
```

`ANTHROPIC_API_KEY` is read from the environment (or `~/.env`) for Gate 2.
Tune Gate 1 with `--min-support` / `--min-share`; override the Gate 2 model with
`RECON_GATE2_MODEL`.

## The web app (Phase 2)

A FastAPI app (`src/recon/web/`) wraps the suggester in a review/confirm UI:

- **Login** — passwordless magic-link (signed tokens via `itsdangerous`, email via
  Resend), gated by an `ALLOWED_EMAILS` allowlist. Locally, `DEV_LOGIN` (on by
  default when no allowlist is set) signs you straight in — no email needed.
- **Review queue** (`/`) — unconfirmed transactions, **most-uncertain first**
  (Gate 2 before Gate 1, then lowest confidence): each shows the suggestion, its
  source + confidence + rationale, and an overridable category dropdown. Confirming
  folds the choice back into Gate 1 memory (online learning).
- **Upload** (`/upload`) — CSV + account selector → parse → clean → dedup →
  suggest → queue. A *generic* parser (fuzzy date/description/amount/balance column
  matching) covers typical SA bank exports; per-bank profiles are the Phase 3 polish.
- **Monthly** (`/monthly`) — category × month pivot of confirmed spend (the
  spreadsheet's `monthly expenes` sheet, reproduced via SQL `GROUP BY`).
- **Health** — `GET /healthz` for the orchestrator.

Storage is **SQLite** behind a thin `db.py` (standard SQL, Postgres-portable),
living with `memory.pkl` and backups under `RECON_DATA_DIR` (a mounted volume in
prod). See `DEPLOY_NEW_SERVICE.md` for the Coolify deploy contract and the
"Recon deploy" notes there.

**How Gate 1 memory works and the recategorisation-drift risk** (why you rebuild
after correcting confirmed rows): see `docs/gate1-memory.md`.

```bash
pip install -e ".[web]"
python -m recon.extract            # -> data/transactions.parquet  (once)
python -m recon.web.seed           # parquet history -> data/recon.db + memory.pkl
python -m recon.web.seed_budgets   # xlsm Monthly tab (col D) -> budgets table
uvicorn recon.web.app:app --reload # http://localhost:8000  (DEV_LOGIN on)
python -m recon.web.backup         # consistent gzip snapshot -> data/backups/
python -m recon.web.rebuild        # rebuild Gate 1 memory from confirmed rows
```

### Production env vars (Coolify, secrets locked)

| Var | Purpose |
|---|---|
| `RECON_DATA_DIR=/data` | durable volume for DB, memory, backups |
| `SESSION_SECRET` | signs session cookies + magic links (`token_hex(32)`) |
| `ALLOWED_EMAILS` | comma-separated login allowlist (turns *off* `DEV_LOGIN`) |
| `RESEND_API_KEY` | outbound email (magic links, backup attachments) |
| `EMAIL_FROM`, `BASE_URL` | sender + absolute URL for magic links |
| `ANTHROPIC_API_KEY` | Gate 2 |
| `BACKUP_EMAIL_TO` / `BACKUP_RCLONE_REMOTE` | optional off-box backup targets |

## Notes on the data

- ~41,245 labelled transactions, 2011–2026, 8 accounts, ~39 categories.
- Categories split into **merchant-learnable** (Food/PnP, UBER, Petrol, Clicks, Vodacom…)
  and **discretionary** (Tali, Simon, Joint, Going-away, Keren, Dana, Recon/Transfer…)
  that depend on intent — the model only ever *recommends* those; the human decides.
- Several categories are too sparse to learn and are handled by rules or left to the human.
