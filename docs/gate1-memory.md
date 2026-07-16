# Gate 1 memory & the recategorisation risk

A reference for the most subtle part of the design: how the merchant-memory index
works, why *correcting* an already-confirmed transaction can quietly poison it, and
how the rebuild-from-DB path contains that.

Code: `src/recon/memory.py` (the index), `src/recon/web/service.py` (learn /
rebuild), `src/recon/web/rebuild.py` (CLI).

---

## 1. What Gate 1 memory *is*

Not a trained model — a **lookup index over your confirmed history**. For each past
transaction it records, per merchant, a **tally of which categories that merchant
landed in**. A new transaction is auto-labelled only if its merchant's tally is both
deep enough and lopsided enough; otherwise Gate 1 abstains and the row goes to Gate 2
(the LLM) for a suggestion a human confirms.

The tally *is* the confidence. Nothing is learned by gradient descent; it's counting.

---

## 2. The 4-key ladder

Bank descriptors are noisy — reference numbers, locations, card prefixes all vary run
to run. So each transaction is indexed under **four keys**, most-specific first, and
lookup tries them in that order (`src/recon/memory.py`, `_LEVELS`):

```
1. account + clean_description      most specific
2. clean_description
3. account + canonical_merchant
4. canonical_merchant               most general
```

`clean_description` and `canonical_merchant` come from `src/recon/clean.py`:

| Raw descriptor | clean_description | canonical_merchant |
|---|---|---|
| `C*WOOLWORTHS MILNER ROADRONDEBOSCH ZA 74922…` | `woolworths milner roadrondebosch` | `woolworths milner` |
| `UBER SA HELP.UBER.COM JOHANNESBURG 74122…` | `uber sa help.uber.com johannesburg` | `uber sa help` |

**Why four keys.** The most-specific key that has enough history wins. If the exact
descriptor+account has been seen enough, great; if not, we fall back to the bare
descriptor, then to the account+merchant token, then the merchant token alone. Cleaning
needn't be perfect — only **one** rung of the ladder has to converge.

Under each key we store:
- a `Counter` of `category_id` → count (the **distribution**),
- the **amounts** seen per category (for the recurring-payment check),
- up to 3 example raw descriptions (for the review UI).

---

## 3. Lookup: when does it auto-label?

`lookup()` (`src/recon/memory.py`) walks the ladder and, at the first key that has any
history, checks two thresholds:

- **support** = total transactions tallied at that key ≥ `min_support` (**3**)
- **share** = the dominant category's fraction of that tally ≥ `min_share` (**0.80**)

Pass both → return that category with `confidence = share`. Fail either → keep walking;
if no rung qualifies → `None` → Gate 2.

### Example A — clean auto-label
`PICK N PAY` on account WWC, tally at key `(WWC, "pick n pay …")`:

```
{ Food/PnP: 47 }
support = 47 ≥ 3   share = 47/47 = 1.00 ≥ 0.80   → Food/PnP @ 1.00  ✓ auto
```

### Example B — abstain (ambiguous merchant)
`WOOLWORTHS` splits between groceries and money moved to a linked account:

```
{ Food/PnP: 30, 25 Recon/Transfer: 10 }
support = 40 ≥ 3   share = 30/40 = 0.75 < 0.80   → abstain → Gate 2
```

This is the system working as intended — it *routes uncertainty to a human* instead of
guessing.

### Example C — not enough history yet
A merchant seen twice:

```
{ Clicks: 2 }
support = 2 < 3   → abstain → Gate 2   (until a 3rd confirmation arrives)
```

### Example D — fall through the ladder
`UBER *TRIP 8843` on account SCC. The exact descriptor is novel (rung 1 empty), but the
merchant token `uber` has plenty of history on that account:

```
rung 1  (SCC, "uber *trip")     → empty, skip
rung 3  (SCC, "uber")           → { UBER: 20 }  support 20, share 1.00  → UBER @ 1.00 ✓
```

### The recurring-payment nudge
If the amount is within ±2% of the median historical amount for that merchant+category
(and there are ≥3 samples), `recurring=True` and confidence gets a small +0.05 bump
(capped at 1.0). This is what makes fixed monthly bills — Mortgage, Vodacom, Alarm —
extra sticky:

```
Mortgage tally { 16 Mortgage: 18 }, historical amounts ≈ −41,726 each
new debit −41,726  → within ±2% → recurring → confidence 0.95 → 1.00
```

---

## 4. Updating memory: `add()` is append-only

When you confirm a row, `service.learn()` calls `memory.add()`, which **increments by
one** the counter for that merchant→category across all applicable keys, appends the
amount, and re-saves the pickle. It's the live, fast path — no rebuild needed.

> **The catch:** `add()` can only ever **increment**. There is no `remove()` and no
> decrement. Memory only grows.

For a **brand-new confirmation** that is exactly correct. The trouble is what happens
when you **change your mind about a row you already confirmed** — which the Transactions
page and bulk-edit now let you do.

---

## 5. The recategorisation risk — worked examples

### Example 1 — a single correction
`SPAR` on WWC, confirmed 3× as **Food/PnP**:

```
memory: { Food/PnP: 3 }     share 1.00 → auto-labels Food/PnP
```

You realise one of those was actually a **Recon/Transfer** and fix it on the
Transactions page. The DB row flips; `learn()` fires `add(Recon/Transfer)`. But the old
Food vote is never removed:

```
DB truth:   Food/PnP × 2, Recon/Transfer × 1   → share Food = 0.67  (should ABSTAIN)
memory:     { Food/PnP: 3, Recon/Transfer: 1 } → share Food = 0.75  (still auto-labels Food ✗)
```

Memory now **disagrees with the DB**. It keeps confidently auto-filing Food when the
corrected reality says "not sure — review it."

### Example 2 — a correction that *should* flip the winner
`YOCO *THE COFFEE BAR`, confirmed 4× as **Food/out**, then you reclassify **three** of
them as **14 Joint Expenses** (turns out a housemate was repaying you):

```
DB truth:   Food/out × 1, Joint × 3        → winner should be Joint @ 0.75
memory:     { Food/out: 4, Joint: 3 }      → winner still Food/out @ 0.57
```

Now memory not only has the wrong confidence — it has the **wrong dominant category**.
Gate 1 either abstains when it shouldn't, or (with more Food history) keeps suggesting
the category you explicitly moved away from.

### Example 3 — bulk `set_category` on already-confirmed rows
Bulk edit is the fastest way to accumulate drift. Say `TAKEALOT` has 20 confirmations as
**Gifts**; you select 15 of them and bulk-set to **31 Once-off**:

```
DB truth:   Gifts × 5, Once-off × 15
memory:     { Gifts: 20, Once-off: 15 }    ← 20 stale Gifts votes, not 5
```

memory says Gifts 0.57 / Once-off 0.43; DB says Gifts 0.25 / Once-off 0.75. A single
bulk action flipped the truth but memory barely moved.

### Example 4 — silent accumulation over time
Each of the above leaves 1–15 stale votes behind. None of it errors. After a few months
of tidying up categories, the index is a **superset of every category a merchant was
*ever* tentatively assigned**, weighted by how many times you changed your mind — not by
what's actually true now. Suggestions get subtly, steadily worse, and there's no alarm.

### Example 5 — the recurring stats drift too
`add()` also appends the amount. Correct a −350 transaction from Food to Transfer and the
−350 stays in Food's amount list **and** joins Transfer's. The median-amount check that
powers the recurring nudge is now computed over polluted samples, so a bill can read as
"recurring" for a category it no longer belongs to.

---

## 6. The fix: DB is truth, memory is a derived cache

`build_memory_from_db()` (`src/recon/web/service.py`) discards the pickle and **rebuilds
the whole index from the current confirmed rows** (`category_id IS NOT NULL`). Because it
reads DB truth fresh, stale votes cannot exist. Re-running every example above yields the
DB-truth tally exactly:

```
Example 1 after rebuild:  { Food/PnP: 2, Recon/Transfer: 1 }   → 0.67 → abstains ✓
Example 2 after rebuild:  { Food/out: 1, Joint: 3 }            → Joint @ 0.75 ✓
Example 3 after rebuild:  { Gifts: 5, Once-off: 15 }           → Once-off @ 0.75 ✓
```

So the model is two-speed:

| Path | When | Property |
|---|---|---|
| `add()` on confirm | every confirmation (live) | fast, correct for *new* rows, **append-only → drifts on corrections** |
| **rebuild** | after corrections / bulk edits, or scheduled | reconciles memory to DB truth; **idempotent**, ~1–2 s over ~42k keys |

Trigger a rebuild via the **"↻ Rebuild Gate 1 memory"** button on the Transactions page,
or `python -m recon.web.rebuild`.

This is why the plan's guiding principle is *"the DB is the source of truth; `memory.pkl`
is a derived cache; no feature should make the pickle the only home for a fact,"* and why
**rebuild-from-DB (Foundation A) had to ship before** the Transactions page and bulk-edit
— those are the features that make corrections easy, so the reconciler had to exist first.

---

## 7. Operational discipline

- **Confirm freely.** New confirmations never drift — no action needed.
- **After correcting already-confirmed rows** (single or bulk `set_category`), click
  **Rebuild Gate 1 memory** once. That is the entire discipline.
- **If Gate 1 ever feels stale** — suggesting a category you've been moving away from —
  a rebuild is the reset button.

### Making it automatic (optional, not yet wired)
Two ways to remove the manual step:
1. **Auto-rebuild on correction** — detect when a confirm changes a row that was
   *already* confirmed (as opposed to a fresh one) and rebuild then. Simple; cost is a
   ~1–2 s rebuild on each correction (or a debounced one).
2. **Scheduled rebuild** — run `recon.web.rebuild` nightly alongside the backup
   (`recon.web.backup`). Bounds drift to at most a day regardless of what was edited.

Until one of those is in place, the rebuild is manual by design — cheap, safe, and
idempotent, so running it "just in case" never hurts.
