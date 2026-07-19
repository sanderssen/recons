# Phase 1 Project Summary — Recon (household budget automation)

A handoff document for the next iteration. Captures what the project is, what was
built and decided in Phase 1, the results, and exactly where to pick up.

---

## 1. Goal

Automate a 14-year-old manual household budgeting process ("the recon"). Today the
household downloads bank CSVs, pastes them into an Excel workbook, hand-assigns a
category to each transaction, and a pivot aggregates spend by category × month.

The end state (from `project_outline.md`) has three parts:
1. **Classification model** — learn categories from the hand-labelled history.
2. **Online tool** — host on the existing Hostinger/Coolify VPS, magic-link email auth.
3. **CSV upload** — per-account upload with dedup + date/amount normalisation.

Phase 1 delivered the **model**, proven offline. Phases 2–3 are not started.

---

## 2. Source data (what we learned from the .xlsm)

`Expense model - 23052026.xlsm`, three sheets:
- **transactions** — the labelled history. Columns: `Account` (code), `Date`,
  `description` (raw bank descriptor), `Amount`, `Balance`, `List item` (e.g.
  `9 - Food/PnP`), `Index` (category id), `MONTH`, `YEAR`.
- **monthly expenes** [sic] — pivot of category × month sums, plus budgeted / average
  / allowance-factor columns. This is the analysis output to reproduce later.
- **Inputs** — 39 categories (index → name, cols G–J); month/year/account lists.

Key facts extracted:
- **41,245 usable labelled rows**, 2011–2026 (after dropping 129 uncategorised and
  33 numeric-garbage descriptions).
- **8 accounts**: SCC, WWC, BHL (Beulah home loan), JCA, JCC, TCA, TCC, SCA.
- **~39 categories**, with a long tail — several have <50 lifetime examples.
- `Balance` is mixed-type (some strings like `-13,786.53`) — coerced to float.

### The single most important insight
Categories split into two kinds, and this drives the whole design:
- **Merchant-learnable** (descriptor predicts them): Food/PnP, Food/out, Clicks, UBER,
  Petrol, Bank charges, Vodacom, Electricity, Medical, Insurance, Internet, Mortgage…
- **Discretionary / judgement** (descriptor does NOT determine them — they depend on
  household intent): `1 Tali`, `2 Simon`, `4 Going away`, `14 Joint Expenses`,
  `24 16 Beulah`, `25 Recon/Transfer`, `29 Keren`, `31/35 Once-off`, `36 Dana`,
  `27 Unexplained`, `56 Building bond release`, `99 Slant`. The same merchant can land
  in different categories depending on why the money moved.

➡️ Therefore the system **suggests + a human confirms/overrides every row** — it never
auto-files. Each confirmation becomes new training signal.

### Sparse-category tiers (from the counts)
- **Unlearnable (<50 lifetime)**: 56 Building bond release (6), 27 Unexplained (6),
  30 Car (17), 28 DSTV (20), 13 Tali Car (25), 31 Once-off-from-income (40).
- **Marginal (50–200)**: 55 Simon Race entries (50), 99 Slant (95), 23 Car Maint. (114),
  18 Alarm (119), 16 Mortgage (175), 35 Once-off-from-savings (176), 33 Beulah/Vet (177).
- Many sparse categories are either **deterministic recurring debits** (DSTV, Alarm,
  Mortgage, Internet, Vodacom — caught by rules) or **discretionary human flags**
  (Once-off, Unexplained, Slant — never auto-assigned).

---

## 3. Architecture decisions (confirmed with the user)

| Decision | Choice | Why |
|---|---|---|
| Model shape | **Two gates**: memory match → LLM fallback | Repeat-merchant signal dominates; LLM handles the long tail without training infra |
| Gate 2 model | `claude-haiku-4-5` (configurable) | High-volume, cost-sensitive classification of short descriptors |
| Discretionary categories | Kept in flat 39; model only ever *recommends* them at low confidence; human decides | They're not derivable from text |
| Sequencing | **Model first, proven offline**, then web app | De-risk the hard part before building infra |
| Data store (Phase 2) | Supabase / Postgres | Dedup queries, multi-user, aggregations; survives restarts |
| Auth (Phase 2) | Magic-link email (reuse `webanalytics` pattern), Resend | Consistent with existing stack |

User's own framing of the two gates (verbatim intent): *gate 1 decides if a transaction
matches a reasonable past sample and labels it; otherwise gate 2 (LLM) proposes a
recommended category.*

---

## 4. What was built (Phase 0 + 1)

Greenfield repo, `src/` layout, financial data gitignored.

```
src/recon/
  clean.py      clean_description() + canonical_merchant()  — shared by build AND live upload
  extract.py    xlsm -> data/transactions.parquet (labelled corpus)
  memory.py     Gate 1 index: build / lookup / hint / add / save / load + __main__ builder
  classify.py   Gate 2 LLM (structured outputs, batched, prompt-cached) + suggest_batch() orchestrator
  evaluate.py   time-split evaluation harness
data/           gitignored: transactions.parquet, memory.pkl
pyproject.toml  deps: pandas, openpyxl, pyarrow, anthropic; [web] extras for Phase 2
README.md       run instructions
```

### Gate 1 — merchant memory (`memory.py`)
A deterministic nearest-match lookup, NOT a trained classifier.
- Indexes every past transaction under **4 keys**, most-specific first:
  `account+clean_description → clean_description → account+canonical_merchant → canonical_merchant`.
- Per key stores the **category distribution** (Counter), per-category **amounts**, and up
  to 3 example raw descriptions.
- `lookup()` returns the dominant category only if `support ≥ min_support` (default 3)
  **and** `share ≥ min_share` (default 0.80); else falls through, else `None` → Gate 2.
- **Recurring-payment boost**: if the amount is within ±2% of the median historical amount
  for that merchant+category, nudge confidence and flag `recurring`.
- `add()` folds a confirmed transaction in immediately (online learning); full `build()`
  recomputes. Index persists via pickle (`data/memory.pkl`, ~41.7k keys).

### Text cleaning (`clean.py`) — robustness to drifting descriptors
- `clean_description`: lowercase → strip card prefixes (`C*`/`POS`) → strip `\d{5,}` ref
  numbers → strip trailing `ZA` → collapse whitespace. Targets the high-entropy junk
  (auth/reference numbers) that differs every transaction.
- `canonical_merchant`: more aggressive — drop punctuation, all pure-digit tokens, and
  location/filler stopwords; keep first ~3 informative tokens. The fallback that collapses
  residual noise the conservative pass leaves behind.
- The 4-level key ladder means cleaning needn't be perfect — only *one* key must converge.

### Gate 2 — LLM suggestion (`classify.py`)
- `claude-haiku-4-5` via the Anthropic SDK, **structured outputs** (`output_config.format`
  json_schema), rows **batched** (25/call), category list **prompt-cached**.
- Prompt gives descriptor + account + amount + the full category list (discretionary ones
  flagged) + sub-threshold memory matches as **hints**.
- Discretionary category guesses are **capped at 0.5 confidence** in code so they always
  surface for review.
- `suggest_batch(rows, memory, categories)` is the orchestrator: Gate 1 per row, then one
  batched Gate 2 call for the remainder.

---

## 5. Results (offline, time split: train < 2025-01-01, test ≥ 2025-01-01, 4,625 rows)

| Gate | Coverage | Accuracy |
|---|---|---|
| Gate 1 @ min_share 0.80 | 49.8% | **94.4%** |
| Gate 1 @ min_share 0.90 | ~45% | **~97%** |
| Gate 2 (LLM) | the other ~50% | ~48% top-1 on the hardest remainder |

Per-category: ~98–100% on Food/PnP, UBER, Bank charges, Mortgage, Internet, Electricity;
correctly **abstains** on ambiguous merchants (Woolworths = Food 0.75 / Transfer 0.25,
below the 0.80 bar) and routes them to review. Gate 2's lower number is expected and
acceptable — it only ever sees novel/discretionary rows, all of which a human confirms.

`min_share` is the operating-point dial (accuracy ↔ coverage); pick it once it's visible in
the review UI.

---

## 6. How to run

```bash
pip install -e .
python -m recon.extract                 # -> data/transactions.parquet
python -m recon.memory                  # -> data/memory.pkl
python -m recon.evaluate                # Gate 1 only
python -m recon.evaluate --gate2-sample 200   # + Gate 2 (uses Anthropic API)
```
`ANTHROPIC_API_KEY` read from env or `~/.env` (note: that file uses `KEY = value` with
spaces). Override the Gate 2 model with `RECON_GATE2_MODEL`.

---

## 7. Known limitations / risks to watch

- **Over-stripping in `canonical_merchant`**: drops `street`/`cape`/`town` etc., so two
  genuinely different branches can collapse to one key. Harmless so far (branch rarely
  changes category) but the main place Gate 1 could mis-fire — watch as new CSVs arrive.
- **Sub-5-digit codes** survive `clean_description` (threshold is `\d{5,}` to avoid eating
  amounts); only removed at the `canonical_merchant` level. The two levels can disagree by
  design.
- **Garbled/truncated merchant tokens** (`SANDTON`→`andton`) don't normalise to the clean
  form; they match other identical garbles only.
- **Gate 2 cost/latency** is real per-uncovered-row; mitigated by Gate 1 catching ~half and
  by batching + prompt caching. Consider the Batches API for bulk back-classification.
- Cleaning is **not yet configurable** — thresholds/stopwords are constants; easy to expose.

---

## 8. Next iteration — where to pick up

### Phase 2 — web app (FastAPI on Coolify)
- Per `DEPLOY_NEW_SERVICE.md`: Dockerfile at root, `GET /healthz`, single EXPOSE, stdout
  logs, secrets as locked env vars, Resend for email, domain `recon.slantdata.co.za`.
- Magic-link auth ported from the `webanalytics` repo (not local — fetch at build time),
  email allowlist (2 users).
- Supabase/Postgres schema: `accounts`, `categories`, `transactions` (incl.
  `clean_description`, `canonical_merchant`, `suggested_category_id`,
  `suggestion_source` gate1|gate2, `confidence`, `confirmed_by`, **`dedup_hash`**).
  Bulk-load the xlsm history as the seed corpus / initial memory.
- **Review queue** ordered by uncertainty (Gate 2 / low confidence first — active learning);
  show suggestion source + matched examples / LLM rationale; **every category overridable**.
- **Monthly view** reproducing the `monthly expenes` pivot via SQL GROUP BY.
- Memory refresh: `add()` on confirm (online) + periodic full `build()`.

### Phase 3 — CSV upload + dedup
- Upload form: file + **account selector** (8 accounts) + optional statement date.
- **Per-account parser profiles** (each bank: different column order / date format /
  debit-credit sign) → normalise to (date, description, amount, balance).
- **Dedup** via `dedup_hash = sha1(account, date, amount, clean_description)`.
- Flow: upload → parse → clean → dedup → `suggest_batch()` → review queue.

### Open items the user must provide
- Supabase: run the MCP OAuth step; choose project/region.
- The two allowlisted login emails.
- **One real sample CSV per active account** — needed to build Phase 3 parser profiles.
  (Phase 3 parsers can be built from these without standing up the server.)
- Decide whether the xlsm stays source-of-truth during transition or is retired.

### Cheap model improvements to try next
- Make `clean.py` thresholds/stopwords configurable; re-run `evaluate` to measure.
- Add an explicit **recurring-subscription detector** report (it's currently only a
  confidence boost inside lookup).
- Feed Gate 2 nearest **k examples** as few-shot (currently a compact distribution hint).
- Consider an **abstain/route metric** dashboard so the review burden is visible.

---

## 9. Reference

- Approved plan: `~/.claude/plans/read-project-outline-md-and-develop-calm-turtle.md`
- Deploy contract: `DEPLOY_NEW_SERVICE.md` (now in `docs/`)
- Outline: `project_outline.md` (now in `docs/`)
- Pipeline docs: `../README.md`

> Note: this is a historical Phase 1 handoff (archive). For current status and next
> steps see `../PROJECT_SUMMARY.md`; the codebase has moved well past Phase 1.
