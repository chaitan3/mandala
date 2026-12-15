"""Single-password authentication.

Enabled by default; ``auth_enabled = false`` in the config disables it. On first
start without a password, startup prompts for one (same as ``--set-password``).
When enabled it guards every route except ``/login``, using Flask's signed-cookie
session, a per-session CSRF token, and a small in-memory failed-login rate limit.

Set or change the password with::

    python mandala.py --set-password
"""

import hmac
import sys
import time
import secrets
import logging
import threading
from datetime import timedelta

from flask import (request, session, redirect, url_for, render_template,
                   jsonify, abort)
from werkzeug.security import generate_password_hash, check_password_hash

import settings

logger = logging.getLogger(__name__)

_attempts = {}
_attempts_lock = threading.Lock()


def is_enabled():
    return bool(settings.AUTH_ENABLED)


def _fail(message):
    logger.error(message)
    raise SystemExit(message)


def _valid_hash(value):
    # werkzeug hashes look like "method$salt$hash" (scrypt/pbkdf2).
    return bool(value) and "$" in value


def _ensure_session_secret():
    secret = settings.AUTH_SESSION_SECRET
    if secret:
        return secret
    secret = secrets.token_hex(32)
    try:
        settings.write_config_value("auth_session_secret", secret)
        settings.AUTH_SESSION_SECRET = secret
        logger.info("Generated and saved auth_session_secret in %s", settings.CONFIG_FILE)
    except Exception:  # noqa: BLE001
        logger.warning("Could not persist auth_session_secret; sessions will reset on restart")
    return secret


def _is_https():
    if request.is_secure:
        return True
    proto = request.headers.get("X-Forwarded-Proto", "")
    return proto.split(",")[0].strip().lower() == "https"


def _safe_next(target):
    """Only allow local paths, to avoid an open redirect."""
    if not target:
        return "/"
    target = target.strip()
    if target.startswith("/") and not target.startswith("//"):
        return target
    return "/"


def _get_csrf():
    token = session.get("_csrf")
    if not token:
        token = secrets.token_urlsafe(32)
        session["_csrf"] = token
    return token


def csrf_token():
    """Token for the UI; empty when auth is disabled."""
    if not settings.AUTH_ENABLED:
        return ""
    return _get_csrf()


def _csrf_ok():
    sent = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token")
    expected = session.get("_csrf")
    if not expected or not sent:
        return False
    return hmac.compare_digest(str(expected), str(sent))


def _client_ip():
    return request.remote_addr or "unknown"


def _rate_limited():
    limit = settings.AUTH_LOGIN_RATE_LIMIT
    if not limit or limit <= 0:
        return False
    now = time.monotonic()
    ip = _client_ip()
    with _attempts_lock:
        recent = [t for t in _attempts.get(ip, []) if now - t < 60]
        _attempts[ip] = recent
        return len(recent) >= limit


def _record_failure():
    now = time.monotonic()
    ip = _client_ip()
    with _attempts_lock:
        recent = [t for t in _attempts.get(ip, []) if now - t < 60]
        recent.append(now)
        _attempts[ip] = recent


def _clear_failures():
    with _attempts_lock:
        _attempts.pop(_client_ip(), None)


def check_password(password):
    if not password:
        return False
    try:
        return check_password_hash(settings.AUTH_PASSWORD_HASH, password)
    except (ValueError, TypeError):
        return False


def set_password(password):
    """Hash and persist a new password, enabling auth."""
    hashed = generate_password_hash(password)
    settings.write_config_value("auth_password_hash", hashed)
    settings.write_config_value("auth_enabled", True)
    settings.AUTH_PASSWORD_HASH = hashed
    settings.AUTH_ENABLED = True
    return hashed


def prompt_and_set_password(startup=False):
    import getpass
    try:
        password = getpass.getpass("New password: ")
        if not password:
            print("Password cannot be empty.")
            return False
        confirm = getpass.getpass("Confirm password: ")
    except (EOFError, KeyboardInterrupt):
        print("\nPassword setup cancelled.", file=sys.stderr)
        return False
    if password != confirm:
        print("Passwords do not match.")
        return False
    set_password(password)
    print(f"Password set; authentication enabled in {settings.CONFIG_FILE}")
    if not startup:
        print("Restart the app to apply it.")
    return True


def needs_password():
    """True when authentication is enabled but no valid password hash is set."""
    return bool(settings.AUTH_ENABLED) and not _valid_hash(settings.AUTH_PASSWORD_HASH)


def init_app(app):
    """Install authentication on ``app``. No-op when disabled; exits if misconfigured."""
    if not settings.AUTH_ENABLED:
        return False
    if getattr(app, "_mandala_auth", False):
        return True

    if needs_password():
        print("Authentication is enabled but no password is set.")
        if not prompt_and_set_password(startup=True):
            _fail("Authentication requires a password. "
                  "Run: python mandala.py --set-password")

    app.secret_key = _ensure_session_secret()
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=settings.AUTH_COOKIE_SECURE == "true",
        PERMANENT_SESSION_LIFETIME=timedelta(days=settings.AUTH_SESSION_DAYS),
    )

    @app.before_request
    def _cookie_secure():
        mode = settings.AUTH_COOKIE_SECURE
        if mode == "true":
            app.config["SESSION_COOKIE_SECURE"] = True
        elif mode == "false":
            app.config["SESSION_COOKIE_SECURE"] = False
        else:
            app.config["SESSION_COOKIE_SECURE"] = _is_https()

    @app.before_request
    def _guard():
        # Everything is protected except the login page.
        if request.path == "/login":
            return None
        if session.get("authenticated"):
            return None
        if request.path.startswith(("/api/", "/assets/")):
            return jsonify({"error": "authentication required"}), 401
        next_path = request.full_path if request.query_string else request.path
        return redirect(url_for("login", next=next_path))

    @app.before_request
    def _csrf():
        if request.method not in ("POST", "PUT", "PATCH", "DELETE"):
            return None
        if _csrf_ok():
            return None
        if request.path == "/login":
            return render_template(
                "login.html", error="Invalid or expired form. Please try again.",
                csrf_token=_get_csrf(), next=request.form.get("next") or "",
            ), 403
        if request.path.startswith("/api/"):
            return jsonify({"error": "invalid CSRF token"}), 403
        abort(403)

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if session.get("authenticated"):
            return redirect(_safe_next(request.args.get("next")))
        error = None
        if request.method == "POST":
            next_path = request.form.get("next") or ""
            if _rate_limited():
                return render_template(
                    "login.html", error="Too many attempts. Try again shortly.",
                    csrf_token=_get_csrf(), next=next_path,
                ), 429
            if check_password(request.form.get("password") or ""):
                _clear_failures()
                session.clear()
                session.permanent = True
                session["authenticated"] = True
                _get_csrf()
                logger.info("Login succeeded from %s", _client_ip())
                return redirect(_safe_next(next_path))
            _record_failure()
            logger.warning("Login failed from %s", _client_ip())
            error = "Invalid password"
        return render_template(
            "login.html", error=error,
            csrf_token=_get_csrf(),
            next=request.args.get("next") or request.form.get("next") or "",
        )

    @app.route("/logout", methods=["POST"])
    def logout():
        # CSRF is enforced by the global before_request above.
        session.clear()
        return redirect(url_for("login"))

    app._mandala_auth = True
    logger.info("Authentication enabled (session lifetime: %d days)", settings.AUTH_SESSION_DAYS)
    return True
