# Recon — project summary

Status and next steps for the household budget-automation project. For *how it works
and how to run it*, see `README.md`; for the detailed forward plan, `docs/roadmap.md`.

_Last updated: 2026-07-19._

---

## What it is

Automates a 14-year manual budgeting process ("the recon"): ingest bank-statement
CSVs, suggest a category for each transaction, let a human confirm/override every one
(never blind auto-filing), and analyse spend by category and month against budget.

## Status at a glance

| Phase | Scope | State |
|---|---|---|
| 0 | Data extraction from the `.xlsm` | ✅ done |
| 1 | Two-gate suggester (memory + LLM), proven offline | ✅ done |
| 2 | Web app (FastAPI/SQLite, auth, review, analysis) | ✅ built, running locally |
| 3 | CSV upload + dedup + per-bank parsing | ✅ working (FNB + WWC formats) |

The app runs locally today (`http://localhost:8000`). **Deployment is deliberately
deferred** — we're using it locally first (see Next steps).

## The model — two gates

Every transaction gets a *suggestion* + confidence; a human decides. The suggestion is
from one of two gates:

1. **Gate 1 — merchant memory** (`src/recon/memory.py`): a lookup index over confirmed
   history. Auto-labels a transaction when its merchant's category tally is deep enough
   (≥3 samples) and lopsided enough (≥80% share); abstains otherwise. ~50% coverage at
   ~94% accuracy offline. See `docs/gate1-memory.md` for the mechanics and the
   recategorisation-drift risk.
2. **Gate 2 — LLM** (`src/recon/classify.py`): `claude-haiku-4-5` suggests a category for
   everything Gate 1 abstains on; discretionary/"human-judgement" categories are capped
   at low confidence so they always surface for review.

## The web app (what's built)

FastAPI + SQLite (`src/recon/web/`). Pages:

- **Review** (`/`) — queue ordered most-uncertain-first; per-row confirm/override **and
  bulk** actions (confirm-as-suggested, set-to-category, select-all-Gate-1).
- **Transactions** (`/transactions`) — searchable/filterable/paginated full list with
  inline recategorise; also the monthly drill-down target.
- **Upload** (`/upload`) — CSV + account → parse → clean → **dedup** → suggest → queue.
  Format-adaptive parser handles FNB (preamble, `YYYY/MM/DD`) and WWC (`YYYYMMDD`).
- **Monthly** (`/monthly`) — category × month pivot; positive-magnitude spend, sticky
  column, heat shading, month window, **budget overlay**, drill-down into Transactions.
- **Charts** (`/charts`) — spend dashboard: total-per-month + per-category small
  multiples with budget lines (self-contained inline SVG).
- **Budgets** (`/budgets`) — editable per-category monthly budgets (seeded from the
  spreadsheet's Monthly tab).
- Magic-link auth (Resend), `/healthz`, Dockerfile, backup job, memory rebuild.

## Data state (local)

~40,585 transactions across 8 accounts (SCC, WWC, BHL, JCA, JCC, TCA, TCC, SCA),
40 categories, 33 budgets. ~192 awaiting review (the recent uploaded statements);
the rest are the confirmed spreadsheet history.

## Key decisions (locked)

- **Storage: SQLite on a volume + off-box backups** (not Supabase) — right scale for a
  2-user tool; avoids the Supabase free-tier idle-pause. DB is the source of truth;
  `memory.pkl` is a derived cache.
- **Sign:** analysis views show spend as **positive magnitudes** (income in green).
- **Budgets:** sourced from the Monthly tab, editable in-app.
- **Deploy:** stay local for now.

---

## Next steps

Ordered. Everything above is done; this is what remains.

1. **Test suite** (`tests/`) — the web layer has none. Cover the CSV parser across the 6
   real sample formats, dedup idempotency, the monthly pivot sums, and memory
   rebuild-from-DB correctness. *Highest-value remaining work* — guards the logic as the
   app gets daily use.
2. **Automate memory rebuild** (optional) — remove the manual "Rebuild Gate 1 memory"
   step by either auto-rebuilding when an *already-confirmed* row is corrected, or a
   nightly scheduled rebuild alongside the backup. See `docs/gate1-memory.md` §7.
3. **Deploy hardening** (when ready to go live) — wire `ALLOWED_EMAILS` (2 logins),
   `RESEND_API_KEY`, `SESSION_SECRET`; provision `recon.slantdata.co.za` per
   `docs/DEPLOY_NEW_SERVICE.md` (volume at `/data`, seed once, daily backup task).

### Possible later polish
- Undo / "recently confirmed" strip (bulk mis-clicks are costlier than single ones).
- More search facets / sort options on the Transactions page.
- Budget-vs-actual variance summaries in the charts.

## Doc map

- `README.md` — how it works + how to run.
- `docs/roadmap.md` — detailed build plan (resolved decisions, per-feature design).
- `docs/gate1-memory.md` — Gate 1 index mechanics + recategorisation-drift risk.
- `docs/DEPLOY_NEW_SERVICE.md` — Coolify deploy contract + Recon deploy notes.
- `docs/PHASE1_SUMMARY.md` — Phase 1 handoff (model design, source-data analysis; archive).
- `docs/project_outline.md` — the original brief.
