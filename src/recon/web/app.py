"""FastAPI app — login, review queue, upload, monthly view.

Thin HTTP layer over ``db`` (storage), ``auth`` (magic-link), ``service`` (Gate 1
memory) and ``ingest`` (CSV). Sync handlers; FastAPI runs them in a threadpool and
``db`` keeps a connection per thread.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from recon.web import auth, config, db
from recon.web.ingest import ingest
from recon.web.service import Suggester

templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
app = FastAPI(title="Recon")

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
def confirm(request: Request, tx_id: int, category_id: int = Form(...), page: int = Form(0)):
    user = _require_user(request)
    if not user:
        return _login_redirect()
    row = db.confirm(tx_id, category_id, user)
    if row is not None:
        suggester().learn(dict(row), category_id)
    return RedirectResponse(f"/?page={page}", status_code=303)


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
def monthly(request: Request):
    user = _require_user(request)
    if not user:
        return _login_redirect()
    months, rows = db.monthly_pivot()
    totals = {m: sum(r["by_month"].get(m, 0.0) for r in rows) for m in months}
    return templates.TemplateResponse(
        request, "monthly.html",
        {"user": user, "months": months, "rows": rows, "totals": totals},
    )
