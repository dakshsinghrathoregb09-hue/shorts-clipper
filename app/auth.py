"""Single-person login: password from an env var and a signed session cookie.

Required environment variables:
  APP_PASSWORD   the password the owner types on the login page (8+ characters)
  SESSION_SECRET a long random value used to sign the session cookie (32+ characters)
Optional:
  COOKIE_SECURE  "auto" (default), "1" or "0". "auto" marks the cookie Secure on HTTPS.

If the variables are missing or too short, login fails closed: nobody can log in
and the login page shows what must be set on the server.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import os
import time
from collections import defaultdict
from urllib.parse import parse_qs

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from . import config

COOKIE_NAME = "shorts_session"
SESSION_MAX_AGE = 30 * 24 * 3600  # 30 days
MIN_PASSWORD_LENGTH = 8
MIN_SECRET_LENGTH = 32
MAX_FAILURES = 10
FAILURE_WINDOW = 600  # seconds

LOGIN_HTML = config.STATIC_DIR / "login.html"
router = APIRouter()
_failures: dict[str, list[float]] = defaultdict(list)


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

def _password() -> str:
    return os.environ.get("APP_PASSWORD", "")


def _secret() -> str:
    return os.environ.get("SESSION_SECRET", "")


def config_problem() -> str | None:
    """Return a message when login is not set up correctly on the server."""
    password, secret = _password(), _secret()
    if not password and not secret:
        return "Login is not set up yet. Set APP_PASSWORD and SESSION_SECRET on the server, then restart the app."
    if len(password) < MIN_PASSWORD_LENGTH:
        return (
            f"APP_PASSWORD is missing or shorter than {MIN_PASSWORD_LENGTH} characters. "
            "Set a longer password on the server, then restart the app."
        )
    if len(secret) < MIN_SECRET_LENGTH:
        return (
            f"SESSION_SECRET is missing or shorter than {MIN_SECRET_LENGTH} characters. "
            "Set a long random value on the server, then restart the app."
        )
    return None


def is_configured() -> bool:
    return config_problem() is None


# ---------------------------------------------------------------------------
# Signed session token
# ---------------------------------------------------------------------------

def _signing_key() -> bytes:
    # The key uses both the secret and the password, so changing either one
    # logs out every old session.
    material = b"shorts-clipper-session:" + _password().encode("utf-8")
    return hmac.new(_secret().encode("utf-8"), material, hashlib.sha256).digest()


def _sign(payload: str) -> str:
    digest = hmac.new(_signing_key(), payload.encode("utf-8"), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def make_session_token(now: float | None = None) -> str:
    expires = int((time.time() if now is None else now) + SESSION_MAX_AGE)
    payload = f"owner.{expires}"
    return f"{payload}.{_sign(payload)}"


def verify_session_token(token: str | None, now: float | None = None) -> bool:
    if not token or not is_configured():
        return False
    try:
        user, expires, signature = token.split(".")
        if user != "owner":
            return False
        if not hmac.compare_digest(signature, _sign(f"{user}.{expires}")):
            return False
        return int(expires) > (time.time() if now is None else now)
    except Exception:
        return False


def is_logged_in(request: Request) -> bool:
    return verify_session_token(request.cookies.get(COOKIE_NAME))


def check_password(candidate: str) -> bool:
    expected = _password()
    if not expected or config_problem() is not None:
        return False
    return hmac.compare_digest(candidate.encode("utf-8"), expected.encode("utf-8"))


# ---------------------------------------------------------------------------
# Simple failed-login limit (per client address, kept in memory)
# ---------------------------------------------------------------------------

def reset_rate_limit() -> None:
    _failures.clear()


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _recent_failures(ip: str, now: float | None = None) -> list[float]:
    now = time.time() if now is None else now
    kept = [stamp for stamp in _failures.get(ip, []) if now - stamp < FAILURE_WINDOW]
    if kept:
        _failures[ip] = kept
    else:
        _failures.pop(ip, None)
    return kept


def too_many_failures(ip: str, now: float | None = None) -> bool:
    return len(_recent_failures(ip, now)) >= MAX_FAILURES


def record_failure(ip: str, now: float | None = None) -> None:
    _failures[ip].append(time.time() if now is None else now)


# ---------------------------------------------------------------------------
# Pages and routes
# ---------------------------------------------------------------------------

def _cookie_secure(request: Request) -> bool:
    mode = os.environ.get("COOKIE_SECURE", "auto").strip().lower()
    if mode in ("0", "false", "no", "off"):
        return False
    if mode in ("1", "true", "yes", "on"):
        return True
    forwarded = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    if forwarded:
        return forwarded == "https"
    return request.url.scheme == "https"


def _render_login(error: str = "", notice: str = "", status_code: int = 200) -> HTMLResponse:
    error_block = f'<p class="form-error" role="alert">{html.escape(error)}</p>' if error else ""
    notice_block = f'<p class="note setup-note">{html.escape(notice)}</p>' if notice else ""
    page = LOGIN_HTML.read_text(encoding="utf-8")
    page = page.replace("{{error_block}}", error_block).replace("{{notice_block}}", notice_block)
    return HTMLResponse(page, status_code=status_code, headers={"Cache-Control": "no-store"})


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request) -> HTMLResponse:
    problem = config_problem()
    if problem is None and is_logged_in(request):
        return RedirectResponse("/", status_code=303)
    return _render_login(notice=problem or "")


@router.post("/login")
async def login_submit(request: Request) -> HTMLResponse:
    problem = config_problem()
    if problem is not None:
        return _render_login(notice=problem, status_code=503)

    ip = _client_ip(request)
    if too_many_failures(ip):
        return _render_login(
            error="Too many wrong tries. Wait a few minutes and try again.", status_code=429
        )

    body = (await request.body()).decode("utf-8", errors="ignore")
    password = parse_qs(body).get("password", [""])[0]
    if not check_password(password):
        record_failure(ip)
        return _render_login(error="Wrong password. Try again.", status_code=401)

    _failures.pop(ip, None)
    response = RedirectResponse("/", status_code=303)
    response.set_cookie(
        COOKIE_NAME,
        make_session_token(),
        max_age=SESSION_MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=_cookie_secure(request),
        path="/",
    )
    return response


@router.post("/logout")
def logout() -> RedirectResponse:
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(COOKIE_NAME, path="/")
    return response
