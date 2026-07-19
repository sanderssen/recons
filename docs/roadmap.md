# Recon — Phase 3+ build plan

Turning the review tool into the analysis product the spreadsheet was. This plan
takes the raw feature list (bulk actions, better monthly view, a transactions
page, category charts) and sequences it around two structural decisions that
several features depend on.

Baseline committed at `40df6de` (two-gate suggester + Phase 2 web app + ingest).

---

## Guiding principles (keep the current shape)

- **DB is the source of truth**; `memory.pkl` is a *derived cache* rebuildable from
  it (see Foundation A). No feature should make the pickle the only home for a fact.
- **Thin layers**: all SQL stays in `db.py` (standard/Postgres-portable); routes stay
  thin; no ORM.
- **No JS framework**: server-rendered Jinja + progressive enhancement. Any JS
  (charts) is a small *vendored* file under `/static`, not a CDN — keeps the app
  self-contained and offline-deployable.
- **Every category is always overridable**, and every confirm/edit flows back into
  Gate 1 memory. The machine suggests; the human decides.

---

## Foundation (do first — small, unblocks the rest)

### A. Memory rebuildable from the DB
**Why:** the drill-down and bulk-edit features let you *correct* an already-confirmed
category. But `memory.learn` only *adds* votes — it never removes the stale one, so
corrections drift the index. Fix by making memory recomputable from the confirmed
`transactions` rows.

- `service.py` / `memory.py`: `build_from_db()` — SELECT account, clean_description,
  canonical_merchant, amount, category_id, raw_description WHERE category_id IS NOT
  NULL → `MerchantMemory.build(df)`.
- CLI `python -m recon.web.rebuild` + an authenticated `POST /admin/rebuild-memory`.
- Keep incremental `add` on confirm (fast path); rebuild reconciles after bulk
  corrections. Document: "corrections fully propagate on rebuild."
- **Verify:** confirm a row wrong, correct it, rebuild, assert the corrected category
  is what Gate 1 now returns.
- **Size:** S

### B. Static files + a couple of indexes
- Mount `StaticFiles` at `/static` (for the vendored chart lib + extracted CSS).
- Add indexes for the transactions search: `date`, `account`, and a
  `raw_description` scan is fine at ~40k via LIKE (revisit only if slow).
- **Size:** S

---

## 1. Transactions page  *(foundational feature — build before drill-down)*

A full, searchable, filterable, editable list of every transaction. The monthly
drill-down and (arguably) the review queue are just this view pre-filtered — build
it once.

- **Route:** `GET /transactions` with query params `q` (text), `account`,
  `category_id`, `date_from`, `date_to`, `status` (pending|confirmed|all),
  `source` (gate1|gate2|seed), `sort`, `page`.
- **db.py:** `search_transactions(filters, limit, offset)` + `count_transactions(filters)`
  — one dynamic WHERE builder, parameterised (no string interpolation).
- **Edit in place:** reuse a single `POST /transactions/{id}/categorise` (also used by
  the review confirm) → set `category_id`, `confirmed_by`, `confirmed_at`, then
  `service.learn`. Editing a confirmed row is the same op.
- **Template `transactions.html`:** filter bar + paginated table + per-row category
  dropdown; shows status, source, confidence, amount, date, account.
- **Verify:** filter by account+date range returns the right rows; recategorise
  updates DB + memory; pagination stable.
- **Size:** L  ·  **Depends on:** Foundation A/B

---

## 2. Review page — bulk confirm & edit  *(biggest daily-workflow win)*

196 pending now, and this is the everyday loop — one-by-one won't scale.

- **Two bulk modes:**
  1. **Confirm selected as suggested** — accept the machine's pick for checked rows
     (clears the easy Gate 1 rows fast).
  2. **Set selected to [category]** — bulk override to one category (the "these 8 are
     all the same merchant" case).
- Plus a shortcut: **"Confirm all Gate 1 on this page"**.
- **Route:** `POST /confirm-bulk` — `ids[]`, `mode` (as_suggested|set_category),
  `category_id?`. `db.confirm_bulk(...)` updates rows (as_suggested copies
  `suggested_category_id`).
- **Batch learn:** `service.learn_many(rows)` — one loop of `memory.add`, single
  `save` (avoid N pickle writes).
- **Checkbox UX:** select-all, per-row checkboxes, sticky action bar. Minimal JS.
- **Stretch:** `POST /unconfirm/{id}` + a "recently confirmed" strip — a mis-clicked
  bulk confirm is costlier than a single one.
- **Verify:** bulk confirm 50 Gate 1 rows → queue drops by 50, all learned; bulk set
  10 to one category → all updated + memory reflects it after rebuild.
- **Size:** M  ·  **Depends on:** Foundation A

---

## 3. Monthly page — redesign + drill-down

- **Presentation:** thousands separators; spend shown as positive magnitudes (income
  vs expense made explicit, not "everything negative"); sticky category column;
  subtle heat shading; an **average/month** column and row/column totals.
- **Drill-down:** category label and each category×month cell link into
  `/transactions?category_id=X&date_from=…&date_to=…` — no bespoke screen.
- **Budget vs actual (Phase 3b, follow-on):** budget figures live in **column D of
  the Monthly tab**, one per category. Seed a `budgets(category_id, monthly_budget)`
  table from there, expose an **editable budgets screen** in the app, and overlay
  actual vs budget in the monthly view + charts.
- **Verify:** cell drill-down lands on exactly that category+month's transactions;
  totals reconcile with a raw SQL sum.
- **Size:** M (redesign + drill-down) · M (budget/actual, later) · **Depends on:** #1

---

## 4. Category charts

Dashboard of category spend over time — the analysis payoff.

- **Vendor Chart.js** (or uPlot for lightness) as a local file under `/static`.
- **Route:** `GET /charts` — total spend by month (line); top-N categories over time
  (line/stacked); per-category small multiples. Data = reshaped `monthly_pivot()`
  embedded as JSON in the page.
- **Budget overlay** once #3b lands.
- **Verify:** chart totals match the monthly table; renders offline (no network).
- **Size:** M  ·  **Depends on:** #3 (shares the pivot query)

---

## 5. Deploy hardening  *(gate in front of real daily use)*

Not a feature, but nothing above is usable day-to-day until this is done.

- Wire `ALLOWED_EMAILS` (2 logins) + `RESEND_API_KEY` + `SESSION_SECRET`; turn off
  `DEV_LOGIN`. Provision `recon.slantdata.co.za` per `DEPLOY_NEW_SERVICE.md`
  (volume at `/data`, seed once, daily backup Scheduled Task).
- **Tests (`tests/`):** ingest parser across the 6 real formats; dedup idempotency;
  memory rebuild-from-DB correctness; monthly pivot sums. Currently the web layer has
  no tests.
- **Size:** M

---

## Recommended order

1. **Foundation A + B** (memory-from-DB, static, indexes) — small, unblocks editing.
2. **Transactions page** (#1) — the reusable filtered list.
3. **Bulk confirm/edit** (#2) — biggest daily win.
4. **Monthly redesign + drill-down** (#3) — links into #1.
5. **Category charts** (#4).
6. **Deploy hardening + tests** (#5) — before real daily use (can run in parallel).
7. Budget vs actual (#3b) — last, needs budget data from you.

## Resolved decisions

- **Budgets:** yes — reproduce budget-vs-actual. Source: **column D of the Monthly
  tab**, per category. Must be **editable in the app** (see #3b).
- **Sign convention:** show expenses as **positive magnitudes** in the analysis views
  (monthly, charts). Store raw signed amounts; flip sign at presentation. Income vs
  expense distinguished explicitly.
- **WWC history:** *no gap* — WWC is fully tracked in the spreadsheet (15,159 rows,
  2012-05-22 → 2026-05-22). The uploads extend it forward (2026-05-23 → 2026-06-12);
  the 7 WWC-3 duplicates were the boundary 2026-05-22 rows, correctly deduped.
- **Deploy timing:** **stay local for now.** Defer #5 provisioning; keep `DEV_LOGIN`.
  Tests from #5 can still be written in parallel.
