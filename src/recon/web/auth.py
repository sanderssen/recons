"""Stateless magic-link auth.

No sessions/tokens table: both the login link and the session cookie are signed,
expiring tokens (``itsdangerous``). A login link carries the email signed with a
short max-age; clicking it mints a long-lived signed session cookie. Access is
gated by an email allowlist (``ALLOWED_EMAILS``).

Local dev: with no allowlist set, ``DEV_LOGIN`` is on and the login form logs you
straight in without sending email (no Resend key needed).
"""

from __future__ import annotations

import httpx
from fastapi import Request
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from recon.web import config

COOKIE_NAME = "recon_session"
_SESSION_SALT = "recon-session"
_MAGIC_SALT = "recon-magic-link"


def _serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(config.SESSION_SECRET)


def is_allowed(email: str) -> bool:
    """An email may log in if it's on the allowlist (or the list is empty in dev)."""
    email = email.strip().lower()
    if not config.ALLOWED_EMAILS:
        return True
    return email in config.ALLOWED_EMAILS


# --- magic-link tokens -----------------------------------------------------
def make_magic_token(email: str) -> str:
    return _serializer().dumps(email.strip().lower(), salt=_MAGIC_SALT)


def read_magic_token(token: str) -> str | None:
    try:
        return _serializer().loads(token, salt=_MAGIC_SALT, max_age=config.MAGIC_LINK_MAX_AGE)
    except (BadSignature, SignatureExpired):
        return None


# --- session cookie --------------------------------------------------------
def make_session(email: str) -> str:
    return _serializer().dumps(email.strip().lower(), salt=_SESSION_SALT)


def read_session(cookie: str | None) -> str | None:
    if not cookie:
        return None
    try:
        return _serializer().loads(cookie, salt=_SESSION_SALT, max_age=config.SESSION_MAX_AGE)
    except (BadSignature, SignatureExpired):
        return None


def current_user(request: Request) -> str | None:
    """FastAPI dependency: the logged-in email, or None. Still allowlist-gated in
    case the list shrank after a cookie was issued."""
    email = read_session(request.cookies.get(COOKIE_NAME))
    if email and is_allowed(email):
        return email
    return None


# --- outbound email --------------------------------------------------------
def send_magic_link(email: str, link: str) -> None:
    """Email the login link via Resend. Raises on API failure so the caller can
    surface it. In dev (no key) this is never called — the form bypasses it."""
    if not config.RESEND_API_KEY:
        raise RuntimeError("RESEND_API_KEY not configured")
    resp = httpx.post(
        "https://api.resend.com/emails",
        headers={"Authorization": f"Bearer {config.RESEND_API_KEY}"},
        json={
            "from": config.EMAIL_FROM,
            "to": [email],
            "subject": "Your Recon login link",
            "html": (
                f'<p>Click to sign in to Recon:</p>'
                f'<p><a href="{link}">{link}</a></p>'
                f"<p>This link expires in {config.MAGIC_LINK_MAX_AGE // 60} minutes.</p>"
            ),
        },
        timeout=15,
    )
    resp.raise_for_status()
