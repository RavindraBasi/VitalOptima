"""
VitalOptima Authentication Session & Brute-Force Throttling Module.
Handles persistent login attempt recording, account/IP/global-fallback lockout evaluation,
and HMAC-bound server-side session lifecycle management.
"""
import os
import secrets
import threading
import time
from typing import Any, Dict, List, Optional

from config import (
    RATE_LIMIT_LOGIN_ATTEMPTS,
    RATE_LIMIT_LOGIN_GLOBAL_FALLBACK_ATTEMPTS,
    RATE_LIMIT_LOGIN_IP_ATTEMPTS,
    RATE_LIMIT_LOGIN_WINDOW_SECONDS,
    get_logger,
)
from services.auth_audit import log_audit_event

logger = get_logger(__name__)

_LOGIN_THROTTLE_LOCK = threading.RLock()

# Login attempt throttling tracker: {username: [timestamp1, timestamp2, ...]}
_FAILED_LOGINS: Dict[str, List[float]] = {}
_FAILED_LOGIN_LOCK = threading.Lock()
MAX_FAILED_ATTEMPTS = RATE_LIMIT_LOGIN_ATTEMPTS
LOCKOUT_WINDOW_SECONDS = RATE_LIMIT_LOGIN_WINDOW_SECONDS
MAX_FAILED_IP_ATTEMPTS = RATE_LIMIT_LOGIN_IP_ATTEMPTS
MAX_FAILED_GLOBAL_FALLBACK_ATTEMPTS = RATE_LIMIT_LOGIN_GLOBAL_FALLBACK_ATTEMPTS
GLOBAL_FALLBACK_BUCKET_ID = "__global_no_ip__"
GLOBAL_FALLBACK_ATTEMPT_TYPE = "global_fallback"
SESSION_IDLE_TIMEOUT_SECONDS = 1800       # 30 minutes
SESSION_ABSOLUTE_LIFETIME_SECONDS = 28800  # 8 hours


def _read_positive_int_override(env_name: str, fallback: int) -> int:
    raw = os.getenv(env_name)
    if raw is None or not str(raw).strip():
        return int(fallback)
    try:
        parsed = int(str(raw).strip())
        return parsed if parsed > 0 else int(fallback)
    except (TypeError, ValueError):
        return int(fallback)


def _get_conn():
    from services import auth_service
    return auth_service.get_sqlite_conn()


def _dispatch_pg_sync(fn) -> None:
    from services import auth_service
    auth_service._dispatch_pg_sync(fn)


def record_login_attempt(
    identifier: str,
    attempt_type: str,
    success: bool,
    ip_address: Optional[str] = None,
) -> None:
    """
    Records a login attempt persistently in SQLite and PostgreSQL.
    Tracks username, client IP, or unattributed global fallback buckets without storing secrets.
    """
    if not identifier:
        return
    clean_id = identifier.strip().lower()
    now_ts = time.time()
    suc_int = 1 if success else 0

    with _LOGIN_THROTTLE_LOCK:
        conn = None
        try:
            conn = _get_conn()
            cursor = conn.cursor()
            cursor.execute(
                """
                INSERT INTO login_attempts (identifier, attempt_type, attempt_time, success, ip_address)
                VALUES (?, ?, ?, ?, ?)
                """,
                (clean_id, attempt_type, now_ts, suc_int, ip_address),
            )
            conn.commit()
        except Exception as e:
            logger.warning("Warning recording login attempt to SQLite: %s", e)
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    def _pg_attempt() -> None:
        try:
            from db.postgres import get_engine
            from sqlalchemy import text

            engine = get_engine()
            if engine is not None:
                with engine.begin() as pg_conn:
                    pg_conn.execute(
                        text(
                            """
                            INSERT INTO login_attempts (identifier, attempt_type, attempt_time, success, ip_address)
                            VALUES (:ident, :atype, :atime, :suc, :ip);
                            """
                        ),
                        {
                            "ident": clean_id,
                            "atype": attempt_type,
                            "atime": now_ts,
                            "suc": suc_int,
                            "ip": ip_address,
                        },
                    )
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

    recent_failures: List[float] = []
    with _LOGIN_THROTTLE_LOCK:
        conn = None
        try:
            conn = _get_conn()
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT attempt_time FROM login_attempts
                WHERE LOWER(identifier) = ? AND attempt_type = 'username' AND success = 0 AND attempt_time >= ?
                ORDER BY attempt_time ASC
                """,
                (clean_user, cutoff_ts),
            )
            recent_failures = [float(r["attempt_time"]) for r in cursor.fetchall()]
        except Exception:
            pass
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    with _FAILED_LOGIN_LOCK:
        in_mem = [ts for ts in _FAILED_LOGINS.get(clean_user, []) if ts >= cutoff_ts]
        _FAILED_LOGINS[clean_user] = in_mem

    total_count = max(len(recent_failures), len(_FAILED_LOGINS.get(clean_user, [])))
    if total_count >= MAX_FAILED_ATTEMPTS:
        oldest_ts = (
            recent_failures[0]
            if recent_failures
            else (_FAILED_LOGINS[clean_user][0] if _FAILED_LOGINS.get(clean_user) else cutoff_ts)
        )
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
            conn = _get_conn()
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT attempt_time FROM login_attempts
                WHERE identifier = ? AND attempt_type = 'ip' AND success = 0 AND attempt_time >= ?
                ORDER BY attempt_time ASC
                """,
                (clean_ip, cutoff_ts),
            )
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
            conn = _get_conn()
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT attempt_time FROM login_attempts
                WHERE identifier = ? AND attempt_type = ? AND success = 0 AND attempt_time >= ?
                ORDER BY attempt_time ASC
                """,
                (GLOBAL_FALLBACK_BUCKET_ID, GLOBAL_FALLBACK_ATTEMPT_TYPE, cutoff_ts),
            )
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


def clear_global_fallback_lockout() -> None:
    """Explicitly clears the unattributed global fallback login throttle bucket (admin/test reset)."""
    with _LOGIN_THROTTLE_LOCK:
        conn = None
        try:
            conn = _get_conn()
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
) -> None:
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
            conn = _get_conn()
            cursor = conn.cursor()
            cursor.execute(
                "DELETE FROM login_attempts WHERE LOWER(identifier) = ? AND attempt_type = 'username'",
                (clean_user,),
            )
            if ip_address and str(ip_address).strip():
                cursor.execute(
                    "DELETE FROM login_attempts WHERE identifier = ? AND attempt_type = 'ip'",
                    (str(ip_address).strip(),),
                )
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


def create_server_session(
    username: str,
    ip_address: Optional[str] = None,
    user_agent: Optional[str] = None,
) -> str:
    """
    Creates a server-side tracked session token with idle and absolute lifetime limits.
    """
    session_token = secrets.token_urlsafe(32)
    now_epoch = time.time()
    clean_user = username.strip().lower()

    try:
        conn = _get_conn()
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO active_sessions (session_id, username, created_at, last_activity_at, ip_address, user_agent, is_revoked)
            VALUES (?, ?, ?, ?, ?, ?, 0)
            """,
            (session_token, clean_user, now_epoch, now_epoch, ip_address, user_agent),
        )
        conn.commit()
        conn.close()
    except Exception as e:
        logger.warning("Notice creating server session in SQLite: %s", e)

    def _pg_session() -> None:
        try:
            from db.postgres import get_engine
            from sqlalchemy import text

            engine = get_engine()
            if engine is not None:
                with engine.begin() as pg_conn:
                    pg_conn.execute(
                        text(
                            """
                            INSERT INTO active_sessions (session_id, username, created_at, last_activity_at, ip_address, user_agent, is_revoked)
                            VALUES (:sid, :u, :cat, :lat, :ip, :ua, false)
                            ON CONFLICT (session_id) DO NOTHING;
                            """
                        ),
                        {
                            "sid": session_token,
                            "u": clean_user,
                            "cat": now_epoch,
                            "lat": now_epoch,
                            "ip": ip_address,
                            "ua": user_agent,
                        },
                    )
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

    session_row = None
    db_error = False
    for _ in range(3):
        try:
            conn = _get_conn()
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM active_sessions WHERE session_id = ? LIMIT 1", (session_token,))
            session_row = cursor.fetchone()
            conn.close()
            db_error = False
            break
        except Exception:
            db_error = True
            time.sleep(0.04)

    if db_error and session_row is None:
        return {"_transient": True}

    if not session_row:
        return None

    if bool(session_row["is_revoked"]):
        return None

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

    session_created = float(session_row["created_at"])
    if now_epoch - session_created > max_age_seconds:
        revoke_server_session(session_token)
        log_audit_event(
            actor_username=session_row["username"],
            actor_role="SESSION",
            action="auth.session_expired_absolute",
            status="DENIED",
            details="Session exceeded maximum permitted absolute lifetime.",
        )
        return None

    last_act = float(session_row["last_activity_at"])
    if now_epoch - last_act > max_idle_seconds:
        revoke_server_session(session_token)
        log_audit_event(
            actor_username=session_row["username"],
            actor_role="SESSION",
            action="auth.session_idle_timeout",
            status="DENIED",
            details="Session terminated due to inactivity.",
        )
        return None

    from services.auth_service import _compute_session_binding, get_user_by_username

    user = get_user_by_username(session_row["username"], raise_on_error=True)
    if not user or not user.get("is_active"):
        revoke_server_session(session_token)
        return None

    try:
        conn = _get_conn()
        cursor = conn.cursor()
        cursor.execute(
            "UPDATE active_sessions SET last_activity_at = ? WHERE session_id = ?",
            (now_epoch, session_token),
        )
        conn.commit()
        conn.close()
    except Exception:
        pass

    return {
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


def revoke_server_session(session_token: str) -> None:
    """Explicitly revokes a session token (e.g. on logout or timeout)."""
    if not session_token:
        return
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        cursor.execute("UPDATE active_sessions SET is_revoked = 1 WHERE session_id = ?", (session_token,))
        conn.commit()
        conn.close()
    except Exception:
        pass

    def _pg_revoke() -> None:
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


def revoke_all_user_sessions(username: str) -> None:
    """Revokes all active sessions for a user (e.g. upon password change or account deactivation)."""
    if not username:
        return
    clean_user = username.strip().lower()
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        cursor.execute("UPDATE active_sessions SET is_revoked = 1 WHERE LOWER(username) = ?", (clean_user,))
        conn.commit()
        conn.close()
    except Exception:
        pass
