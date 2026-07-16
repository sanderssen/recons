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

from recon.web import auth, charts, config, db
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
def review(request: Request, page: int = 0):
    user = _require_user(request)
    if not user:
        return _login_redirect()
    per_page = 50
    rows = db.review_queue(limit=per_page, offset=page * per_page)
    return templates.TemplateResponse(
        request, "review.html",
        {
            "user": user, "rows": rows, "page": page,
            "per_page": per_page, "categories": db.category_rows(),
            "discretionary": db.discretionary_ids(), "stats": db.stats(),
            "queue_count": db.queue_count(),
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
def monthly(request: Request, window: str = "13"):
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
    view_rows.sort(key=lambda x: x["total"])  # biggest spend (most negative) first

    col_totals = {m: sum(r["by_month"].get(m, 0.0) for r in view_rows) for m in months}
    grand_total = sum(col_totals.values())
    # For heat shading: largest single-cell expense magnitude on display.
    heat_max = max((abs(v) for r in view_rows for v in r["by_month"].values()
                    if v and abs(v)), default=1.0)
    return templates.TemplateResponse(
        request, "monthly.html",
        {"user": user, "months": months, "rows": view_rows, "col_totals": col_totals,
         "grand_total": grand_total, "heat_max": heat_max, "window": window,
         "n_all": len(months_all), "budgets": db.budgets()},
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
                 category_id: str = "", date_from: str = "", date_to: str = "",
                 status: str = "all", source: str = "", page: int = 0):
    user = _require_user(request)
    if not user:
        return _login_redirect()
    f = {"q": q, "account": account, "category_id": category_id,
         "date_from": date_from, "date_to": date_to, "status": status, "source": source}
    per_page = 100
    rows = db.search_transactions(f, limit=per_page, offset=page * per_page)
    total = db.count_transactions(f)
    # Query string of the active filters (no page) — for pagination + confirm's `next`.
    qs = urlencode({k: v for k, v in f.items() if v and not (k == "status" and v == "all")})
    return templates.TemplateResponse(
        request, "transactions.html",
        {
            "user": user, "rows": rows, "total": total, "page": page,
            "per_page": per_page, "filters": f, "qs": qs,
            "categories": db.category_rows(), "discretionary": db.discretionary_ids(),
            "accounts": db.accounts(), "queue_count": db.queue_count(),
        },
    )
