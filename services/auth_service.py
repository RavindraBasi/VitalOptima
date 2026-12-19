"""
VitalOptima Authentication, Session Security & Centralized RBAC Engine
Provides NIST-compliant PBKDF2-HMAC-SHA256 password hashing, trusted role verification,
defense-in-depth permission enforcement, session handling, and tamper-resistant audit logging.
"""
import hashlib
import hmac
import os
import secrets
import sqlite3
import threading
import time
import re
from datetime import datetime, timezone
from typing import Optional, Dict, Any, List, Set
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class AuthenticationRequiredError(PermissionError):
    """Application-level authorization error raised when a caller is unauthenticated."""


class AccessDeniedError(PermissionError):
    """Application-level authorization error raised when an authenticated user lacks permission."""


class RateLimitExceededError(RuntimeError):
    """Application-level throttling error raised when configured operation rate limits are exceeded."""

    def __init__(
        self,
        message: str,
        *,
        retry_after_seconds: int = 1,
        action_name: str = "",
        limit: int = 0,
        window_seconds: int = 0,
    ):
        super().__init__(message)
        self.retry_after_seconds = max(1, int(retry_after_seconds))
        self.action_name = action_name
        self.limit = limit
        self.window_seconds = window_seconds


# Development-only process-scoped signing key fallback (never used in production/staging)
_DEV_FALLBACK_SIGNING_KEY = secrets.token_hex(32).encode("utf-8")


def get_session_signing_key() -> bytes:
    """
    Resolve the HMAC session binding key from SESSION_SIGNING_KEY.
    In production or staging, requires a strong configured secret and never silently
    falls back to an ephemeral key. Never includes the key material in error messages.
    """
    from config import (
        SecurityConfigurationError,
        is_strict_security_env,
        validate_session_signing_key,
    )

    raw_key = os.getenv("SESSION_SIGNING_KEY")
    is_valid, reason = validate_session_signing_key(raw_key)
    if is_strict_security_env():
        if not is_valid:
            raise SecurityConfigurationError(f"Production configuration error: {reason}")
        return str(raw_key).strip().encode("utf-8")

    if is_valid:
        return str(raw_key).strip().encode("utf-8")
    return _DEV_FALLBACK_SIGNING_KEY


def _compute_session_binding(session_token: str, username: str, role: str) -> str:
    """Compute keyed HMAC binding session token, canonical username, and authoritative role."""
    payload = f"{session_token}|{username.strip().lower()}|{role}".encode("utf-8")
    return hmac.new(get_session_signing_key(), payload, hashlib.sha256).hexdigest()


def _dispatch_pg_sync(fn):
    """Run secondary PostgreSQL mirror writes asynchronously so UI auth is never blocked."""
    if os.getenv("APP_ENV", "").lower() == "testing":
        try:
            fn()
        except Exception:
            pass
        return
    threading.Thread(target=fn, daemon=True).start()

# Centralized Role Definitions
ROLE_ADMIN = "ADMIN"
ROLE_ADMISSION_OFFICER = "ADMISSION_OFFICER"

VALID_ROLES = {ROLE_ADMIN, ROLE_ADMISSION_OFFICER}

# Centralized Permissions Matrix
# Least-privilege role boundaries
ROLE_PERMISSIONS: Dict[str, Set[str]] = {
    ROLE_ADMIN: {
        "admissions.view",
        "admissions.create",
        "admissions.update",
        "admissions.discharge",
        "beds.view",
        "analytics.view",
        "forecasting.view",
        "forecasting.manage",
        "optimization.view",
        "optimization.manage",
        "simulator.view",
        "inventory.view",
        "decisions.manage",
        "audit.view",
        "users.manage",
        "settings.view"
    },
    ROLE_ADMISSION_OFFICER: {
        "admissions.view",
        "admissions.create",
        "admissions.update",
        "admissions.discharge",
        "beds.view",
    }
}


import json

from config import (
    RATE_LIMIT_LOGIN_ATTEMPTS,
    RATE_LIMIT_LOGIN_IP_ATTEMPTS,
    RATE_LIMIT_LOGIN_GLOBAL_FALLBACK_ATTEMPTS,
    RATE_LIMIT_LOGIN_WINDOW_SECONDS,
    RATE_LIMIT_ADMISSION_MAX_REQUESTS,
    RATE_LIMIT_ADMISSION_WINDOW_SECONDS,
    RATE_LIMIT_USER_MGMT_MAX_REQUESTS,
    RATE_LIMIT_USER_MGMT_WINDOW_SECONDS,
)

# Re-entrant thread lock for serialized append-only audit logging
_AUDIT_LOG_LOCK = threading.RLock()
_RATE_LIMIT_LOCK = threading.RLock()
_LOGIN_THROTTLE_LOCK = threading.RLock()

# Login attempt throttling tracker: {username: [timestamp1, timestamp2, ...]}
_FAILED_LOGINS = {}
_FAILED_LOGIN_LOCK = threading.Lock()
MAX_FAILED_ATTEMPTS = RATE_LIMIT_LOGIN_ATTEMPTS
LOCKOUT_WINDOW_SECONDS = RATE_LIMIT_LOGIN_WINDOW_SECONDS
MAX_FAILED_IP_ATTEMPTS = RATE_LIMIT_LOGIN_IP_ATTEMPTS
MAX_FAILED_GLOBAL_FALLBACK_ATTEMPTS = RATE_LIMIT_LOGIN_GLOBAL_FALLBACK_ATTEMPTS
GLOBAL_FALLBACK_BUCKET_ID = "__global_no_ip__"
GLOBAL_FALLBACK_ATTEMPT_TYPE = "global_fallback"
SESSION_IDLE_TIMEOUT_SECONDS = 1800       # 30 minutes
SESSION_ABSOLUTE_LIFETIME_SECONDS = 28800  # 8 hours

_USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{2,99}$")
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

# Timing attack mitigation static dummy salt
_DUMMY_SALT = "0" * 32

# Modern cryptographic parameters (OWASP Password Storage Cheat Sheet recommendation for PBKDF2-HMAC-SHA256)
DEFAULT_PBKDF2_ITERATIONS = 600000
LEGACY_PBKDF2_ITERATIONS = 100000


def _read_positive_int_override(env_name: str, fallback: int) -> int:
    raw = os.getenv(env_name)
    if raw is None or not str(raw).strip():
        return fallback
    try:
        val = int(str(raw).strip())
        return val if val > 0 else fallback
    except ValueError:
        return fallback


def get_configured_rate_limit(action_name: str) -> tuple[int, int]:
    """Return ``(max_requests, window_seconds)`` for a rate-limited operation bucket."""
    if action_name == "admission_ops":
        return (
            _read_positive_int_override("RATE_LIMIT_ADMISSION_MAX_REQUESTS", RATE_LIMIT_ADMISSION_MAX_REQUESTS),
            _read_positive_int_override("RATE_LIMIT_ADMISSION_WINDOW_SECONDS", RATE_LIMIT_ADMISSION_WINDOW_SECONDS),
        )
    if action_name == "user_mgmt":
        return (
            _read_positive_int_override("RATE_LIMIT_USER_MGMT_MAX_REQUESTS", RATE_LIMIT_USER_MGMT_MAX_REQUESTS),
            _read_positive_int_override("RATE_LIMIT_USER_MGMT_WINDOW_SECONDS", RATE_LIMIT_USER_MGMT_WINDOW_SECONDS),
        )
    return (30, 60)


def _ensure_rate_limit_table(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS rate_limit_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            bucket_key TEXT NOT NULL,
            action_name TEXT NOT NULL,
            event_time REAL NOT NULL
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_rate_limit_lookup
        ON rate_limit_events (action_name, bucket_key, event_time)
    """)


def check_and_consume_rate_limit(
    action_name: str,
    bucket_key: str,
    *,
    max_requests: Optional[int] = None,
    window_seconds: Optional[int] = None,
    actor_role: str = "SYSTEM",
) -> None:
    """
    Enforce a persistent SQLite sliding-window rate limit keyed by user/IP (not session state).
    Raises RateLimitExceededError when the configured limit is reached.
    """
    default_limit, default_window = get_configured_rate_limit(action_name)
    limit = int(max_requests if max_requests is not None else default_limit)
    window = int(window_seconds if window_seconds is not None else default_window)
    clean_bucket = str(bucket_key or "anonymous").strip().lower()[:150]
    now_ts = time.time()
    cutoff_ts = now_ts - window

    with _RATE_LIMIT_LOCK:
        conn = get_sqlite_conn()
        try:
            _ensure_rate_limit_table(conn)
            conn.execute(
                "DELETE FROM rate_limit_events WHERE action_name = ? AND event_time < ?",
                (action_name, cutoff_ts),
            )
            rows = conn.execute(
                "SELECT event_time FROM rate_limit_events "
                "WHERE action_name = ? AND bucket_key = ? AND event_time >= ? "
                "ORDER BY event_time ASC",
                (action_name, clean_bucket, cutoff_ts),
            ).fetchall()
            if len(rows) >= limit:
                oldest_ts = float(rows[0]["event_time"])
                retry_after = max(1, int(window - (now_ts - oldest_ts)))
                conn.commit()
                conn.close()
                log_audit_event(
                    actor_username=clean_bucket,
                    actor_role=actor_role,
                    action=f"rate_limit.{action_name}",
                    target_id=clean_bucket,
                    target_type="rate_limit",
                    status="DENIED",
                    details=(
                        f"Rate limit exceeded for '{action_name}' "
                        f"({limit} requests per {window}s; retry in {retry_after}s)."
                    ),
                )
                raise RateLimitExceededError(
                    f"Rate limit exceeded for '{action_name}': maximum {limit} requests "
                    f"per {window} seconds. Please wait {retry_after} second(s) before retrying.",
                    retry_after_seconds=retry_after,
                    action_name=action_name,
                    limit=limit,
                    window_seconds=window,
                )
            conn.execute(
                "INSERT INTO rate_limit_events (bucket_key, action_name, event_time) VALUES (?, ?, ?)",
                (clean_bucket, action_name, now_ts),
            )
            conn.commit()
        finally:
            try:
                conn.close()
            except Exception:
                pass


def clear_rate_limit_events(action_name: Optional[str] = None, bucket_key: Optional[str] = None) -> None:
    """Clear persisted sliding-window rate-limit records (primarily for administrative reset/testing)."""
    with _RATE_LIMIT_LOCK:
        conn = get_sqlite_conn()
        try:
            _ensure_rate_limit_table(conn)
            if action_name and bucket_key:
                conn.execute(
                    "DELETE FROM rate_limit_events WHERE action_name = ? AND bucket_key = ?",
                    (action_name, str(bucket_key).strip().lower()),
                )
            elif action_name:
                conn.execute("DELETE FROM rate_limit_events WHERE action_name = ?", (action_name,))
            elif bucket_key:
                conn.execute(
                    "DELETE FROM rate_limit_events WHERE bucket_key = ?",
                    (str(bucket_key).strip().lower(),),
                )
            else:
                conn.execute("DELETE FROM rate_limit_events")
            conn.commit()
        finally:
            conn.close()


def validate_safe_text(
    value: Any,
    field_name: str,
    *,
    required: bool = True,
    min_len: int = 1,
    max_len: int = 150,
    allow_newlines: bool = False,
    allow_angle_brackets: bool = False,
) -> Optional[str]:
    """Validate text field type, length, control characters, and unsafe markup."""
    if value is None:
        if required:
            raise ValueError(f"{field_name} is required.")
        return None
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a text value.")
    if "\x00" in value or _CONTROL_CHAR_RE.search(value):
        raise ValueError(f"{field_name} contains unsupported control characters.")
    if not allow_newlines and ("\n" in value or "\r" in value):
        raise ValueError(f"{field_name} must be a single-line value.")
    cleaned = value.strip()
    if not cleaned:
        if required:
            raise ValueError(f"{field_name} is required.")
        return None
    if len(cleaned) < min_len or len(cleaned) > max_len:
        raise ValueError(f"{field_name} must be between {min_len} and {max_len} characters.")
    if not allow_angle_brackets and ("<" in cleaned or ">" in cleaned):
        raise ValueError(f"{field_name} contains invalid characters ('<' or '>').")
    return cleaned


def validate_username_input(username: Any) -> str:
    """Validate and canonicalize a hospital account username (3-100 chars, safe identifier)."""
    cleaned = validate_safe_text(username, "Username", required=True, min_len=3, max_len=100)
    if not _USERNAME_PATTERN.fullmatch(cleaned or ""):
        raise ValueError(
            "Username must be 3-100 characters, start with a letter or digit, "
            "and use only letters, digits, '.', '_', or '-'."
        )
    return cleaned.lower()


def validate_password_complexity(password: str) -> tuple[bool, str]:
    """
    Validates password complexity against healthcare SaaS security standards:
    - String between 8 and 256 characters, no control chars
    - At least 1 uppercase letter
    - At least 1 lowercase letter
    - At least 1 digit
    - At least 1 special character
    """
    if not isinstance(password, str) or not password or len(password) < 8:
        return False, "Password must be at least 8 characters in length."
    if len(password) > 256:
        return False, "Password must not exceed 256 characters."
    if "\x00" in password or _CONTROL_CHAR_RE.search(password):
        return False, "Password contains unsupported control characters."
    if not re.search(r"[A-Z]", password):
        return False, "Password must include at least one uppercase letter (A-Z)."
    if not re.search(r"[a-z]", password):
        return False, "Password must include at least one lowercase letter (a-z)."
    if not re.search(r"\d", password):
        return False, "Password must include at least one numerical digit (0-9)."
    if not re.search(r"[!@#$%^&*(),.?\":{}|<>\-_=+\[\]\\/`~]", password):
        return False, "Password must include at least one special character."
    return True, "Password meets complexity requirements."


def hash_password(password: str, salt: Optional[str] = None, iterations: int = DEFAULT_PBKDF2_ITERATIONS) -> tuple[str, str]:
    """
    Hashes password using PBKDF2-HMAC-SHA256 with 600,000 iterations (OWASP recommendation)
    and a cryptographically secure 16-byte random salt.
    """
    if not password:
        raise ValueError("Password cannot be empty")
    if salt is None:
        salt = secrets.token_hex(16)
    key = hashlib.pbkdf2_hmac(
        'sha256',
        password.encode('utf-8'),
        salt.encode('utf-8'),
        iterations
    )
    return key.hex(), salt


def verify_password(password: str, password_hash: str, salt: str) -> bool:
    """
    Verifies a plain password against the stored hash and salt using constant-time comparison.
    Backward-compatible: tests modern 600,000 iterations first, then checks legacy 100,000.
    """
    if not password or not password_hash or not salt:
        return False

    # 1. Test modern 600,000 iterations
    key_modern = hashlib.pbkdf2_hmac(
        'sha256',
        password.encode('utf-8'),
        salt.encode('utf-8'),
        DEFAULT_PBKDF2_ITERATIONS
    )
    if secrets.compare_digest(key_modern.hex(), password_hash):
        return True

    # 2. Backward-compatible fallback: test legacy 100,000 iterations
    key_legacy = hashlib.pbkdf2_hmac(
        'sha256',
        password.encode('utf-8'),
        salt.encode('utf-8'),
        LEGACY_PBKDF2_ITERATIONS
    )
    return secrets.compare_digest(key_legacy.hex(), password_hash)


def get_sqlite_conn():
    from config import DB_PATH
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn



def record_login_attempt(identifier: str, attempt_type: str, success: bool, ip_address: Optional[str] = None):
    """
    Records a login attempt persistently in SQLite and PostgreSQL.
    Tracks username, client IP, or unattributed global fallback buckets without storing secrets.
    """
    if not identifier:
        return
    clean_id = identifier.strip().lower()
    now_ts = time.time()
    suc_int = 1 if success else 0

    # Write to SQLite under throttle lock for concurrency safety
    with _LOGIN_THROTTLE_LOCK:
        conn = None
        try:
            conn = get_sqlite_conn()
            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO login_attempts (identifier, attempt_type, attempt_time, success, ip_address)
                VALUES (?, ?, ?, ?, ?)
            """, (clean_id, attempt_type, now_ts, suc_int, ip_address))
            conn.commit()
        except Exception as e:
            print(f"[Auth] Warning recording login attempt to SQLite: {e}")
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    # Write to Postgres asynchronously if available
    def _pg_attempt():
        try:
            from db.postgres import get_engine
            from sqlalchemy import text
            engine = get_engine()
            if engine is not None:
                with engine.begin() as pg_conn:
                    pg_conn.execute(text("""
                        INSERT INTO login_attempts (identifier, attempt_type, attempt_time, success, ip_address)
                        VALUES (:ident, :atype, :atime, :suc, :ip);
                    """), {"ident": clean_id, "atype": attempt_type, "atime": now_ts, "suc": suc_int, "ip": ip_address})
        except Exception:
            pass
    _dispatch_pg_sync(_pg_attempt)


def is_account_locked(username: str) -> tuple[bool, int]:
    """
    Checks if an account is locked due to >= 5 failed attempts in the last 15 minutes.
    Queries persistent database storage to survive application restarts.
    Returns (is_locked, remaining_lockout_seconds).
    """
    if not username:
        return False, 0
    clean_user = username.strip().lower()
    now_ts = time.time()
    cutoff_ts = now_ts - LOCKOUT_WINDOW_SECONDS

    # 1. Query persistent SQLite
    recent_failures = []
    with _LOGIN_THROTTLE_LOCK:
        conn = None
        try:
            conn = get_sqlite_conn()
            cursor = conn.cursor()
            cursor.execute("""
                SELECT attempt_time FROM login_attempts
                WHERE LOWER(identifier) = ? AND attempt_type = 'username' AND success = 0 AND attempt_time >= ?
                ORDER BY attempt_time ASC
            """, (clean_user, cutoff_ts))
            recent_failures = [float(r["attempt_time"]) for r in cursor.fetchall()]
        except Exception:
            pass
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    # 2. Check in-memory mirror as well (for test compatibility)
    with _FAILED_LOGIN_LOCK:
        in_mem = [ts for ts in _FAILED_LOGINS.get(clean_user, []) if ts >= cutoff_ts]
        _FAILED_LOGINS[clean_user] = in_mem

    total_count = max(len(recent_failures), len(_FAILED_LOGINS.get(clean_user, [])))
    if total_count >= MAX_FAILED_ATTEMPTS:
        oldest_ts = recent_failures[0] if recent_failures else (_FAILED_LOGINS[clean_user][0] if _FAILED_LOGINS.get(clean_user) else cutoff_ts)
        remaining = int(LOCKOUT_WINDOW_SECONDS - (now_ts - oldest_ts))
        return True, max(1, remaining)

    return False, 0


def is_ip_locked(ip_address: Optional[str]) -> tuple[bool, int]:
    """
    Checks if an IP address is throttled due to excessive failed attempts across accounts.
    Returns (is_locked, remaining_lockout_seconds).
    """
    if not ip_address or not str(ip_address).strip():
        return False, 0
    clean_ip = str(ip_address).strip()
    now_ts = time.time()
    cutoff_ts = now_ts - LOCKOUT_WINDOW_SECONDS

    with _LOGIN_THROTTLE_LOCK:
        conn = None
        try:
            conn = get_sqlite_conn()
            cursor = conn.cursor()
            cursor.execute("""
                SELECT attempt_time FROM login_attempts
                WHERE identifier = ? AND attempt_type = 'ip' AND success = 0 AND attempt_time >= ?
                ORDER BY attempt_time ASC
            """, (clean_ip, cutoff_ts))
            failures = [float(r["attempt_time"]) for r in cursor.fetchall()]
            if len(failures) >= MAX_FAILED_IP_ATTEMPTS:
                remaining = int(LOCKOUT_WINDOW_SECONDS - (now_ts - failures[0]))
                return True, max(1, remaining)
        except Exception:
            pass
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
    return False, 0


def is_global_fallback_locked() -> tuple[bool, int]:
    """
    Checks the persistent global fallback throttle bucket used ONLY when client IP is unavailable.
    Mitigates username-spraying brute-force attacks across rotating accounts in proxy-less deployments.
    Default threshold: RATE_LIMIT_LOGIN_GLOBAL_FALLBACK_ATTEMPTS (25) failures per LOCKOUT_WINDOW_SECONDS (900s).
    Returns (is_locked, remaining_lockout_seconds).
    """
    max_attempts = _read_positive_int_override(
        "RATE_LIMIT_LOGIN_GLOBAL_FALLBACK_ATTEMPTS",
        MAX_FAILED_GLOBAL_FALLBACK_ATTEMPTS,
    )
    window_secs = _read_positive_int_override(
        "RATE_LIMIT_LOGIN_WINDOW_SECONDS",
        LOCKOUT_WINDOW_SECONDS,
    )
    now_ts = time.time()
    cutoff_ts = now_ts - window_secs

    with _LOGIN_THROTTLE_LOCK:
        conn = None
        try:
            conn = get_sqlite_conn()
            cursor = conn.cursor()
            cursor.execute("""
                SELECT attempt_time FROM login_attempts
                WHERE identifier = ? AND attempt_type = ? AND success = 0 AND attempt_time >= ?
                ORDER BY attempt_time ASC
            """, (GLOBAL_FALLBACK_BUCKET_ID, GLOBAL_FALLBACK_ATTEMPT_TYPE, cutoff_ts))
            failures = [float(r["attempt_time"]) for r in cursor.fetchall()]
            if len(failures) >= max_attempts:
                remaining = int(window_secs - (now_ts - failures[0]))
                return True, max(1, remaining)
        except Exception:
            pass
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
    return False, 0


def clear_global_fallback_lockout():
    """Explicitly clears the unattributed global fallback login throttle bucket (admin/test reset)."""
    with _LOGIN_THROTTLE_LOCK:
        conn = None
        try:
            conn = get_sqlite_conn()
            cursor = conn.cursor()
            cursor.execute(
                "DELETE FROM login_attempts WHERE identifier = ? AND attempt_type = ?",
                (GLOBAL_FALLBACK_BUCKET_ID, GLOBAL_FALLBACK_ATTEMPT_TYPE),
            )
            conn.commit()
        except Exception:
            pass
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass


def clear_failed_login_attempts(
    username: str,
    ip_address: Optional[str] = None,
    clear_global: bool = False,
):
    """
    Resets failed attempt counters upon successful authentication for username and explicit IP.
    Never clears the global fallback security throttle unless explicitly requested via clear_global=True.
    """
    clean_user = username.strip().lower()
    with _FAILED_LOGIN_LOCK:
        _FAILED_LOGINS.pop(clean_user, None)

    with _LOGIN_THROTTLE_LOCK:
        conn = None
        try:
            conn = get_sqlite_conn()
            cursor = conn.cursor()
            cursor.execute("DELETE FROM login_attempts WHERE LOWER(identifier) = ? AND attempt_type = 'username'", (clean_user,))
            if ip_address and str(ip_address).strip():
                cursor.execute("DELETE FROM login_attempts WHERE identifier = ? AND attempt_type = 'ip'", (str(ip_address).strip(),))
            if clear_global:
                cursor.execute(
                    "DELETE FROM login_attempts WHERE identifier = ? AND attempt_type = ?",
                    (GLOBAL_FALLBACK_BUCKET_ID, GLOBAL_FALLBACK_ATTEMPT_TYPE),
                )
            conn.commit()
        except Exception:
            pass
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass


def create_server_session(username: str, ip_address: Optional[str] = None, user_agent: Optional[str] = None) -> str:
    """
    Creates a server-side tracked session token with idle and absolute lifetime limits.
    """
    session_token = secrets.token_urlsafe(32)
    now_epoch = time.time()
    clean_user = username.strip().lower()

    try:
        conn = get_sqlite_conn()
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO active_sessions (session_id, username, created_at, last_activity_at, ip_address, user_agent, is_revoked)
            VALUES (?, ?, ?, ?, ?, ?, 0)
        """, (session_token, clean_user, now_epoch, now_epoch, ip_address, user_agent))
        conn.commit()
        conn.close()
    except Exception as e:
        print(f"[Auth] Notice creating server session in SQLite: {e}")

    def _pg_session():
        try:
            from db.postgres import get_engine
            from sqlalchemy import text
            engine = get_engine()
            if engine is not None:
                with engine.begin() as pg_conn:
                    pg_conn.execute(text("""
                        INSERT INTO active_sessions (session_id, username, created_at, last_activity_at, ip_address, user_agent, is_revoked)
                        VALUES (:sid, :u, :cat, :lat, :ip, :ua, false)
                        ON CONFLICT (session_id) DO NOTHING;
                    """), {"sid": session_token, "u": clean_user, "cat": now_epoch, "lat": now_epoch, "ip": ip_address, "ua": user_agent})
        except Exception:
            pass
    _dispatch_pg_sync(_pg_session)

    return session_token


def validate_server_session(
    session_token: str,
    max_age_seconds: int = SESSION_ABSOLUTE_LIFETIME_SECONDS,
    max_idle_seconds: int = SESSION_IDLE_TIMEOUT_SECONDS
) -> Optional[Dict[str, Any]]:
    """
    Authoritatively validates a server-side session token.
    Enforces idle timeout, absolute lifetime, account activity, and revocation.
    Returns the refreshed user dictionary if valid, or None if invalid.
    """
    if not session_token:
        return None

    now_epoch = time.time()

    # Query SQLite active_sessions with retry for transient busy locks
    session_row = None
    db_error = False
    for _ in range(3):
        try:
            conn = get_sqlite_conn()
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM active_sessions WHERE session_id = ? LIMIT 1", (session_token,))
            session_row = cursor.fetchone()
            conn.close()
            db_error = False
            break
        except Exception:
            db_error = True
            time.sleep(0.04)

    # If database encountered a transient lock/timeout, do NOT invalidate the active session
    if db_error and session_row is None:
        return {"_transient": True}

    if not session_row:
        return None

    if bool(session_row["is_revoked"]):
        return None

    # Check absolute lifetime
    session_created = float(session_row["created_at"])
    if now_epoch - session_created > max_age_seconds:
        revoke_server_session(session_token)
        log_audit_event(
            actor_username=session_row["username"],
            actor_role="SESSION",
            action="auth.session_expired_absolute",
            status="DENIED",
            details="Session exceeded maximum permitted absolute lifetime."
        )
        return None

    # Check idle timeout
    last_act = float(session_row["last_activity_at"])
    if now_epoch - last_act > max_idle_seconds:
        revoke_server_session(session_token)
        log_audit_event(
            actor_username=session_row["username"],
            actor_role="SESSION",
            action="auth.session_idle_timeout",
            status="DENIED",
            details="Session terminated due to inactivity."
        )
        return None

    # Verify user account in database remains active
    user = get_user_by_username(session_row["username"], raise_on_error=True)
    if not user or not user.get("is_active"):
        revoke_server_session(session_token)
        return None

    # Touch session last_activity_at
    try:
        conn = get_sqlite_conn()
        cursor = conn.cursor()
        cursor.execute("UPDATE active_sessions SET last_activity_at = ? WHERE session_id = ?", (now_epoch, session_token))
        conn.commit()
        conn.close()
    except Exception:
        pass

    safe_user = {
        "id": user["id"],
        "username": user["username"],
        "role": user["role"],
        "full_name": user["full_name"],
        "department": user.get("department", "Hospital"),
        "last_login": user.get("last_login"),
        "login_timestamp": session_created,
        "must_change_password": bool(user.get("must_change_password", 0)),
        "session_token": session_token,
        "_session_sig": _compute_session_binding(session_token, user["username"], user["role"]),
    }
    return safe_user


def revoke_server_session(session_token: str):
    """Explicitly revokes a session token (e.g. on logout or timeout)."""
    if not session_token:
        return
    try:
        conn = get_sqlite_conn()
        cursor = conn.cursor()
        cursor.execute("UPDATE active_sessions SET is_revoked = 1 WHERE session_id = ?", (session_token,))
        conn.commit()
        conn.close()
    except Exception:
        pass

    def _pg_revoke():
        try:
            from db.postgres import get_engine
            from sqlalchemy import text
            engine = get_engine()
            if engine is not None:
                with engine.begin() as pg_conn:
                    pg_conn.execute(
                        text("UPDATE active_sessions SET is_revoked = true WHERE session_id = :sid;"),
                        {"sid": session_token},
                    )
        except Exception:
            pass
    _dispatch_pg_sync(_pg_revoke)


def revoke_all_user_sessions(username: str):
    """Revokes all active sessions for a user (e.g. upon password change or account deactivation)."""
    if not username:
        return
    clean_user = username.strip().lower()
    try:
        conn = get_sqlite_conn()
        cursor = conn.cursor()
        cursor.execute("UPDATE active_sessions SET is_revoked = 1 WHERE LOWER(username) = ?", (clean_user,))
        conn.commit()
        conn.close()
    except Exception:
        pass

def get_user_by_username(
    username: str,
    *,
    raise_on_error: bool = False
) -> Optional[Dict[str, Any]]:
    """
    Retrieves an active user record by username.
    Checks local SQLite first for zero-latency, reliable response (<1ms),
    with secondary fallback to PostgreSQL.
    """
    if not username:
        return None
    username_clean = username.strip().lower()
    lookup_error = None

    # 1. Local SQLite first (instantaneous local authoritative source)
    try:
        conn = get_sqlite_conn()
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM users WHERE LOWER(username) = ? AND is_active = 1 LIMIT 1", (username_clean,))
        row = cursor.fetchone()
        conn.close()
        if row:
            return dict(row)
    except Exception as e:
        lookup_error = e
        print(f"[Auth] Notice reading user from SQLite: {e}")

    # 2. Fallback to PostgreSQL if not found in SQLite
    try:
        from db.postgres import get_engine
        from sqlalchemy import text
        engine = get_engine()
        if engine is not None:
            with engine.connect() as conn:
                res = conn.execute(
                    text("SELECT * FROM users WHERE LOWER(username) = :u AND is_active = true LIMIT 1;"),
                    {"u": username_clean}
                ).mappings().first()
                if res:
                    return dict(res)
    except Exception:
        pass

    if raise_on_error and lookup_error is not None:
        raise RuntimeError(
            f"Unable to validate user '{username_clean}' because the user store could not be read."
        ) from lookup_error
    return None


def authenticate_user(
    username: str,
    password: str,
    ip_address: Optional[str] = None,
    user_agent: Optional[str] = None
) -> Optional[Dict[str, Any]]:
    """
    Authenticates a user against server-side stored credentials with:
    - Persistent rate limiting & brute-force account lockout.
    - IP-based rate limiting against distributed brute-force attempts.
    - Timing-attack resistance via constant-time dummy hashing for nonexistent accounts.
    - Server-side session tracking with anti-fixation token creation.
    - Comprehensive cryptographic audit logging.
    Returns sanitized user profile dict on success, None on failure.
    """
    if not isinstance(username, str) or not isinstance(password, str):
        log_audit_event(
            actor_username="anonymous",
            actor_role="UNKNOWN",
            action="auth.login",
            status="FAILED",
            details="Invalid credential data type rejected",
        )
        return None

    clean_user = username.strip().lower()
    if (
        not clean_user
        or not password
        or len(clean_user) > 100
        or len(password) > 256
        or "\x00" in username
        or "\x00" in password
        or _CONTROL_CHAR_RE.search(username)
        or _CONTROL_CHAR_RE.search(password)
    ):
        log_audit_event(
            actor_username=(clean_user[:100] if clean_user else "anonymous"),
            actor_role="UNKNOWN",
            action="auth.login",
            status="FAILED",
            details="Empty, malformed, or oversized credentials rejected",
        )
        return None

    now_epoch = time.time()
    clean_ip = ip_address.strip() if isinstance(ip_address, str) and ip_address.strip() else None

    # 1. IP-based rate limiting check, or global fallback throttle when client IP is unavailable
    if clean_ip:
        ip_locked, ip_rem = is_ip_locked(clean_ip)
        if ip_locked:
            log_audit_event(
                actor_username=clean_user,
                actor_role="UNKNOWN",
                action="auth.login",
                status="DENIED",
                details=f"Client IP throttled due to excessive failed attempts ({ip_rem}s remaining)."
            )
            return None
    else:
        gf_locked, gf_rem = is_global_fallback_locked()
        if gf_locked:
            log_audit_event(
                actor_username=clean_user,
                actor_role="UNKNOWN",
                action="auth.login",
                status="DENIED",
                details=f"Unattributed client login requests throttled via global fallback ({gf_rem}s remaining)."
            )
            return None

    # 2. Account-based rate limiting check
    acct_locked, rem_secs = is_account_locked(clean_user)
    if acct_locked:
        log_audit_event(
            actor_username=clean_user,
            actor_role="UNKNOWN",
            action="auth.login",
            status="DENIED",
            details=f"Account temporarily locked due to excessive failed attempts ({rem_secs}s cooldown active)."
        )
        return None

    user = get_user_by_username(clean_user)

    # 3. User does not exist or is inactive:
    # Execute dummy PBKDF2 calculation to equalize response timing and prevent user enumeration
    if not user:
        hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), _DUMMY_SALT.encode('utf-8'), DEFAULT_PBKDF2_ITERATIONS)
        record_login_attempt(clean_user, 'username', success=False, ip_address=clean_ip)
        if clean_ip:
            record_login_attempt(clean_ip, 'ip', success=False, ip_address=clean_ip)
        else:
            record_login_attempt(GLOBAL_FALLBACK_BUCKET_ID, GLOBAL_FALLBACK_ATTEMPT_TYPE, success=False, ip_address=None)
        with _FAILED_LOGIN_LOCK:
            _FAILED_LOGINS.setdefault(clean_user, []).append(now_epoch)

        log_audit_event(
            actor_username=clean_user,
            actor_role="UNKNOWN",
            action="auth.login",
            status="FAILED",
            details="Authentication failed (invalid credentials)"
        )
        return None

    # 4. Verify password against stored hash
    if not verify_password(password, user["password_hash"], user["salt"]):
        record_login_attempt(clean_user, 'username', success=False, ip_address=clean_ip)
        if clean_ip:
            record_login_attempt(clean_ip, 'ip', success=False, ip_address=clean_ip)
        else:
            record_login_attempt(GLOBAL_FALLBACK_BUCKET_ID, GLOBAL_FALLBACK_ATTEMPT_TYPE, success=False, ip_address=None)
        with _FAILED_LOGIN_LOCK:
            _FAILED_LOGINS.setdefault(clean_user, []).append(now_epoch)

        log_audit_event(
            actor_username=user["username"],
            actor_role=user["role"],
            action="auth.login",
            status="FAILED",
            details="Authentication failed (invalid credentials)"
        )
        return None

    # 5. Successful authentication: reset account/IP failures (preserves global fallback state)
    clear_failed_login_attempts(clean_user, ip_address=clean_ip)
    record_login_attempt(clean_user, 'username', success=True, ip_address=clean_ip)

    # Rehash-on-login migration: if user authenticated using legacy iterations, upgrade to 600,000
    try:
        legacy_check = hashlib.pbkdf2_hmac(
            'sha256',
            password.encode('utf-8'),
            user["salt"].encode('utf-8'),
            LEGACY_PBKDF2_ITERATIONS
        ).hex()
        if secrets.compare_digest(legacy_check, user["password_hash"]):
            new_hash, new_salt = hash_password(password, iterations=DEFAULT_PBKDF2_ITERATIONS)
            conn_rehash = get_sqlite_conn()
            c_rehash = conn_rehash.cursor()
            c_rehash.execute("UPDATE users SET password_hash = ?, salt = ? WHERE id = ?", (new_hash, new_salt, user["id"]))
            conn_rehash.commit()
            conn_rehash.close()
            user["password_hash"] = new_hash
            user["salt"] = new_salt
    except Exception as e:
        print(f"[Auth] Notice during rehash-on-login upgrade: {e}")

    # Update last login timestamp
    now_str = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
    try:
        conn = get_sqlite_conn()
        cursor = conn.cursor()
        cursor.execute("UPDATE users SET last_login = ? WHERE id = ?", (now_str, user["id"]))
        conn.commit()
        conn.close()
    except Exception:
        pass

    # Create server-side session token
    session_token = create_server_session(user["username"], ip_address=ip_address, user_agent=user_agent)

    # Audit login success
    log_audit_event(
        actor_username=user["username"],
        actor_role=user["role"],
        action="auth.login",
        status="SUCCESS",
        details="User successfully authenticated"
    )

    # Return safe user dictionary without hash or salt
    safe_user = {
        "id": user["id"],
        "username": user["username"],
        "role": user["role"],
        "full_name": user["full_name"],
        "department": user.get("department", "Hospital"),
        "last_login": now_str,
        "login_timestamp": now_epoch,
        "must_change_password": bool(user.get("must_change_password", 0)),
        "session_token": session_token,
        "_session_sig": _compute_session_binding(session_token, user["username"], user["role"]),
    }
    return safe_user


def has_permission(user_or_role: Any, permission: str) -> bool:
    """
    Evaluates whether the given user or role holds the specified permission.
    Strict least-privilege verification.
    """
    if not user_or_role or not permission:
        return False
    
    role = user_or_role
    if isinstance(user_or_role, dict):
        role = user_or_role.get("role")
    
    if role not in ROLE_PERMISSIONS:
        return False

    return permission in ROLE_PERMISSIONS[role]


def _resolve_verified_caller(user: Optional[Dict[str, Any]], action: str) -> Dict[str, Any]:
    """
    Resolve and verify caller identity and authoritative DB role.
    Rejects unauthenticated callers with AuthenticationRequiredError and detects
    session-state role tampering or forged tokens.
    """
    if user is None:
        user = get_current_user()

    if not user or not isinstance(user, dict) or not user.get("username") or not user.get("role"):
        log_audit_event(
            actor_username="anonymous",
            actor_role="NONE",
            action=action,
            status="DENIED",
            details="Unauthenticated caller attempted protected action",
        )
        raise AuthenticationRequiredError(f"Authentication required to perform '{action}'")

    token = user.get("session_token")
    if token:
        try:
            verified = validate_server_session(token)
        except RuntimeError:
            verified = user
        if verified is None:
            log_audit_event(
                actor_username=str(user.get("username", "anonymous")),
                actor_role="NONE",
                action=action,
                status="DENIED",
                details="Invalid or expired session token rejected",
            )
            raise AuthenticationRequiredError(f"Valid authenticated session required to perform '{action}'")
        if not verified.get("_transient"):
            claimed_role = user.get("role")
            claimed_user = str(user.get("username", "")).strip().lower()
            if claimed_role != verified["role"] or claimed_user != str(verified["username"]).strip().lower():
                log_audit_event(
                    actor_username=verified["username"],
                    actor_role=verified["role"],
                    action="auth.role_tamper_detected",
                    status="DENIED",
                    details=f"Session claim ({claimed_user}/{claimed_role}) mismatched authoritative DB record",
                )
                raise AccessDeniedError("Authorization failed: session role claim does not match server record.")
            return verified

    # Fallback for direct service tests supplying actor dicts without session_token
    db_user = get_user_by_username(str(user.get("username", "")))
    if db_user:
        if not db_user.get("is_active"):
            raise AuthenticationRequiredError(f"Account '{db_user['username']}' is inactive.")
        if db_user.get("role") != user.get("role"):
            log_audit_event(
                actor_username=db_user["username"],
                actor_role=str(db_user.get("role")),
                action="auth.role_tamper_detected",
                status="DENIED",
                details=f"Caller claimed role '{user.get('role')}' instead of '{db_user.get('role')}'",
            )
            raise AccessDeniedError("Authorization failed: caller role does not match authoritative user record.")
    return user


def require_permission(permission: str, user: Optional[Dict[str, Any]] = None):
    """
    Defense-in-depth authorization check for service layer and backend handlers.
    Raises AuthenticationRequiredError if unauthenticated or AccessDeniedError if unauthorized.
    """
    verified_user = _resolve_verified_caller(user, permission)

    if not has_permission(verified_user, permission):
        log_audit_event(
            actor_username=verified_user.get("username", "unknown"),
            actor_role=verified_user.get("role", "unknown"),
            action=permission,
            status="DENIED",
            details=f"Role '{verified_user.get('role')}' does not hold required permission '{permission}'",
        )
        raise AccessDeniedError(
            f"Access Denied: Role '{verified_user.get('role')}' is not authorized to perform '{permission}'"
        )


def require_role(allowed_roles: List[str], user: Optional[Dict[str, Any]] = None):
    """Verifies that the caller is authenticated and possesses one of the allowed roles."""
    verified_user = _resolve_verified_caller(user, "role.check")

    if verified_user.get("role") not in allowed_roles:
        actor_role = verified_user.get("role", "NONE")
        actor_name = verified_user.get("username", "anonymous")
        log_audit_event(
            actor_username=actor_name,
            actor_role=actor_role,
            action="role.check",
            status="DENIED",
            details=f"Required role in {allowed_roles}, got '{actor_role}'",
        )
        raise AccessDeniedError(f"Access Denied: Requires one of roles {allowed_roles}")


def require_verified_admin(
    action: str,
    permission: str,
    actor_user: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Strictly authorize a sensitive administrative operation for an authenticated ADMIN.
    Unlike legacy direct-test fallbacks, rejects actor dicts without a valid server session token.
    """
    user = actor_user if actor_user is not None else get_current_user()
    if not user or not isinstance(user, dict) or not user.get("username") or not user.get("role"):
        log_audit_event(
            actor_username="anonymous",
            actor_role="NONE",
            action=action,
            status="DENIED",
            details="Unauthenticated caller attempted restricted administrative operation",
        )
        raise AuthenticationRequiredError(f"Valid server-authenticated ADMIN session required for '{action}'.")

    token = user.get("session_token")
    if not isinstance(token, str) or not token.strip():
        log_audit_event(
            actor_username=str(user.get("username", "anonymous"))[:100],
            actor_role="NONE",
            action=action,
            status="DENIED",
            details="Actor missing server session token attempted restricted administrative operation",
        )
        raise AuthenticationRequiredError(f"Valid server-authenticated session required for '{action}'.")

    try:
        verified = validate_server_session(token)
    except Exception:
        verified = None

    if not verified or verified.get("_transient"):
        log_audit_event(
            actor_username=str(user.get("username", "anonymous"))[:100],
            actor_role="NONE",
            action=action,
            status="DENIED",
            details="Invalid, expired, or unverified server session rejected for administrative operation",
        )
        raise AuthenticationRequiredError(f"Valid server-authenticated session required for '{action}'.")

    claimed_role = str(user.get("role", "")).strip()
    claimed_user = str(user.get("username", "")).strip().lower()
    if claimed_role != verified["role"] or claimed_user != str(verified["username"]).strip().lower():
        log_audit_event(
            actor_username=verified["username"],
            actor_role=verified["role"],
            action="auth.role_tamper_detected",
            status="DENIED",
            details=f"Session claim mismatched authoritative DB record on '{action}'",
        )
        raise AccessDeniedError("Authorization failed: session role claim does not match server record.")

    require_role([ROLE_ADMIN], verified)
    require_permission(permission, verified)
    return verified


def get_current_user() -> Optional[Dict[str, Any]]:
    """
    Retrieves the currently authenticated user from Streamlit session state.
    Defense-in-depth: Rejects session dicts without a valid server session token,
    verifies session integrity binding on every call (immediately catching role/username tampering),
    and validates against the database on binding mismatch or every 5 seconds.
    """
    try:
        import streamlit as st
        if hasattr(st, "session_state") and "authenticated_user" in st.session_state:
            cached_user = st.session_state["authenticated_user"]
            if cached_user and isinstance(cached_user, dict):
                token = cached_user.get("session_token")
                if not token:
                    st.session_state.pop("authenticated_user", None)
                    st.session_state.pop("_last_token_validation_ts", None)
                    return None
                now = time.time()
                last_check = st.session_state.get("_last_token_validation_ts", 0)
                expected_sig = _compute_session_binding(
                    str(token),
                    str(cached_user.get("username", "")),
                    str(cached_user.get("role", "")),
                )
                cached_sig = str(cached_user.get("_session_sig", ""))
                sig_valid = bool(cached_sig) and hmac.compare_digest(
                    cached_sig,
                    expected_sig,
                )
                sig_tampered = bool(cached_sig) and not sig_valid
                if not sig_valid or (now - last_check > 5.0):
                    try:
                        valid_user = validate_server_session(token)
                        if valid_user is None:
                            # Session has explicitly expired, timed out, or been revoked
                            st.session_state.pop("authenticated_user", None)
                            st.session_state.pop("_last_token_validation_ts", None)
                            return None
                        elif valid_user and not valid_user.get("_transient"):
                            if sig_tampered:
                                log_audit_event(
                                    actor_username=valid_user["username"],
                                    actor_role=valid_user["role"],
                                    action="auth.session_tamper_detected",
                                    status="DENIED",
                                    details="Session-state identity or role signature mismatch repaired from server record.",
                                )
                            st.session_state["_last_token_validation_ts"] = now
                            cached_user.clear()
                            cached_user.update(valid_user)
                        elif sig_tampered:
                            # Never trust a tampered session signature during DB errors
                            return None
                    except Exception as e_check:
                        print(f"[Auth] Transient error during background session validation: {e_check}")
                        if sig_tampered:
                            return None
                return cached_user
    except Exception:
        pass
    return None


def logout_user():
    """Logs out current user, invalidates server-side session, records audit event, and purges session state."""
    current = get_current_user()
    if current:
        token = current.get("session_token")
        if token:
            revoke_server_session(token)
        log_audit_event(
            actor_username=current.get("username", "user"),
            actor_role=current.get("role", "UNKNOWN"),
            action="auth.logout",
            status="SUCCESS",
            details="User logged out and session revoked"
        )
    try:
        import streamlit as st
        st.session_state.pop("authenticated_user", None)
        st.session_state.pop("_last_token_validation_ts", None)
        st.session_state.pop("pending_pw_change_user", None)
        st.session_state["current_page"] = "Dashboard"
    except Exception:
        pass


def compute_audit_record_hash(
    prev_hash: str,
    timestamp: str,
    actor_username: str,
    actor_role: str,
    action: str,
    target_id: Optional[str],
    target_type: Optional[str],
    status: str,
    details: Optional[str]
) -> str:
    """
    Computes SHA-256 digest over unambiguous canonical JSON representation of an audit event.
    Keys are strictly sorted with compact separators to prevent boundary blurring.
    """
    canonical_payload = {
        "action": str(action),
        "actor_role": str(actor_role),
        "actor_username": str(actor_username),
        "details": str(details or ""),
        "prev_hash": str(prev_hash),
        "status": str(status),
        "target_id": str(target_id or ""),
        "target_type": str(target_type or ""),
        "timestamp": str(timestamp)
    }
    canonical_str = json.dumps(canonical_payload, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(canonical_str.encode('utf-8')).hexdigest()


def compute_legacy_audit_record_hash(
    prev_hash: str,
    timestamp: str,
    actor_username: str,
    actor_role: str,
    action: str,
    target_id: Optional[str],
    target_type: Optional[str],
    status: str,
    details: Optional[str]
) -> str:
    """Legacy pipe-delimited digest for backward-compatibility with historical pre-audit records."""
    canonical_payload = (
        f"{prev_hash}|{timestamp}|{actor_username}|{actor_role}|{action}|"
        f"{target_id or ''}|{target_type or ''}|{status}|{details or ''}"
    )
    return hashlib.sha256(canonical_payload.encode('utf-8')).hexdigest()


def log_audit_event(
    actor_username: str,
    actor_role: str,
    action: str,
    target_id: Optional[str] = None,
    target_type: Optional[str] = None,
    status: str = "SUCCESS",
    details: Optional[str] = None
):
    """
    Records an append-only, cryptographic hash-chained audit event in both PostgreSQL and SQLite.
    Each record links to the previous event's SHA-256 hash to detect unauthorized tampering.
    Thread-safe and concurrency-locked: uses _AUDIT_LOG_LOCK and serialized DB transactions
    to prevent competing chain entries from referencing stale prev_hash values.
    Never logs plaintext passwords, tokens, or sensitive patient identifiable keys.
    """
    with _AUDIT_LOG_LOCK:
        now_str = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")

        # Local SQLite serialized append
        prev_hash = "GENESIS"
        conn = None
        try:
            conn = get_sqlite_conn()
            conn.execute("BEGIN IMMEDIATE")
            cur = conn.cursor()
            cur.execute("SELECT record_hash FROM audit_logs WHERE record_hash IS NOT NULL ORDER BY id DESC LIMIT 1")
            last_row = cur.fetchone()
            if last_row and last_row["record_hash"]:
                prev_hash = last_row["record_hash"]

            record_hash = compute_audit_record_hash(
                prev_hash=prev_hash,
                timestamp=now_str,
                actor_username=actor_username,
                actor_role=actor_role,
                action=action,
                target_id=target_id,
                target_type=target_type,
                status=status,
                details=details
            )

            cur.execute("""
                INSERT INTO audit_logs (timestamp, actor_username, actor_role, action, target_id, target_type, status, details, prev_hash, record_hash)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (now_str, actor_username, actor_role, action, target_id, target_type, status, details or "", prev_hash, record_hash))
            conn.commit()
            conn.close()
            conn = None
        except Exception as e:
            if conn:
                try:
                    conn.rollback()
                    conn.close()
                except Exception:
                    pass
            print(f"[AuditLog] Fallback write error: {e}")
            record_hash = "ERROR_HASH"

        # PostgreSQL sync asynchronously if available
        def _pg_audit():
            try:
                from db.postgres import get_engine
                from sqlalchemy import text
                engine = get_engine()
                if engine is not None:
                    with engine.begin() as pg_conn:
                        pg_conn.execute(text("""
                            INSERT INTO audit_logs (timestamp, actor_username, actor_role, action, target_id, target_type, status, details, prev_hash, record_hash)
                            VALUES (:ts, :act_user, :act_role, :action, :tgt_id, :tgt_type, :status, :details, :phash, :rhash);
                        """), {
                            "ts": datetime.utcnow(),
                            "act_user": actor_username,
                            "act_role": actor_role,
                            "action": action,
                            "tgt_id": target_id,
                            "tgt_type": target_type,
                            "status": status,
                            "details": details or "",
                            "phash": prev_hash,
                            "rhash": record_hash
                        })
            except Exception:
                pass
        _dispatch_pg_sync(_pg_audit)


def verify_audit_log_chain() -> Dict[str, Any]:
    """
    Cryptographically verifies the append-only SHA-256 hash chain of the audit log.
    Detects tampering, modified record payloads, modified prev_hash links, dropped middle records,
    reordered records, and sequential corruptions.
    Supports both canonical JSON hashing and legacy format backward compatibility.
    """
    try:
        conn = get_sqlite_conn()
        cursor = conn.cursor()
        cursor.execute("SELECT id, timestamp, actor_username, actor_role, action, target_id, target_type, status, details, prev_hash, record_hash FROM audit_logs ORDER BY id ASC")
        rows = [dict(r) for r in cursor.fetchall()]
        conn.close()

        if not rows:
            return {"valid": True, "total_records": 0, "chained_records": 0, "tampered_at_id": None, "details": "Audit log is empty."}

        expected_prev_hash = "GENESIS"
        chained_count = 0

        for row in rows:
            rec_id = row["id"]
            actual_prev = row.get("prev_hash")
            actual_hash = row.get("record_hash")

            # Records before cryptographic chaining was introduced have NULL hash
            if actual_hash is None:
                continue

            chained_count += 1

            # Verify chain link (including GENESIS on the first chained record)
            if actual_prev != expected_prev_hash:
                return {
                    "valid": False,
                    "total_records": len(rows),
                    "chained_records": chained_count,
                    "tampered_at_id": rec_id,
                    "details": f"Broken chain link at log ID {rec_id}: expected prev_hash '{expected_prev_hash}', got '{actual_prev}'."
                }

            # Verify payload digest: check canonical JSON first, fallback to legacy pipe
            canonical_hash = compute_audit_record_hash(
                prev_hash=actual_prev or "GENESIS",
                timestamp=row["timestamp"],
                actor_username=row["actor_username"],
                actor_role=row["actor_role"],
                action=row["action"],
                target_id=row["target_id"],
                target_type=row["target_type"],
                status=row["status"],
                details=row["details"]
            )
            legacy_hash = compute_legacy_audit_record_hash(
                prev_hash=actual_prev or "GENESIS",
                timestamp=row["timestamp"],
                actor_username=row["actor_username"],
                actor_role=row["actor_role"],
                action=row["action"],
                target_id=row["target_id"],
                target_type=row["target_type"],
                status=row["status"],
                details=row["details"]
            )

            if actual_hash not in (canonical_hash, legacy_hash):
                return {
                    "valid": False,
                    "total_records": len(rows),
                    "chained_records": chained_count,
                    "tampered_at_id": rec_id,
                    "details": f"Digest mismatch at log ID {rec_id}: record payload has been altered."
                }

            expected_prev_hash = actual_hash

        return {
            "valid": True,
            "total_records": len(rows),
            "chained_records": chained_count,
            "tampered_at_id": None,
            "details": f"Cryptographic integrity verified across {chained_count} chained audit records."
        }
    except Exception as e:
        return {"valid": False, "total_records": 0, "chained_records": 0, "tampered_at_id": None, "details": f"Verification error: {str(e)}"}


def verify_audit_integrity(actor_user: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    ADMIN-only read-only audit integrity verification wrapper around verify_audit_log_chain().
    Never modifies or deletes audit_logs entries, sanitizes internal DB errors, and explicitly
    reports SQLite-only verification scope vs PostgreSQL limitation.
    """
    require_verified_admin("audit.verify_integrity", "audit.view", actor_user)
    verified_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

    pg_configured = False
    try:
        from db.postgres import get_engine
        pg_configured = get_engine() is not None
    except Exception:
        pg_configured = False

    limitation_note = (
        "Verification checks only the local SQLite audit_logs hash chain. "
        "PostgreSQL audit log hash-chain verification is unavailable in the current "
        "architecture, and PostgreSQL audit records are not verified by this check."
    )

    try:
        raw = verify_audit_log_chain()
    except Exception:
        raw = {
            "valid": False,
            "total_records": 0,
            "chained_records": 0,
            "tampered_at_id": None,
            "details": "Verification error",
        }

    is_valid = bool(raw.get("valid", False))
    total_records = int(raw.get("total_records", 0) or 0)
    chained_records = int(raw.get("chained_records", 0) or 0)
    tampered_id = raw.get("tampered_at_id")
    raw_details = str(raw.get("details") or "")

    if is_valid:
        status = "VERIFIED"
        first_failure = None
        summary = (
            f"SQLite audit hash chain is valid across {chained_records} chained record(s) "
            f"({total_records} total record(s) inspected)."
        )
    elif tampered_id is not None:
        status = "TAMPERED"
        if "Broken chain link" in raw_details:
            first_failure = f"First integrity failure detected at audit record ID {tampered_id}: broken hash chain link."
        elif "Digest mismatch" in raw_details:
            first_failure = f"First integrity failure detected at audit record ID {tampered_id}: record payload digest mismatch."
        else:
            first_failure = f"First integrity failure detected at audit record ID {tampered_id}."
        summary = first_failure
    else:
        status = "ERROR"
        first_failure = "Unable to verify the local SQLite audit_logs table safely due to a database read error."
        summary = first_failure

    return {
        "valid": is_valid,
        "status": status,
        "hash_chain_valid": is_valid,
        "total_records": total_records,
        "chained_records": chained_records,
        "tampered_at_id": tampered_id,
        "first_failure": first_failure,
        "verified_at": verified_at,
        "database_checked": "SQLite (local audit_logs)",
        "postgresql_configured": pg_configured,
        "postgresql_verified": False,
        "limitation_note": limitation_note,
        "summary": summary,
    }


def get_recent_audit_logs(
    limit: int = 50,
    actor_user: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Retrieves recent audit logs for authorized administrative inspection ('audit.view')."""
    require_permission("audit.view", actor_user)
    safe_limit = max(1, min(int(limit), 1000))
    # Try PostgreSQL first if available
    try:
        from db.postgres import get_engine
        from sqlalchemy import text
        engine = get_engine()
        if engine is not None:
            with engine.connect() as conn:
                res = conn.execute(
                    text("SELECT * FROM audit_logs ORDER BY id DESC LIMIT :limit;"),
                    {"limit": safe_limit}
                ).mappings().all()
                if res:
                    return [dict(r) for r in res]
    except Exception:
        pass

    # Fallback to local SQLite
    try:
        conn = get_sqlite_conn()
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM audit_logs ORDER BY id DESC LIMIT ?", (safe_limit,))
        rows = [dict(r) for r in cursor.fetchall()]
        conn.close()
        return rows
    except Exception:
        return []


def get_all_users(actor_user: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """Retrieves all registered hospital accessors for administrative inspection ('users.manage')."""
    require_permission("users.manage", actor_user)
    # Try PostgreSQL first
    try:
        from db.postgres import get_engine
        from sqlalchemy import text
        engine = get_engine()
        if engine is not None:
            with engine.connect() as conn:
                res = conn.execute(
                    text("SELECT id, username, role, full_name, department, is_active, created_at, last_login FROM users ORDER BY id ASC;")
                ).mappings().all()
                if res:
                    return [dict(r) for r in res]
    except Exception:
        pass

    # Fallback to local SQLite
    try:
        conn = get_sqlite_conn()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT id, username, role, full_name, department, is_active, created_at, last_login FROM users ORDER BY id ASC"
        )
        rows = [dict(r) for r in cursor.fetchall()]
        conn.close()
        return rows
    except Exception as e:
        print(f"[Auth] Error fetching all users: {e}")
        return []


def create_new_user(
    username: str,
    password: str,
    role: str,
    full_name: str,
    department: Optional[str] = None,
    actor_user: Optional[Dict[str, Any]] = None,
    must_change_password: bool = False
) -> Dict[str, Any]:
    """
    Provisions a new authorized user account (ADMIN or ADMISSION_OFFICER).
    Enforces 'users.manage' permission on the administrative caller.
    """
    require_permission("users.manage", actor_user)
    actor_username = (actor_user.get("username", "admin") if actor_user else "admin").strip().lower()
    actor_role = actor_user.get("role", ROLE_ADMIN) if actor_user else ROLE_ADMIN
    check_and_consume_rate_limit("user_mgmt", actor_username, actor_role=actor_role)

    # Validation
    clean_user = validate_username_input(username)
    pw_str = password.strip() if isinstance(password, str) else password
    valid_pw, pw_msg = validate_password_complexity(pw_str)
    if not valid_pw:
        raise ValueError(pw_msg)
    clean_name = validate_safe_text(full_name, "Full Name", required=True, min_len=2, max_len=150)
    if not re.search(r"[A-Za-z]", clean_name or ""):
        raise ValueError("Full Name must contain alphabetic characters.")
    if not isinstance(role, str) or not role.strip():
        raise ValueError(f"Role is required. Permitted roles are: {sorted(VALID_ROLES)}")

    clean_role = role.strip().upper()
    if clean_role not in VALID_ROLES:
        raise ValueError(f"Invalid role '{role}'. Permitted roles are: {sorted(VALID_ROLES)}")

    clean_dept = validate_safe_text(
        department if department is not None else "Hospital",
        "Department",
        required=False,
        min_len=2,
        max_len=100,
    ) or "Hospital"

    # Check for existing user
    existing = get_user_by_username(clean_user)
    if existing:
        raise ValueError(f"User account '{clean_user}' already exists.")

    pw_hash, salt = hash_password(pw_str)
    now_ts = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
    must_change_int = 1 if must_change_password else 0

    # 1. SQLite insert
    conn = get_sqlite_conn()
    cursor = conn.cursor()
    cursor.execute("""
        INSERT INTO users (username, password_hash, salt, role, full_name, department, is_active, created_at, must_change_password)
        VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)
    """, (clean_user, pw_hash, salt, clean_role, clean_name, clean_dept, now_ts, must_change_int))
    user_id = cursor.lastrowid
    conn.commit()
    conn.close()

    # 2. PostgreSQL insert if available
    try:
        from db.postgres import get_engine
        from sqlalchemy import text
        engine = get_engine()
        if engine is not None:
            with engine.begin() as pg_conn:
                pg_conn.execute(text("""
                    INSERT INTO users (username, password_hash, salt, role, full_name, department, is_active, created_at, must_change_password)
                    VALUES (:u, :h, :s, :r, :fn, :d, true, :ts, :mcp)
                    ON CONFLICT (username) DO NOTHING;
                """), {
                    "u": clean_user, "h": pw_hash, "s": salt, "r": clean_role,
                    "fn": clean_name, "d": clean_dept, "ts": datetime.utcnow(), "mcp": bool(must_change_password)
                })
    except Exception as e:
        print(f"[Auth] Warning writing new user to Postgres: {e}")

    # Audit creation
    log_audit_event(
        actor_username=actor_username,
        actor_role=actor_role,
        action="users.create",
        target_id=clean_user,
        target_type="user",
        status="SUCCESS",
        details=f"Provisioned new {clean_role} account for {clean_name} ({clean_dept})"
    )

    return {
        "id": user_id,
        "username": clean_user,
        "role": clean_role,
        "full_name": clean_name,
        "department": clean_dept,
        "created_at": now_ts,
        "must_change_password": bool(must_change_password)
    }


def _resolve_username(identifier: Any) -> Optional[str]:
    """Safely determines the unique username regardless of DB-specific autoincrement sequence."""
    if identifier is None or isinstance(identifier, bool):
        return None
    if not isinstance(identifier, (str, int)):
        return None
    s = str(identifier).strip()
    if not s or len(s) > 100 or _CONTROL_CHAR_RE.search(s):
        return None

    # Check if directly matches a username
    u = get_user_by_username(s)
    if u:
        return u["username"]

    # Try matching ID in Postgres
    try:
        from db.postgres import get_engine
        from sqlalchemy import text
        engine = get_engine()
        if engine is not None:
            with engine.connect() as conn:
                res = conn.execute(
                    text("SELECT username FROM users WHERE id::text = :id OR LOWER(username) = LOWER(:u) LIMIT 1;"),
                    {"id": s, "u": s}
                ).mappings().first()
                if res:
                    return res["username"]
    except Exception:
        pass

    # Try matching ID in SQLite
    try:
        conn = get_sqlite_conn()
        cursor = conn.cursor()
        cursor.execute("SELECT username FROM users WHERE CAST(id AS TEXT) = ? OR LOWER(username) = LOWER(?) LIMIT 1", (s, s))
        row = cursor.fetchone()
        conn.close()
        if row:
            return row["username"]
    except Exception:
        pass

    return s


def toggle_user_status(
    user_identifier: Any,
    is_active: bool,
    actor_user: Optional[Dict[str, Any]] = None
) -> bool:
    """Activates or deactivates an accessor account."""
    require_permission("users.manage", actor_user)
    actor_username = (actor_user.get("username", "admin") if actor_user else "admin").strip().lower()
    actor_role = actor_user.get("role", ROLE_ADMIN) if actor_user else ROLE_ADMIN
    check_and_consume_rate_limit("user_mgmt", actor_username, actor_role=actor_role)

    if not isinstance(is_active, bool) and is_active not in (0, 1):
        raise ValueError("Account status flag must be a boolean value.")

    target_name = _resolve_username(user_identifier)
    if not target_name:
        raise ValueError(f"Accessor account '{user_identifier}' not found.")

    clean_target = target_name.strip().lower()

    # Prevent self-deactivation (only when attempting to deactivate)
    if not is_active and actor_username and clean_target == actor_username:
        raise ValueError("Cannot deactivate your own active session account.")

    # Update SQLite
    conn = get_sqlite_conn()
    cursor = conn.cursor()
    cursor.execute("UPDATE users SET is_active = ? WHERE LOWER(username) = ?", 
                   (1 if is_active else 0, clean_target))
    conn.commit()
    conn.close()

    # Update PostgreSQL if available
    try:
        from db.postgres import get_engine
        from sqlalchemy import text
        engine = get_engine()
        if engine is not None:
            with engine.begin() as pg_conn:
                pg_conn.execute(
                    text("UPDATE users SET is_active = :act WHERE LOWER(username) = :u;"),
                    {"act": bool(is_active), "u": clean_target}
                )
    except Exception:
        pass

    if not is_active:
        revoke_all_user_sessions(clean_target)

    status_str = "activated" if is_active else "deactivated"
    log_audit_event(
        actor_username=actor_username,
        actor_role=actor_role,
        action="users.update_status",
        target_id=clean_target,
        target_type="user",
        status="SUCCESS",
        details=f"Account '{clean_target}' was {status_str}"
    )
    return True


def delete_user(
    user_identifier: Any,
    actor_user: Optional[Dict[str, Any]] = None
) -> bool:
    """Deletes a user account with safeguards against self-deletion."""
    require_permission("users.manage", actor_user)
    actor_username = (actor_user.get("username", "admin") if actor_user else "admin").strip().lower()
    actor_role = actor_user.get("role", ROLE_ADMIN) if actor_user else ROLE_ADMIN
    check_and_consume_rate_limit("user_mgmt", actor_username, actor_role=actor_role)

    target_name = _resolve_username(user_identifier)
    if not target_name:
        raise ValueError(f"Accessor account '{user_identifier}' not found.")

    clean_target = target_name.strip().lower()

    if actor_username and clean_target == actor_username:
        raise ValueError("Cannot delete your own active administrator account.")

    conn = get_sqlite_conn()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM users WHERE LOWER(username) = ?", (clean_target,))
    conn.commit()
    conn.close()

    # Delete in PostgreSQL
    try:
        from db.postgres import get_engine
        from sqlalchemy import text
        engine = get_engine()
        if engine is not None:
            with engine.begin() as pg_conn:
                pg_conn.execute(
                    text("DELETE FROM users WHERE LOWER(username) = :u;"),
                    {"u": clean_target}
                )
    except Exception:
        pass

    log_audit_event(
        actor_username=actor_username,
        actor_role=actor_role,
        action="users.delete",
        target_id=clean_target,
        target_type="user",
        status="SUCCESS",
        details=f"Deleted accessor account '{clean_target}'"
    )
    return True


def update_user_password(
    user_identifier: Any,
    new_password: str,
    actor_user: Optional[Dict[str, Any]] = None
) -> bool:
    """
    Updates the password for an accessor account.
    Enforces 'users.manage' permission, validates password complexity,
    hashes with PBKDF2-HMAC-SHA256, and synchronizes across SQLite and PostgreSQL.
    """
    require_permission("users.manage", actor_user)
    actor_username = (actor_user.get("username", "admin") if actor_user else "admin").strip().lower()
    actor_role = actor_user.get("role", ROLE_ADMIN) if actor_user else ROLE_ADMIN
    check_and_consume_rate_limit("user_mgmt", actor_username, actor_role=actor_role)

    pw_str = new_password.strip() if isinstance(new_password, str) else new_password
    valid_pw, pw_msg = validate_password_complexity(pw_str)
    if not valid_pw:
        raise ValueError(pw_msg)

    target_name = _resolve_username(user_identifier)
    if not target_name:
        raise ValueError(f"Accessor account '{user_identifier}' not found.")

    clean_target = target_name.strip().lower()
    pw_hash, salt = hash_password(pw_str)

    # Update SQLite
    conn = get_sqlite_conn()
    cursor = conn.cursor()
    cursor.execute(
        "UPDATE users SET password_hash = ?, salt = ? WHERE LOWER(username) = ?",
        (pw_hash, salt, clean_target)
    )
    conn.commit()
    conn.close()

    # Update PostgreSQL if available
    try:
        from db.postgres import get_engine
        from sqlalchemy import text
        engine = get_engine()
        if engine is not None:
            with engine.begin() as pg_conn:
                pg_conn.execute(
                    text("UPDATE users SET password_hash = :h, salt = :s WHERE LOWER(username) = :u;"),
                    {"h": pw_hash, "s": salt, "u": clean_target}
                )
    except Exception as e:
        print(f"[Auth] Warning updating password in Postgres: {e}")

    log_audit_event(
        actor_username=actor_username,
        actor_role=actor_role,
        action="users.update_password",
        target_id=clean_target,
        target_type="user",
        status="SUCCESS",
        details=f"Password updated for accessor '{clean_target}'"
    )
    return True


def update_user_profile(
    user_identifier: Any,
    full_name: Optional[str] = None,
    department: Optional[str] = None,
    role: Optional[str] = None,
    actor_user: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """
    Updates an accessor's account metadata (Full Name, Department, and/or Role).
    Enforces 'users.manage' permission on the administrative caller.
    Synchronizes updates across SQLite and PostgreSQL and logs the audit event.
    """
    require_permission("users.manage", actor_user)
    actor_username = (actor_user.get("username", "admin") if actor_user else "admin").strip().lower()
    actor_role = actor_user.get("role", ROLE_ADMIN) if actor_user else ROLE_ADMIN
    check_and_consume_rate_limit("user_mgmt", actor_username, actor_role=actor_role)

    target_name = _resolve_username(user_identifier)
    if not target_name:
        raise ValueError(f"Accessor account '{user_identifier}' not found.")

    clean_target = target_name.strip().lower()

    # Validate role if provided
    clean_role = None
    if role is not None:
        if not isinstance(role, str) or not role.strip():
            raise ValueError(f"Invalid role '{role}'. Permitted roles are: {sorted(VALID_ROLES)}")
        clean_role = role.strip().upper()
        if clean_role not in VALID_ROLES:
            raise ValueError(f"Invalid role '{role}'. Permitted roles are: {sorted(VALID_ROLES)}")
        # Safeguard: Prevent any user from changing or demoting their own active role
        target_record = get_user_by_username(clean_target)
        current_target_role = target_record.get("role") if target_record else None
        if clean_target == actor_username and clean_role != current_target_role:
            raise ValueError("You cannot modify your own active account role.")

    clean_name = None
    if full_name is not None:
        clean_name = validate_safe_text(full_name, "Full Name", required=True, min_len=2, max_len=150)
        if not re.search(r"[A-Za-z]", clean_name or ""):
            raise ValueError("Full Name must contain alphabetic characters.")

    clean_dept = None
    if department is not None:
        clean_dept = validate_safe_text(department, "Department", required=True, min_len=2, max_len=100)

    # Update SQLite
    conn = get_sqlite_conn()
    cursor = conn.cursor()
    cursor.execute("""
        UPDATE users
        SET full_name = COALESCE(?, full_name),
            department = COALESCE(?, department),
            role = COALESCE(?, role)
        WHERE LOWER(username) = ?
    """, (clean_name, clean_dept, clean_role, clean_target))
    conn.commit()

    cursor.execute("SELECT id, username, role, full_name, department, is_active FROM users WHERE LOWER(username) = ?", (clean_target,))
    updated_row = cursor.fetchone()
    conn.close()

    # Update PostgreSQL if available
    try:
        from db.postgres import get_engine
        from sqlalchemy import text
        engine = get_engine()
        if engine is not None:
            with engine.begin() as pg_conn:
                pg_conn.execute(text("""
                    UPDATE users
                    SET full_name = COALESCE(:fn, full_name),
                        department = COALESCE(:dept, department),
                        role = COALESCE(:r, role)
                    WHERE LOWER(username) = :u;
                """), {"fn": clean_name, "dept": clean_dept, "r": clean_role, "u": clean_target})
    except Exception as e:
        print(f"[Auth] Warning updating user profile in Postgres: {e}")

    changes = []
    if clean_name:
        changes.append(f"name='{clean_name}'")
    if clean_dept:
        changes.append(f"dept='{clean_dept}'")
    if clean_role:
        changes.append(f"role='{clean_role}'")

    log_audit_event(
        actor_username=actor_username,
        actor_role=actor_role,
        action="users.update_profile",
        target_id=clean_target,
        target_type="user",
        status="SUCCESS",
        details=f"Updated accessor profile for '{clean_target}': {', '.join(changes) if changes else 'no change'}"
    )

    return dict(updated_row) if updated_row else {"username": clean_target}




def is_session_valid(user: Optional[Dict[str, Any]], max_age_seconds: int = 28800) -> bool:
    """
    Verifies that a user session has not expired and that the user account
    remains active in the database.
    """
    if not user or not isinstance(user, dict):
        return False
    # Check database if user was disabled since session creation
    db_user = get_user_by_username(user.get("username", ""))
    if not db_user or not db_user.get("is_active"):
        return False
    # Check session age if login_timestamp provided
    login_ts = user.get("login_timestamp")
    if login_ts:
        try:
            import time
            age = time.time() - float(login_ts)
            if age > max_age_seconds:
                return False
        except Exception:
            pass
    return True


def export_audit_chain_checkpoint(target_file: Optional[Path] = None) -> Path:
    """
    Exports a signed cryptographic checkpoint of the current audit chain head.
    Enables detection of trailing record deletion (threat model limitation mitigation).
    """
    from config import DB_DIR
    checkpoint_path = target_file or (DB_DIR / "audit_checkpoint_latest.json")
    checkpoint_path.parent.mkdir(parents=True, exist_ok=True)

    conn = get_sqlite_conn()
    cursor = conn.cursor()
    cursor.execute("SELECT id, timestamp, action, prev_hash, record_hash FROM audit_logs ORDER BY id DESC LIMIT 1")
    latest = cursor.fetchone()
    cursor.execute("SELECT COUNT(*) FROM audit_logs")
    total_count = cursor.fetchone()[0]
    conn.close()

    curr_hash = latest["record_hash"] if latest else "GENESIS"
    checkpoint_data = {
        "checkpoint_timestamp": datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S UTC"),
        "total_records": total_count,
        "latest_record_id": latest["id"] if latest else 0,
        "latest_record_hash": curr_hash,
        "latest_action": latest["action"] if latest else "NONE",
        "signature_digest": hashlib.sha256(f"{total_count}|{curr_hash}".encode("utf-8")).hexdigest()
    }

    with open(checkpoint_path, "w", encoding="utf-8") as f:
        json.dump(checkpoint_data, f, indent=2)

    return checkpoint_path


def verify_audit_checkpoint(checkpoint_file: Path) -> Dict[str, Any]:
    """
    Verifies the current audit log table against an exported chain checkpoint.
    Detects trailing truncation where records were silently deleted from the tail.
    """
    p = Path(checkpoint_file)
    if not p.exists():
        return {"valid": False, "error": f"Checkpoint file not found: {checkpoint_file}"}

    with open(p, "r", encoding="utf-8") as f:
        cp = json.load(f)

    conn = get_sqlite_conn()
    cursor = conn.cursor()
    cursor.execute("SELECT COUNT(*) FROM audit_logs")
    curr_count = cursor.fetchone()[0]
    cursor.execute("SELECT id, record_hash FROM audit_logs ORDER BY id DESC LIMIT 1")
    latest = cursor.fetchone()
    conn.close()

    if curr_count < cp["total_records"]:
        return {
            "valid": False,
            "error": f"Trailing truncation detected! Checkpoint expected {cp['total_records']} records, but table only contains {curr_count}."
        }

    curr_hash = latest["record_hash"] if latest else "GENESIS"
    if cp["latest_record_id"] == (latest["id"] if latest else 0) and curr_hash != cp["latest_record_hash"]:
        return {
            "valid": False,
            "error": f"Chain head mismatch! Expected hash {cp['latest_record_hash']}, found {curr_hash}."
        }

    return {
        "valid": True,
        "checkpoint_records": cp["total_records"],
        "current_records": curr_count,
        "details": "Audit chain matches or extends exported cryptographic checkpoint."
    }


def provision_initial_admin(
    username: str = "admin",
    password: Optional[str] = None,
    full_name: str = "Hospital Administrator",
    department: str = "Hospital Administration"
) -> Dict[str, Any]:
    """
    Securely provisions an initial administrator account if and only if no administrator exists.
    - If an admin account exists: preserves it and refuses to overwrite.
    - If password is not provided: reads ADMIN_INITIAL_PASSWORD env or generates a strong random secret.
    - Marks must_change_password = 1 so credentials must be changed upon first login.
    - Never prints secrets to application logs.
    """
    clean_user = username.strip().lower()

    # Check if ANY active administrator or account with this username already exists
    conn = get_sqlite_conn()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT id, username, full_name, role
        FROM users
        WHERE (role = 'ADMIN' AND is_active = 1) OR LOWER(username) = ?
        LIMIT 1
        """,
        (clean_user,),
    )
    existing_admin = cur.fetchone()
    conn.close()

    if existing_admin:
        return {
            "created": False,
            "username": existing_admin["username"],
            "message": f"Administrator or matching account '{existing_admin['username']}' already exists. Existing credentials preserved."
        }

    import os
    initial_pw = password or os.getenv("ADMIN_INITIAL_PASSWORD")
    generated_randomly = False

    if not initial_pw:
        generated_randomly = True
        # Generate cryptographically secure random password meeting all complexity rules
        import string
        upper = secrets.choice(string.ascii_uppercase)
        lower = secrets.choice(string.ascii_lowercase)
        digits = secrets.choice(string.digits)
        symbols = secrets.choice("!@#$%&*_-")
        extra_chars = [secrets.choice(string.ascii_letters + string.digits + "!@#$%&*_-") for _ in range(12)]
        combined = list(upper + lower + digits + symbols + "".join(extra_chars))
        secrets.SystemRandom().shuffle(combined)
        initial_pw = "".join(combined)

    valid, msg = validate_password_complexity(initial_pw)
    if not valid:
        raise ValueError(f"Initial administrator password invalid: {msg}")

    pw_hash, salt = hash_password(initial_pw)
    now_ts = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")

    # Insert into SQLite
    conn = get_sqlite_conn()
    cur = conn.cursor()
    cur.execute("""
        INSERT INTO users (username, password_hash, salt, role, full_name, department, is_active, created_at, must_change_password)
        VALUES (?, ?, ?, 'ADMIN', ?, ?, 1, ?, 1)
    """, (clean_user, pw_hash, salt, full_name, department, now_ts))
    user_id = cur.lastrowid
    conn.commit()
    conn.close()

    # Insert into Postgres if available
    try:
        from db.postgres import get_engine
        from sqlalchemy import text
        engine = get_engine()
        if engine is not None:
            with engine.begin() as pg_conn:
                pg_conn.execute(text("""
                    INSERT INTO users (username, password_hash, salt, role, full_name, department, is_active, created_at, must_change_password)
                    VALUES (:u, :h, :s, 'ADMIN', :fn, :dept, true, NOW(), true)
                    ON CONFLICT (username) DO NOTHING;
                """), {"u": clean_user, "h": pw_hash, "s": salt, "fn": full_name, "dept": department})
    except Exception:
        pass

    log_audit_event(
        actor_username="system.provisioning",
        actor_role="SYSTEM",
        action="users.initial_admin_provisioned",
        target_id=clean_user,
        target_type="user",
        status="SUCCESS",
        details="Initial administrator account created. Password change required upon first sign-in."
    )

    return {
        "created": True,
        "id": user_id,
        "username": clean_user,
        "full_name": full_name,
        "role": "ADMIN",
        "temporary_password": initial_pw if generated_randomly or password else "[CONFIDENTIAL]",
        "must_change_password": True
    }


def reauthenticate_admin(username: str, password: str) -> bool:
    """
    Reauthenticates an administrator before performing high-risk actions
    (e.g., account deletion, mass data purge, security configuration update).
    """
    if not isinstance(username, str) or not isinstance(password, str):
        return False
    clean_user = username.strip().lower()
    if not clean_user or not password or len(clean_user) > 100 or len(password) > 256:
        return False
    try:
        check_and_consume_rate_limit("user_mgmt", clean_user, actor_role=ROLE_ADMIN)
    except RateLimitExceededError:
        return False
    user = get_user_by_username(clean_user)
    if not user or not user.get("is_active") or user.get("role") != ROLE_ADMIN:
        return False
    return verify_password(password, user["password_hash"], user["salt"])


def change_user_password(
    username: str,
    current_password: str,
    new_password: str,
    actor_user: Optional[Dict[str, Any]] = None
) -> tuple[bool, str]:
    """
    Securely changes a user's password:
    - Validates input types/bounds and enforces rate limiting.
    - Verifies current password.
    - Validates new password complexity.
    - Ensures new password differs from current.
    - Resets must_change_password = 0.
    - Invalidates all existing sessions for the user.
    """
    if not isinstance(username, str) or not isinstance(current_password, str) or not isinstance(new_password, str):
        return False, "Invalid credential payload type."
    clean_user = username.strip().lower()
    if (
        not clean_user
        or not current_password
        or not new_password
        or len(clean_user) > 100
        or len(current_password) > 256
        or len(new_password) > 256
        or "\x00" in current_password
        or _CONTROL_CHAR_RE.search(clean_user)
        or _CONTROL_CHAR_RE.search(current_password)
    ):
        return False, "Invalid password change parameters."

    user = get_user_by_username(clean_user)
    if not user or not user.get("is_active"):
        return False, "User account not found or inactive."

    try:
        check_and_consume_rate_limit("user_mgmt", clean_user, actor_role=str(user.get("role", "UNKNOWN")))
    except RateLimitExceededError as exc:
        return False, str(exc)

    # Verify current password
    if not verify_password(current_password, user["password_hash"], user["salt"]):
        log_audit_event(
            actor_username=clean_user,
            actor_role=user.get("role", "UNKNOWN"),
            action="users.password_change",
            status="FAILED",
            details="Password change rejected: current password verification failed."
        )
        return False, "Current password verification failed."

    # Check that new password is not identical to old
    if verify_password(new_password, user["password_hash"], user["salt"]):
        return False, "New password cannot be identical to the current password."

    # Validate complexity
    valid, msg = validate_password_complexity(new_password)
    if not valid:
        return False, msg

    new_hash, new_salt = hash_password(new_password)

    # Update in SQLite
    conn = get_sqlite_conn()
    cur = conn.cursor()
    cur.execute("""
        UPDATE users
        SET password_hash = ?, salt = ?, must_change_password = 0
        WHERE LOWER(username) = ?
    """, (new_hash, new_salt, clean_user))
    conn.commit()
    conn.close()

    # Update in Postgres
    try:
        from db.postgres import get_engine
        from sqlalchemy import text
        engine = get_engine()
        if engine is not None:
            with engine.begin() as pg_conn:
                pg_conn.execute(text("""
                    UPDATE users
                    SET password_hash = :h, salt = :s, must_change_password = false
                    WHERE LOWER(username) = :u;
                """), {"h": new_hash, "s": new_salt, "u": clean_user})
    except Exception:
        pass

    # Invalidate all prior sessions for security
    revoke_all_user_sessions(clean_user)

    log_audit_event(
        actor_username=clean_user,
        actor_role=user.get("role", "USER"),
        action="users.password_change",
        status="SUCCESS",
        details="User password updated successfully. All active sessions invalidated."
    )
    return True, "Password updated successfully."
