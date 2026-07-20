"""FastAPI app — login, review queue, upload, monthly view.

Thin HTTP layer over ``db`` (storage), ``auth`` (magic-link), ``service`` (Gate 1
memory) and ``ingest`` (CSV). Sync handlers; FastAPI runs them in a threadpool and
``db`` keeps a connection per thread.
"""

from __future__ import annotations

from pathlib import Path

from urllib.parse import urlencode

from fastapi import FastAPI, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from recon.web import auth, charts, config, db, recon_match
from recon.web.ingest import ingest
from recon.web.service import Suggester

_here = Path(__file__).parent
templates = Jinja2Templates(directory=str(_here / "templates"))
app = FastAPI(title="Recon")
app.mount("/static", StaticFiles(directory=str(_here / "static")), name="static")

_suggester: Suggester | None = None


def suggester() -> Suggester:
    global _suggester
    if _suggester is None:
        _suggester = Suggester()
    return _suggester


@app.on_event("startup")
def _startup() -> None:
    db.init_db()


# --- helpers ---------------------------------------------------------------
def _require_user(request: Request) -> str | None:
    return auth.current_user(request)


def _login_redirect() -> RedirectResponse:
    return RedirectResponse("/login", status_code=303)


# --- health ----------------------------------------------------------------
@app.get("/healthz")
def healthz() -> dict:
    return {"status": "ok"}


# --- auth ------------------------------------------------------------------
@app.get("/login", response_class=HTMLResponse)
def login_form(request: Request, sent: int = 0, error: str = ""):
    return templates.TemplateResponse(
        request, "login.html",
        {"sent": sent, "error": error, "dev_login": config.DEV_LOGIN},
    )


@app.post("/login")
def login_submit(request: Request, email: str = Form(...)):
    email = email.strip().lower()
    if not auth.is_allowed(email):
        return templates.TemplateResponse(
            request, "login.html",
            {"sent": 0, "error": "That email isn't on the allowlist.",
             "dev_login": config.DEV_LOGIN},
            status_code=403,
        )
    # Dev shortcut: skip email, log straight in.
    if config.DEV_LOGIN:
        resp = RedirectResponse("/", status_code=303)
        _set_session(resp, email)
        return resp
    token = auth.make_magic_token(email)
    auth.send_magic_link(email, f"{config.BASE_URL}/auth?token={token}")
    return RedirectResponse("/login?sent=1", status_code=303)


@app.get("/auth")
def auth_callback(token: str):
    email = auth.read_magic_token(token)
    if not email or not auth.is_allowed(email):
        return RedirectResponse("/login?error=Link+invalid+or+expired", status_code=303)
    resp = RedirectResponse("/", status_code=303)
    _set_session(resp, email)
    return resp


@app.get("/logout")
def logout():
    resp = RedirectResponse("/login", status_code=303)
    resp.delete_cookie(auth.COOKIE_NAME)
    return resp


def _set_session(resp: Response, email: str) -> None:
    resp.set_cookie(
        auth.COOKIE_NAME,
        auth.make_session(email),
        max_age=config.SESSION_MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=config.BASE_URL.startswith("https"),
    )


# --- review queue ----------------------------------------------------------
@app.get("/", response_class=HTMLResponse)
def review(request: Request, page: int = 0, sort: str = "", dir: str = "asc"):
    user = _require_user(request)
    if not user:
        return _login_redirect()
    if sort not in db.REVIEW_SORT_COLUMNS:
        sort = ""  # default = most-uncertain-first
    dir = "asc" if str(dir).lower() == "asc" else "desc"
    per_page = 50
    rows = db.review_queue(limit=per_page, offset=page * per_page, sort=sort, direction=dir)
    return templates.TemplateResponse(
        request, "review.html",
        {
            "user": user, "rows": rows, "page": page,
            "per_page": per_page, "categories": db.category_rows(),
            "discretionary": db.discretionary_ids(), "stats": db.stats(),
            "queue_count": db.queue_count(), "sort": sort, "dir": dir,
        },
    )


@app.post("/confirm/{tx_id}")
def confirm(request: Request, tx_id: int, category_id: int = Form(...),
            next: str = Form("/")):
    """Confirm/override one transaction's category. Used by both the review queue
    and the transactions page; ``next`` is where to return (preserves filters)."""
    user = _require_user(request)
    if not user:
        return _login_redirect()
    row = db.confirm(tx_id, category_id, user)
    if row is not None:
        suggester().learn(dict(row), category_id)
    return RedirectResponse(next or "/", status_code=303)


@app.post("/confirm-bulk")
def confirm_bulk(request: Request, ids: list[int] = Form(default=[]),
                 mode: str = Form("as_suggested"), category_id: int | None = Form(None),
                 next: str = Form("/")):
    """Confirm many rows at once — 'as_suggested' (accept each row's pick) or
    'set_category' (force all to one). Learns the confirmed rows into memory."""
    user = _require_user(request)
    if not user:
        return _login_redirect()
    cid = category_id if mode == "set_category" else None
    rows = db.confirm_bulk(ids, mode, cid, user)
    if rows:
        suggester().learn_many([dict(r) for r in rows])
    return RedirectResponse(next or "/", status_code=303)


@app.post("/admin/rebuild-memory")
def rebuild_memory(request: Request, next: str = Form("/transactions")):
    """Recompute the Gate 1 index from confirmed DB rows (propagates corrections)."""
    if not _require_user(request):
        return _login_redirect()
    suggester().rebuild()
    return RedirectResponse(next or "/transactions", status_code=303)


# --- upload ----------------------------------------------------------------
@app.get("/upload", response_class=HTMLResponse)
def upload_form(request: Request, result: str = ""):
    user = _require_user(request)
    if not user:
        return _login_redirect()
    return templates.TemplateResponse(
        request, "upload.html",
        {"user": user, "accounts": db.accounts(), "result": result},
    )


@app.post("/upload")
async def upload_submit(request: Request, account: str = Form(...), file: UploadFile = Form(...)):
    user = _require_user(request)
    if not user:
        return _login_redirect()
    content = (await file.read()).decode("utf-8-sig", errors="replace")
    batch = f"{account}:{file.filename}"
    try:
        summary = ingest(content, account, batch, suggester())
    except ValueError as e:
        return RedirectResponse(f"/upload?result=error: {e}", status_code=303)
    msg = (f"{summary['inserted']} added, {summary['duplicates']} duplicates skipped "
           f"(of {summary['parsed']} parsed)")
    return RedirectResponse(f"/upload?result={msg}", status_code=303)


# --- monthly view ----------------------------------------------------------
@app.get("/monthly", response_class=HTMLResponse)
def monthly(request: Request, window: str = "13", sort: str = "total", dir: str = "asc"):
    user = _require_user(request)
    if not user:
        return _login_redirect()
    months_all, rows = db.monthly_pivot()
    # Window to the most recent N months (default 13) — the full history is ~170
    # columns. window=all shows everything.
    if window == "all" or not months_all:
        months = months_all
    else:
        n = max(1, int(window))
        months = months_all[-n:]

    # Recompute per-category total/avg over the *displayed* window; drop rows with
    # no activity in it. Amounts are stored signed (negative = money out); the view
    # shows spend as positive magnitudes, so negate at presentation.
    view_rows = []
    for r in rows:
        total = sum(r["by_month"].get(m, 0.0) for m in months)
        if not any(m in r["by_month"] for m in months):
            continue
        view_rows.append({**r, "total": total, "avg": total / len(months) if months else 0.0})
    # Default: biggest spend (most negative total) first. The Category header toggles
    # to category-index order (asc/desc).
    dir = "asc" if str(dir).lower() == "asc" else "desc"
    if sort == "category":
        view_rows.sort(key=lambda x: x["category_id"], reverse=(dir == "desc"))
    else:
        sort = "total"
        view_rows.sort(key=lambda x: x["total"])

    col_totals = {m: sum(r["by_month"].get(m, 0.0) for r in view_rows) for m in months}
    grand_total = sum(col_totals.values())
    # For heat shading: largest single-cell expense magnitude on display.
    heat_max = max((abs(v) for r in view_rows for v in r["by_month"].values()
                    if v and abs(v)), default=1.0)
    return templates.TemplateResponse(
        request, "monthly.html",
        {"user": user, "months": months, "rows": view_rows, "col_totals": col_totals,
         "grand_total": grand_total, "heat_max": heat_max, "window": window,
         "n_all": len(months_all), "budgets": db.budgets(),
         "sort": sort, "dir": dir},
    )


# --- recon / transfer reconciliation ---------------------------------------
# Sort keys for the month's Recon table (client's manual method: sort by abs value
# so equal magnitudes sit adjacent and pairs are obvious). Keyed to display fields.
def _bond_residual(month_rows: list[dict]) -> dict:
    """The mortgage residual = bond DEBIT ORDER + INTEREST (signed sum). This is what
    Recon is *expected* to net to once every transfer pair cancels out. Identified by
    description within the one account that carries both legs (the bond) — largest
    magnitude first, so the mortgage wins if smaller look-alikes exist. Returns
    {debit, interest, expected} with None when the month has no such pair tagged."""
    def up(r): return (r["raw_description"] or "").upper()
    interest = sorted((r for r in month_rows if "INTEREST" in up(r)),
                      key=lambda r: -abs(r["amount"] or 0.0))
    debit = [r for r in month_rows if "DEBIT ORDER" in up(r)]
    for il in interest:
        cand = [d for d in debit if d["account"] == il["account"]]
        if cand:
            dl = max(cand, key=lambda r: abs(r["amount"] or 0.0))
            return {"debit": dl, "interest": il,
                    "expected": (dl["amount"] or 0.0) + (il["amount"] or 0.0)}
    return {"debit": None, "interest": None, "expected": None}


_STATE_RANK = {"missing": 0, "unmatched": 1, "intended": 2, "paired": 3}
_RECON_SORT = {
    "date": lambda r: r["date"],
    "account": lambda r: r["account"],
    "description": lambda r: r["raw_description"],
    "amount": lambda r: r["amount"],
    "abs": lambda r: r["abs"],
    "status": lambda r: (_STATE_RANK[r["state"]], r["abs"]),  # problems first, by size
}


@app.get("/recon", response_class=HTMLResponse)
def recon(request: Request, month: str = "", sort: str = "abs", dir: str = "desc"):
    """Reconcile the Recon/Transfer category for one month: pair opposite-sign,
    equal-magnitude legs; surface the unpaired ('lonely') ones with candidate
    partners from other categories to re-tag."""
    user = _require_user(request)
    if not user:
        return _login_redirect()

    all_months = db.recon_months()
    if not all_months:
        return templates.TemplateResponse(
            request, "recon.html",
            {"user": user, "months": [], "month": "", "rows": [], "lonely": [],
             "queue_count": db.queue_count()},
        )
    if month not in all_months:
        month = all_months[-1]
    idx = all_months.index(month)
    prev_month = all_months[idx - 1] if idx > 0 else ""
    next_month = all_months[idx + 1] if idx < len(all_months) - 1 else ""

    # Pair across the whole history (a partner can fall in an adjacent month),
    # then show only the selected month's legs.
    all_recon = db.recon_rows()
    partner = recon_match.pair_transfers(all_recon)
    month_rows = [dict(r) for r in all_recon if r["date"][:7] == month]

    # Classify each leg. Paired = its partner is already in Recon. Otherwise its
    # state depends on what opposite-magnitude candidates exist within ±3 days:
    #   missing   — an unreviewed (pending) candidate exists → a real transfer leg
    #               that likely just wasn't tagged into Recon yet. Actionable.
    #   intended  — the only candidates are already booked in a real category
    #               (mortgage-style, e.g. the JCA mortgage expense): this leg is
    #               the intended residual, NOT an error. Booked candidates stay
    #               movable, but with a warning (moving removes them from Monthly).
    #   unmatched — no opposite-magnitude candidate at all (e.g. the bond interest);
    #               shown neutrally, no suggestion.
    disp = []
    for r in month_rows:
        p = partner.get(r["id"])
        row = {**r, "abs": abs(r["amount"] or 0.0), "matched": p is not None,
               "partner": p, "pending": [], "booked": []}
        if p is None:
            lo, hi = recon_match.window_bounds(r["date"])
            cands = [dict(c) for c in db.recon_candidates(r["amount"], lo, hi)]
            row["pending"] = [c for c in cands if c["category_id"] is None]
            row["booked"] = [c for c in cands if c["category_id"] is not None]
            row["state"] = ("missing" if row["pending"]
                            else "intended" if row["booked"] else "unmatched")
        else:
            row["state"] = "paired"
        disp.append(row)

    key = _RECON_SORT.get(sort, _RECON_SORT["abs"])
    if sort not in _RECON_SORT:
        sort = "abs"
    dir = "asc" if str(dir).lower() == "asc" else "desc"
    disp.sort(key=key, reverse=(dir == "desc"))

    # Unpaired legs for the review section, most-actionable first (missing → then
    # unmatched → intended residual last), largest amounts first within each.
    lonely = sorted((r for r in disp if not r["matched"]),
                    key=lambda r: (_STATE_RANK[r["state"]], -r["abs"]))

    net = sum(r["amount"] or 0.0 for r in month_rows)
    bond = _bond_residual(month_rows)
    counts = {"paired": 0, "missing": 0, "intended": 0, "unmatched": 0}
    for r in disp:
        counts[r["state"]] += 1
    return templates.TemplateResponse(
        request, "recon.html",
        {
            "user": user, "months": all_months, "month": month,
            "prev_month": prev_month, "next_month": next_month,
            "rows": disp, "lonely": lonely, "net": net, "bond": bond,
            "counts": counts,
            "categories": db.category_rows(), "discretionary": db.discretionary_ids(),
            "recon_cat": db.RECON_CATEGORY_ID,
            "sort": sort, "dir": dir, "queue_count": db.queue_count(),
        },
    )


# --- budgets ---------------------------------------------------------------
@app.get("/budgets", response_class=HTMLResponse)
def budgets_form(request: Request, saved: int = 0):
    user = _require_user(request)
    if not user:
        return _login_redirect()
    return templates.TemplateResponse(
        request, "budgets.html",
        {"user": user, "categories": db.category_rows(), "budgets": db.budgets(),
         "saved": saved, "queue_count": db.queue_count()},
    )


@app.post("/budgets")
async def budgets_save(request: Request):
    user = _require_user(request)
    if not user:
        return _login_redirect()
    form = await request.form()
    for c in db.category_rows():
        raw = str(form.get(f"budget_{c['id']}", "")).strip().replace(",", "")
        if raw == "":
            continue
        try:
            mag = float(raw)
        except ValueError:
            continue
        db.set_budget(c["id"], -abs(mag))  # UI is positive spend; store signed (expense)
    return RedirectResponse("/budgets?saved=1", status_code=303)


# --- charts dashboard ------------------------------------------------------
@app.get("/charts", response_class=HTMLResponse)
def charts_dashboard(request: Request, window: str = "24"):
    user = _require_user(request)
    if not user:
        return _login_redirect()
    months_all, rows = db.monthly_pivot()
    budgets = db.budgets()
    if window == "all" or not months_all:
        months = months_all
    else:
        months = months_all[-max(1, int(window)):]

    def mag(v):  # signed stored -> positive magnitude (bars are always upward;
        return abs(v) if v else 0.0   # income categories show their size, not a negative bar

    # Headline: total spend per month (+ total budget line).
    totals = [mag(sum(r["by_month"].get(m, 0.0) for r in rows)) for m in months]
    total_budget = mag(sum(budgets.values())) or None
    headline = charts.bar_chart(months, totals, budget=total_budget, width=900, height=220)

    # Per-category small multiples, biggest spend first, only those active in window.
    cards = []
    for r in rows:
        series = [mag(r["by_month"].get(m, 0.0)) for m in months]
        if not any(series):
            continue
        total = sum(series)
        budget = mag(budgets.get(r["category_id"])) if r["category_id"] in budgets else None
        cards.append({
            "category_id": r["category_id"], "category": r["category"],
            "total": total, "avg": total / len(months) if months else 0.0,
            "budget": budget,
            "svg": charts.bar_chart(months, series, budget=budget,
                                    width=320, height=90, axis=False),
        })
    cards.sort(key=lambda c: -c["total"])

    return templates.TemplateResponse(
        request, "charts.html",
        {"user": user, "headline": headline, "cards": cards, "months": months,
         "window": window, "n_all": len(months_all), "queue_count": db.queue_count()},
    )


# --- transactions (searchable list; also the monthly drill-down target) ----
@app.get("/transactions", response_class=HTMLResponse)
def transactions(request: Request, q: str = "", account: str = "",
                 category_id: str = "", month: str = "", date_from: str = "",
                 date_to: str = "", status: str = "all", source: str = "", page: int = 0,
                 sort: str = "date", dir: str = "desc"):
    user = _require_user(request)
    if not user:
        return _login_redirect()
    f = {"q": q, "account": account, "category_id": category_id, "month": month,
         "date_from": date_from, "date_to": date_to, "status": status, "source": source}
    # Normalise sort against the allowlist so the header state matches the actual order.
    if sort not in db.SORT_COLUMNS:
        sort, dir = db.DEFAULT_SORT
    dir = "asc" if str(dir).lower() == "asc" else "desc"
    per_page = 100
    rows = db.search_transactions(f, sort=sort, direction=dir,
                                  limit=per_page, offset=page * per_page)
    total = db.count_transactions(f)
    active = {k: v for k, v in f.items() if v and not (k == "status" and v == "all")}
    # ``qs`` carries filters + current sort (for pagination + confirm's ``next``);
    # ``filter_qs`` is filters only, so column headers can set their own sort/dir.
    qs = urlencode({**active, "sort": sort, "dir": dir})
    filter_qs = urlencode(active)
    return templates.TemplateResponse(
        request, "transactions.html",
        {
            "user": user, "rows": rows, "total": total, "page": page,
            "per_page": per_page, "filters": f, "qs": qs, "filter_qs": filter_qs,
            "sort": sort, "dir": dir,
            "categories": db.category_rows(), "discretionary": db.discretionary_ids(),
            "accounts": db.accounts(), "months": db.transaction_months(),
            "queue_count": db.queue_count(),
        },
    )
