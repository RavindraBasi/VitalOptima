"""
VitalOptima Authentication, Session Security & Centralized RBAC Engine
Provides NIST-compliant PBKDF2-HMAC-SHA256 password hashing, trusted role verification,
defense-in-depth permission enforcement, session handling, and tamper-resistant audit logging.
"""
import hashlib
import os
import secrets
import sqlite3
import threading
import time
import re
from typing import Optional, Dict, Any, List, Set
from pathlib import Path

from config import get_logger, utc_now_naive, utc_now_str
from services.auth_audit import (
    _AUDIT_LOG_LOCK as _AUDIT_LOG_LOCK,
    compute_audit_record_hash as compute_audit_record_hash,
    compute_legacy_audit_record_hash as compute_legacy_audit_record_hash,
    export_audit_chain_checkpoint as export_audit_chain_checkpoint,
    get_recent_audit_logs as get_recent_audit_logs,
    log_audit_event,
    verify_audit_checkpoint as verify_audit_checkpoint,
    verify_audit_log_chain as verify_audit_log_chain,
)

logger = get_logger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parent.parent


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
        "resources.manage",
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


# Login attempt throttling tracker: {username: [timestamp1, timestamp2, ...]}
_FAILED_LOGINS = {}
_FAILED_LOGIN_LOCK = threading.Lock()
MAX_FAILED_ATTEMPTS = 5
LOCKOUT_WINDOW_SECONDS = 900  # 15 minutes
MAX_FAILED_IP_ATTEMPTS = 15
SESSION_IDLE_TIMEOUT_SECONDS = 1800       # 30 minutes
SESSION_ABSOLUTE_LIFETIME_SECONDS = 28800  # 8 hours

# Timing attack mitigation static dummy salt
_DUMMY_SALT = "0" * 32

# Modern cryptographic parameters (OWASP Password Storage Cheat Sheet recommendation for PBKDF2-HMAC-SHA256)
DEFAULT_PBKDF2_ITERATIONS = 600000
LEGACY_PBKDF2_ITERATIONS = 100000


def validate_password_complexity(password: str) -> tuple[bool, str]:
    """
    Validates password complexity against healthcare SaaS security standards:
    - Minimum 8 characters
    - At least 1 uppercase letter
    - At least 1 lowercase letter
    - At least 1 digit
    - At least 1 special character
    """
    if not password or len(password) < 8:
        return False, "Password must be at least 8 characters in length."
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
    Tracks both username and client IP for persistent brute-force mitigation.
    """
    if not identifier:
        return
    clean_id = identifier.strip().lower()
    now_ts = time.time()
    suc_int = 1 if success else 0

    # Write to SQLite
    try:
        conn = get_sqlite_conn()
        cursor = conn.cursor()
        cursor.execute("""
            INSERT INTO login_attempts (identifier, attempt_type, attempt_time, success, ip_address)
            VALUES (?, ?, ?, ?, ?)
        """, (clean_id, attempt_type, now_ts, suc_int, ip_address))
        conn.commit()
        conn.close()
    except Exception as e:
        logger.warning("Warning recording login attempt to SQLite: %s", e)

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
    try:
        conn = get_sqlite_conn()
        cursor = conn.cursor()
        cursor.execute("""
            SELECT attempt_time FROM login_attempts
            WHERE LOWER(identifier) = ? AND attempt_type = 'username' AND success = 0 AND attempt_time >= ?
            ORDER BY attempt_time ASC
        """, (clean_user, cutoff_ts))
        recent_failures = [float(r["attempt_time"]) for r in cursor.fetchall()]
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
    if not ip_address:
        return False, 0
    clean_ip = ip_address.strip()
    now_ts = time.time()
    cutoff_ts = now_ts - LOCKOUT_WINDOW_SECONDS

    try:
        conn = get_sqlite_conn()
        cursor = conn.cursor()
        cursor.execute("""
            SELECT attempt_time FROM login_attempts
            WHERE identifier = ? AND attempt_type = 'ip' AND success = 0 AND attempt_time >= ?
            ORDER BY attempt_time ASC
        """, (clean_ip, cutoff_ts))
        failures = [float(r["attempt_time"]) for r in cursor.fetchall()]
        conn.close()
        if len(failures) >= MAX_FAILED_IP_ATTEMPTS:
            remaining = int(LOCKOUT_WINDOW_SECONDS - (now_ts - failures[0]))
            return True, max(1, remaining)
    except Exception:
        pass
    return False, 0


def clear_failed_login_attempts(username: str, ip_address: Optional[str] = None):
    """Resets failed attempt counters upon successful authentication."""
    clean_user = username.strip().lower()
    with _FAILED_LOGIN_LOCK:
        _FAILED_LOGINS.pop(clean_user, None)

    try:
        conn = get_sqlite_conn()
        cursor = conn.cursor()
        cursor.execute("DELETE FROM login_attempts WHERE LOWER(identifier) = ? AND attempt_type = 'username'", (clean_user,))
        if ip_address:
            cursor.execute("DELETE FROM login_attempts WHERE identifier = ? AND attempt_type = 'ip'", (ip_address.strip(),))
        conn.commit()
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
        logger.warning("Notice creating server session in SQLite: %s", e)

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
    max_idle_seconds: int = SESSION_IDLE_TIMEOUT_SECONDS,
    client_ip: Optional[str] = None,
    user_agent: Optional[str] = None,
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

    # Enforce bound IP / User-Agent context when supplied by caller
    bound_ip = (session_row["ip_address"] or "").strip() if "ip_address" in session_row.keys() else ""
    bound_ua = (session_row["user_agent"] or "").strip() if "user_agent" in session_row.keys() else ""
    if client_ip and bound_ip and client_ip.strip() != bound_ip:
        revoke_server_session(session_token)
        log_audit_event(
            actor_username=session_row["username"],
            actor_role="SESSION",
            action="auth.session_context_mismatch",
            status="DENIED",
            details="Session revoked due to client IP drift.",
        )
        return None
    if user_agent and bound_ua and user_agent.strip() != bound_ua:
        revoke_server_session(session_token)
        log_audit_event(
            actor_username=session_row["username"],
            actor_role="SESSION",
            action="auth.session_context_mismatch",
            status="DENIED",
            details="Session revoked due to user-agent mismatch.",
        )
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
        "session_token": session_token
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
        logger.debug("Notice reading user from SQLite: %s", e)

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
    if not username or not password:
        log_audit_event(
            actor_username=username or "anonymous",
            actor_role="UNKNOWN",
            action="auth.login",
            status="FAILED",
            details="Empty username or password provided"
        )
        return None

    clean_user = username.strip().lower()
    now_epoch = time.time()

    # 1. IP-based rate limiting check
    if ip_address:
        ip_locked, ip_rem = is_ip_locked(ip_address)
        if ip_locked:
            log_audit_event(
                actor_username=clean_user,
                actor_role="UNKNOWN",
                action="auth.login",
                status="DENIED",
                details=f"IP address '{ip_address}' temporarily blocked due to excessive failed attempts ({ip_rem}s remaining)."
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
        record_login_attempt(clean_user, 'username', success=False, ip_address=ip_address)
        if ip_address:
            record_login_attempt(ip_address, 'ip', success=False, ip_address=ip_address)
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
        record_login_attempt(clean_user, 'username', success=False, ip_address=ip_address)
        if ip_address:
            record_login_attempt(ip_address, 'ip', success=False, ip_address=ip_address)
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

    # 5. Successful authentication: clear failed attempt history
    clear_failed_login_attempts(clean_user, ip_address=ip_address)
    record_login_attempt(clean_user, 'username', success=True, ip_address=ip_address)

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
        logger.debug("Notice during rehash-on-login upgrade: %s", e)

    # Update last login timestamp
    now_str = utc_now_str()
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
        "session_token": session_token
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


def require_permission(permission: str, user: Optional[Dict[str, Any]] = None):
    """
    Defense-in-depth authorization check for service layer and backend handlers.
    Raises PermissionError if unauthorized.
    """
    if user is None:
        user = get_current_user()
    
    if not user or not user.get("role"):
        log_audit_event(
            actor_username="anonymous",
            actor_role="NONE",
            action=permission,
            status="DENIED",
            details="Unauthenticated caller attempted protected action"
        )
        raise PermissionError(f"Authentication required to perform '{permission}'")

    if not has_permission(user, permission):
        log_audit_event(
            actor_username=user.get("username", "unknown"),
            actor_role=user.get("role", "unknown"),
            action=permission,
            status="DENIED",
            details=f"Role '{user.get('role')}' does not hold required permission '{permission}'"
        )
        raise PermissionError(
            f"Access Denied: Role '{user.get('role')}' is not authorized to perform '{permission}'"
        )

    if bool(user.get("must_change_password", False)) and permission in {
        "users.manage",
        "resources.manage",
        "decisions.manage",
        "settings.view",
        "optimization.manage",
    }:
        log_audit_event(
            actor_username=user.get("username", "unknown"),
            actor_role=user.get("role", "unknown"),
            action=permission,
            status="DENIED",
            details="Blocked privileged action until forced password change completes",
        )
        raise PermissionError(
            "Password rotation required before performing privileged administrative actions."
        )


def require_role(allowed_roles: List[str], user: Optional[Dict[str, Any]] = None):
    """Verifies that the caller possesses one of the allowed roles."""
    if user is None:
        user = get_current_user()
    
    if not user or user.get("role") not in allowed_roles:
        actor_role = user.get("role") if user else "NONE"
        actor_name = user.get("username") if user else "anonymous"
        log_audit_event(
            actor_username=actor_name,
            actor_role=actor_role,
            action="role.check",
            status="DENIED",
            details=f"Required role in {allowed_roles}, got '{actor_role}'"
        )
        raise PermissionError(f"Access Denied: Requires one of roles {allowed_roles}")


def get_current_user() -> Optional[Dict[str, Any]]:
    """
    Retrieves the currently authenticated user from Streamlit session state.
    Defense-in-depth: If a session token exists, authoritatively validates it against
    the database to enforce idle timeout, absolute lifetime, and active status,
    and resets any client-side role tampering.
    Uses a 5-second throttle to prevent database thrashing across fast UI interactions.
    """
    try:
        import streamlit as st
        if hasattr(st, "session_state") and "authenticated_user" in st.session_state:
            cached_user = st.session_state["authenticated_user"]
            if cached_user and isinstance(cached_user, dict):
                token = cached_user.get("session_token")
                if token:
                    now = time.time()
                    last_check = st.session_state.get("_last_token_validation_ts", 0)
                    if now - last_check > 5.0:
                        try:
                            valid_user = validate_server_session(token)
                            if valid_user is None:
                                # Session has explicitly expired, timed out, or been revoked
                                st.session_state.pop("authenticated_user", None)
                                st.session_state.pop("_last_token_validation_ts", None)
                                return None
                            elif valid_user and not valid_user.get("_transient"):
                                st.session_state["_last_token_validation_ts"] = now
                                for field in ("role", "full_name", "department", "must_change_password"):
                                    if field in valid_user:
                                        cached_user[field] = valid_user[field]
                        except Exception as e_check:
                            logger.debug("Transient error during background session validation: %s", e_check)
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
        if "authenticated_user" in st.session_state:
            del st.session_state["authenticated_user"]
        st.session_state["current_page"] = "Dashboard"
    except Exception:
        pass


def get_all_users() -> List[Dict[str, Any]]:
    """Retrieves all registered hospital accessors and user accounts for administrative inspection."""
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
        logger.warning("Error fetching all users: %s", e)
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
    actor_username = actor_user.get("username", "admin") if actor_user else "admin"
    actor_role = actor_user.get("role", ROLE_ADMIN) if actor_user else ROLE_ADMIN

    # Validation
    if not username or not username.strip():
        raise ValueError("Username is required.")
    valid_pw, pw_msg = validate_password_complexity((password or "").strip())
    if not valid_pw:
        raise ValueError(pw_msg)
    if not full_name or not full_name.strip():
        raise ValueError("Full Name is required.")
    
    clean_role = role.strip().upper()
    if clean_role not in VALID_ROLES:
        raise ValueError(f"Invalid role '{role}'. Permitted roles are: {VALID_ROLES}")

    clean_user = username.strip().lower()
    clean_name = full_name.strip()
    clean_dept = (department or "Hospital").strip()

    # Check for existing user
    existing = get_user_by_username(clean_user)
    if existing:
        raise ValueError(f"User account '{clean_user}' already exists.")

    pw_hash, salt = hash_password(password.strip())
    now_ts = utc_now_str()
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
                    "fn": clean_name, "d": clean_dept, "ts": utc_now_naive(), "mcp": bool(must_change_password)
                })
    except Exception as e:
        logger.warning("Warning writing new user to Postgres: %s", e)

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
    if identifier is None:
        return None
    s = str(identifier).strip()
    if not s:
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
    Enforces 'users.manage' permission, validates password complexity (>=6 chars),
    hashes with PBKDF2-HMAC-SHA256, and synchronizes across SQLite and PostgreSQL.
    """
    require_permission("users.manage", actor_user)
    actor_username = (actor_user.get("username", "admin") if actor_user else "admin").strip().lower()
    actor_role = actor_user.get("role", ROLE_ADMIN) if actor_user else ROLE_ADMIN

    valid_pw, pw_msg = validate_password_complexity((new_password or "").strip())
    if not valid_pw:
        raise ValueError(pw_msg)

    target_name = _resolve_username(user_identifier)
    if not target_name:
        raise ValueError(f"Accessor account '{user_identifier}' not found.")

    clean_target = target_name.strip().lower()
    pw_hash, salt = hash_password(new_password.strip())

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
        logger.warning("Warning updating password in Postgres: %s", e)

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

    target_name = _resolve_username(user_identifier)
    if not target_name:
        raise ValueError(f"Accessor account '{user_identifier}' not found.")

    clean_target = target_name.strip().lower()

    # Validate role if provided
    clean_role = None
    if role is not None:
        clean_role = role.strip().upper()
        if clean_role not in VALID_ROLES:
            raise ValueError(f"Invalid role '{role}'. Permitted roles are: {VALID_ROLES}")
        # Safeguard: Prevent admin from demoting their own active session if they are currently an admin
        if clean_target == actor_username and clean_role != ROLE_ADMIN:
            raise ValueError("You cannot demote your own active administrator account.")

    clean_name = full_name.strip() if full_name is not None and full_name.strip() else None
    clean_dept = department.strip() if department is not None and department.strip() else None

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
        logger.warning("Warning updating user profile in Postgres: %s", e)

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

    # Check if ANY active administrator already exists in database
    conn = get_sqlite_conn()
    cur = conn.cursor()
    cur.execute("SELECT id, username, full_name, role FROM users WHERE role = 'ADMIN' AND is_active = 1 LIMIT 1")
    existing_admin = cur.fetchone()
    conn.close()

    if existing_admin:
        return {
            "created": False,
            "username": existing_admin["username"],
            "message": f"Administrator account '{existing_admin['username']}' already exists. Existing credentials preserved."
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
    now_ts = utc_now_str()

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
    if not username or not password:
        return False
    user = get_user_by_username(username.strip().lower())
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
    - Verifies current password.
    - Validates new password complexity.
    - Ensures new password differs from current.
    - Resets must_change_password = 0.
    - Invalidates all existing sessions for the user.
    """
    clean_user = username.strip().lower()
    user = get_user_by_username(clean_user)
    if not user or not user.get("is_active"):
        return False, "User account not found or inactive."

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
