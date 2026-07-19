# Recon — household budget automation

Automates a 14-year manual "recon" budgeting spreadsheet: ingest bank-statement CSVs,
suggest a category for each transaction, let a human confirm or override every one
(never blind auto-filing), and analyse spend by category and month against budget.

This README explains **how it works and how to run it**. For project status and next
steps see `PROJECT_SUMMARY.md`; for the forward plan, `docs/roadmap.md`.

---

## How it works: two gates

Every transaction gets a *suggestion* + confidence; a human decides. The suggestion
comes from one of two gates:

1. **Gate 1 — merchant memory** (`src/recon/memory.py`). A lookup index over confirmed
   history: for each merchant it keeps a tally of which categories it landed in, indexed
   under a 4-key ladder (account+description → description → account+merchant → merchant).
   A transaction is auto-labelled only when the merchant's tally is deep enough (≥3
   samples) *and* lopsided enough (≥80% one category); a recurring-amount check nudges
   fixed monthly bills. Otherwise it **abstains** (e.g. Woolworths, which splits Food vs
   Transfer) and falls through to Gate 2. See `docs/gate1-memory.md` for the mechanics
   and the recategorisation-drift risk.
2. **Gate 2 — LLM** (`src/recon/classify.py`). `claude-haiku-4-5` is given the descriptor,
   account, amount, the category list (discretionary ones flagged) and sub-threshold
   memory matches as hints, and proposes a category. Rows are batched and the category
   list is prompt-cached; discretionary/"human-judgement" categories are capped at low
   confidence so they always surface for review.

**Offline results** (time split, train < 2025-01-01): Gate 1 ≈ **50% coverage at ~94%
accuracy**; Gate 2 handles the rest and is surfaced for human review.

## The web app

A FastAPI app (`src/recon/web/`) over SQLite wraps the suggester in a review/analysis UI.

- **Login** — passwordless magic-link (signed tokens via `itsdangerous`, email via
  Resend), gated by `ALLOWED_EMAILS`. Locally, `DEV_LOGIN` (on by default when no
  allowlist is set) logs you straight in — no email needed.
- **Review** (`/`) — unconfirmed transactions, **most-uncertain first**; per-row
  confirm/override plus **bulk** actions (confirm-as-suggested, set-to-category,
  select-all-Gate-1). Confirming folds the choice back into Gate 1 memory.
- **Transactions** (`/transactions`) — searchable/filterable/paginated full list with
  inline recategorise; also the target of the monthly drill-down.
- **Upload** (`/upload`) — CSV + account → parse → clean → **dedup** (`sha1(account,
  date, amount, clean_description)`) → suggest → queue. The parser is format-adaptive:
  it locates the header row (skipping the FNB `ACCOUNT TRANSACTION HISTORY` preamble) and
  fuzzy-matches columns, handling FNB (`YYYY/MM/DD`) and WWC (`YYYYMMDD`) exports.
- **Monthly** (`/monthly`) — category × month pivot; spend shown as positive magnitudes,
  sticky category column, heat shading, month window, **budget overlay**, and drill-down
  into Transactions.
- **Charts** (`/charts`) — spend dashboard: total-per-month + per-category small
  multiples with budget lines, as self-contained inline SVG (no JS lib / CDN).
- **Budgets** (`/budgets`) — editable per-category monthly budgets.
- **Health** — `GET /healthz`.

Storage is **SQLite** behind a thin `db.py` (standard SQL, Postgres-portable). The DB,
`memory.pkl` and backups all live under `RECON_DATA_DIR` (`data/` locally, a mounted
volume in prod). The **DB is the source of truth**; `memory.pkl` is a derived cache
rebuildable from it.

## Layout

```
src/recon/
  clean.py      clean_description() + canonical_merchant()  (shared everywhere)
  extract.py    xlsm -> data/transactions.parquet (labelled corpus)
  memory.py     Gate 1 index: build / lookup / hint / add / save / load
  classify.py   Gate 2 LLM + suggest_batch() two-gate orchestrator
  evaluate.py   time-split evaluation
  web/
    app.py        FastAPI routes
    db.py         SQLite data-access (all SQL lives here)
    schema.sql    tables + indexes
    auth.py       magic-link auth (itsdangerous + Resend)
    service.py    live Gate 1 memory: suggest / learn / rebuild-from-DB
    ingest.py     format-adaptive CSV parser + dedup pipeline
    charts.py     inline-SVG charts
    seed.py       parquet history  -> DB + memory
    seed_budgets.py  xlsm Monthly tab -> budgets table
    backup.py     consistent gzip DB snapshot (+ optional off-box)
    rebuild.py    rebuild Gate 1 memory from confirmed rows
    templates/    Jinja pages
data/           gitignored — financial data + built artifacts (DB, memory, backups)
docs/           deploy contract, roadmap, Gate 1 explainer, Phase 1 handoff, brief
```

## Run it

### Offline pipeline (model only)

```bash
pip install -e .
python -m recon.extract                       # xlsm -> data/transactions.parquet
python -m recon.memory                        # -> data/memory.pkl
python -m recon.evaluate                      # Gate 1 only
python -m recon.evaluate --gate2-sample 200   # + Gate 2 (uses the Anthropic API)
```

`ANTHROPIC_API_KEY` is read from the environment (or `~/.env`). Tune Gate 1 with
`--min-support` / `--min-share`; override the Gate 2 model with `RECON_GATE2_MODEL`.

### The web app

```bash
pip install -e ".[web]"
python -m recon.extract            # -> data/transactions.parquet   (once)
python -m recon.web.seed           # parquet history -> data/recon.db + memory.pkl
python -m recon.web.seed_budgets   # xlsm Monthly tab (col D) -> budgets table
uvicorn recon.web.app:app --reload # http://localhost:8000  (DEV_LOGIN on — any email)

python -m recon.web.backup         # consistent gzip snapshot -> data/backups/
python -m recon.web.rebuild        # rebuild Gate 1 memory from confirmed rows
```

> The source spreadsheet lives at `Original docs/Expense model - 23052026.xlsm`
> (gitignored). `seed_budgets` defaults to that path; `extract` takes it as an argument.

### Production env vars (Coolify, secrets locked)

| Var | Purpose |
|---|---|
| `RECON_DATA_DIR=/data` | durable volume for DB, memory, backups |
| `SESSION_SECRET` | signs session cookies + magic links (`python -c "import secrets;print(secrets.token_hex(32))"`) |
| `ALLOWED_EMAILS` | comma-separated login allowlist (turns *off* `DEV_LOGIN`) |
| `RESEND_API_KEY` | outbound email (magic links, backup attachments) |
| `EMAIL_FROM`, `BASE_URL` | sender + absolute URL for magic links |
| `ANTHROPIC_API_KEY` | Gate 2 |
| `BACKUP_EMAIL_TO` / `BACKUP_RCLONE_REMOTE` | optional off-box backup targets |

See `docs/DEPLOY_NEW_SERVICE.md` for the Coolify deploy contract and Recon-specific notes.

## Notes on the data

- ~41k labelled transactions, 2011–2026, 8 accounts (SCC, WWC, BHL, JCA, JCC, TCA, TCC,
  SCA), ~40 categories.
- Categories split into **merchant-learnable** (Food/PnP, UBER, Petrol, Clicks, Vodacom…)
  and **discretionary** (Tali, Simon, Joint, Going-away, Keren, Recon/Transfer…) that
  depend on intent — the model only *recommends* those; the human decides.
- Financial data (`data/`, `Original docs/`, `*.csv`, `*.xlsm`, `*.parquet`) is gitignored.
