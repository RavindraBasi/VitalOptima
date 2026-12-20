"""
VitalOptima Cryptographic Audit Trail & Checkpoint Verification Module
Provides append-only, thread-safe SHA-256 hash-chained audit logging and
checkpoint export/verification for tamper detection.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

from config import DB_DIR, get_logger, is_postgres_primary, utc_now_naive, utc_now_str

logger = get_logger(__name__)
_AUDIT_LOG_LOCK = threading.RLock()
_DEFAULT_DEV_HMAC = "vitaloptima-local-audit-hmac-key"


def _get_conn():
    from services.auth_service import get_sqlite_conn
    return get_sqlite_conn()


def _get_audit_hmac_secret() -> bytes:
    """Resolve server HMAC secret for signing audit chain checkpoints."""
    secret = (os.getenv("AUDIT_HMAC_SECRET") or os.getenv("APP_SECRET_KEY") or "").strip()
    if not secret:
        return _DEFAULT_DEV_HMAC.encode("utf-8")
    return secret.encode("utf-8")


def _compute_checkpoint_hmac(total_records: int, latest_id: int, curr_hash: str) -> str:
    msg = f"{total_records}|{latest_id}|{curr_hash}".encode("utf-8")
    return hmac.new(_get_audit_hmac_secret(), msg, hashlib.sha256).hexdigest()


def _dispatch_pg_audit(fn) -> None:
    try:
        from db.postgres import get_engine
        if get_engine() is None:
            return
    except Exception:
        return
    threading.Thread(target=fn, daemon=True).start()


def compute_audit_record_hash(
    prev_hash: str,
    timestamp: str,
    actor_username: str,
    actor_role: str,
    action: str,
    target_id: Optional[str],
    target_type: Optional[str],
    status: str,
    details: Optional[str],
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
        "timestamp": str(timestamp),
    }
    canonical_str = json.dumps(canonical_payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical_str.encode("utf-8")).hexdigest()


def compute_legacy_audit_record_hash(
    prev_hash: str,
    timestamp: str,
    actor_username: str,
    actor_role: str,
    action: str,
    target_id: Optional[str],
    target_type: Optional[str],
    status: str,
    details: Optional[str],
) -> str:
    """Legacy pipe-delimited digest for backward-compatibility with historical pre-audit records."""
    canonical_payload = (
        f"{prev_hash}|{timestamp}|{actor_username}|{actor_role}|{action}|"
        f"{target_id or ''}|{target_type or ''}|{status}|{details or ''}"
    )
    return hashlib.sha256(canonical_payload.encode("utf-8")).hexdigest()


def log_audit_event(
    actor_username: str,
    actor_role: str,
    action: str,
    target_id: Optional[str] = None,
    target_type: Optional[str] = None,
    status: str = "SUCCESS",
    details: Optional[str] = None,
) -> None:
    """
    Records an append-only, cryptographic hash-chained audit event in PostgreSQL and SQLite.
    Thread-safe and serialized to prevent competing chain entries from referencing stale prev_hash.
    """
    with _AUDIT_LOG_LOCK:
        now_str = utc_now_str()
        prev_hash = "GENESIS"
        conn = None
        try:
            conn = _get_conn()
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
                details=details,
            )

            cur.execute(
                """
                INSERT INTO audit_logs (timestamp, actor_username, actor_role, action, target_id, target_type, status, details, prev_hash, record_hash)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (now_str, actor_username, actor_role, action, target_id, target_type, status, details or "", prev_hash, record_hash),
            )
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
            logger.warning("AuditLog fallback write error: %s", e)
            record_hash = "ERROR_HASH"

        def _pg_audit():
            try:
                from db.postgres import get_engine
                from sqlalchemy import text
                engine = get_engine()
                if engine is not None:
                    with engine.begin() as pg_conn:
                        pg_conn.execute(
                            text("""
                                INSERT INTO audit_logs (timestamp, actor_username, actor_role, action, target_id, target_type, status, details, prev_hash, record_hash)
                                VALUES (:ts, :act_user, :act_role, :action, :tgt_id, :tgt_type, :status, :details, :phash, :rhash);
                            """),
                            {
                                "ts": utc_now_naive(),
                                "act_user": actor_username,
                                "act_role": actor_role,
                                "action": action,
                                "tgt_id": target_id,
                                "tgt_type": target_type,
                                "status": status,
                                "details": details or "",
                                "phash": prev_hash,
                                "rhash": record_hash,
                            },
                        )
            except Exception as exc:
                logger.debug("PostgreSQL audit sync skipped: %s", exc)

        _dispatch_pg_audit(_pg_audit)


def verify_audit_log_chain() -> Dict[str, Any]:
    """Cryptographically verifies the append-only SHA-256 hash chain of audit_logs."""
    try:
        conn = _get_conn()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT id, timestamp, actor_username, actor_role, action, target_id, target_type, status, details, prev_hash, record_hash FROM audit_logs ORDER BY id ASC"
        )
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

            if actual_hash is None:
                continue

            chained_count += 1
            if actual_prev != expected_prev_hash:
                return {
                    "valid": False,
                    "total_records": len(rows),
                    "chained_records": chained_count,
                    "tampered_at_id": rec_id,
                    "details": f"Broken chain link at log ID {rec_id}: expected prev_hash '{expected_prev_hash}', got '{actual_prev}'.",
                }

            canonical_hash = compute_audit_record_hash(
                prev_hash=actual_prev or "GENESIS",
                timestamp=row["timestamp"],
                actor_username=row["actor_username"],
                actor_role=row["actor_role"],
                action=row["action"],
                target_id=row["target_id"],
                target_type=row["target_type"],
                status=row["status"],
                details=row["details"],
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
                details=row["details"],
            )

            if actual_hash not in (canonical_hash, legacy_hash):
                return {
                    "valid": False,
                    "total_records": len(rows),
                    "chained_records": chained_count,
                    "tampered_at_id": rec_id,
                    "details": f"Digest mismatch at log ID {rec_id}: record payload has been altered.",
                }

            expected_prev_hash = actual_hash

        if is_postgres_primary():
            try:
                from db.postgres import get_engine
                from sqlalchemy import text
                engine = get_engine()
                if engine is not None:
                    with engine.connect() as pg_conn:
                        pg_head = pg_conn.execute(
                            text("SELECT record_hash FROM audit_logs WHERE record_hash IS NOT NULL ORDER BY id DESC LIMIT 1")
                        ).fetchone()
                        if pg_head and rows and pg_head[0] != expected_prev_hash:
                            return {
                                "valid": False,
                                "total_records": len(rows),
                                "chained_records": chained_count,
                                "tampered_at_id": None,
                                "details": "PostgreSQL audit tail differs from verified SQLite hash chain.",
                            }
            except Exception as pg_exc:
                logger.warning("PostgreSQL audit cross-verification skipped: %s", pg_exc)

        return {
            "valid": True,
            "total_records": len(rows),
            "chained_records": chained_count,
            "tampered_at_id": None,
            "details": f"Cryptographic integrity verified across {chained_count} chained audit records.",
        }
    except Exception as e:
        return {"valid": False, "total_records": 0, "chained_records": 0, "tampered_at_id": None, "details": f"Verification error: {str(e)}"}


def get_recent_audit_logs(
    limit: int = 50,
    actor_user: Optional[Dict[str, Any]] = None,
    *,
    actor_filter: Optional[str] = None,
    action_filter: Optional[str] = None,
    status_filter: Optional[str] = None,
    date_from: Optional[str] = None,
    date_to: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Retrieves recent audit logs for authorized administrative inspection ('audit.view')."""
    from services.auth_service import require_permission

    require_permission("audit.view", actor_user)
    safe_limit = max(1, min(int(limit), 1000))

    where_clauses: List[str] = []
    params_pg: Dict[str, Any] = {"limit": safe_limit}
    params_sql: List[Any] = []

    if actor_filter and str(actor_filter).strip() and str(actor_filter).strip() != "All Users":
        clean_actor = str(actor_filter).strip().lower()
        where_clauses.append("LOWER(actor_username) = {actor}")
        params_pg["actor"] = clean_actor
        params_sql.append(clean_actor)

    if action_filter and str(action_filter).strip() and str(action_filter).strip() != "All Actions":
        clean_act = str(action_filter).strip().lower()
        where_clauses.append("LOWER(action) LIKE {action}")
        params_pg["action"] = f"%{clean_act}%"
        params_sql.append(f"%{clean_act}%")

    if status_filter and str(status_filter).strip() and str(status_filter).strip() != "All Outcomes":
        clean_st = str(status_filter).strip().upper()
        where_clauses.append("UPPER(status) = {status}")
        params_pg["status"] = clean_st
        params_sql.append(clean_st)

    if date_from and str(date_from).strip():
        d_from = f"{str(date_from).strip()} 00:00:00"
        where_clauses.append("timestamp >= {d_from}")
        params_pg["d_from"] = d_from
        params_sql.append(d_from)

    if date_to and str(date_to).strip():
        d_to = f"{str(date_to).strip()} 23:59:59"
        where_clauses.append("timestamp <= {d_to}")
        params_pg["d_to"] = d_to
        params_sql.append(d_to)

    pg_where = ""
    sql_where = ""
    if where_clauses:
        pg_conds = [
            c.replace("{actor}", ":actor")
            .replace("{action}", ":action")
            .replace("{status}", ":status")
            .replace("{d_from}", ":d_from")
            .replace("{d_to}", ":d_to")
            for c in where_clauses
        ]
        sql_conds = [
            c.replace("{actor}", "?")
            .replace("{action}", "?")
            .replace("{status}", "?")
            .replace("{d_from}", "?")
            .replace("{d_to}", "?")
            for c in where_clauses
        ]
        pg_where = " WHERE " + " AND ".join(pg_conds)
        sql_where = " WHERE " + " AND ".join(sql_conds)

    try:
        from db.postgres import get_engine
        from sqlalchemy import text
        engine = get_engine()
        if engine is not None:
            with engine.connect() as conn:
                res = conn.execute(
                    text(f"SELECT * FROM audit_logs{pg_where} ORDER BY id DESC LIMIT :limit;"),
                    params_pg,
                ).mappings().all()
                if res:
                    return [dict(r) for r in res]
    except Exception:
        pass

    try:
        conn = _get_conn()
        cursor = conn.cursor()
        params_sql.append(safe_limit)
        cursor.execute(
            f"SELECT * FROM audit_logs{sql_where} ORDER BY id DESC LIMIT ?",
            tuple(params_sql),
        )
        rows = [dict(r) for r in cursor.fetchall()]
        conn.close()
        return rows
    except Exception:
        return []


def export_audit_chain_checkpoint(target_file: Optional[Path] = None) -> Path:
    """Exports a signed cryptographic checkpoint of the current audit chain head."""
    checkpoint_path = target_file or (DB_DIR / "audit_checkpoint_latest.json")
    checkpoint_path.parent.mkdir(parents=True, exist_ok=True)

    conn = _get_conn()
    cursor = conn.cursor()
    cursor.execute("SELECT id, timestamp, action, prev_hash, record_hash FROM audit_logs ORDER BY id DESC LIMIT 1")
    latest = cursor.fetchone()
    cursor.execute("SELECT COUNT(*) FROM audit_logs")
    total_count = cursor.fetchone()[0]
    conn.close()

    curr_hash = latest["record_hash"] if latest else "GENESIS"
    latest_id = int(latest["id"]) if latest else 0
    checkpoint_data = {
        "checkpoint_timestamp": f"{utc_now_str()} UTC",
        "total_records": total_count,
        "latest_record_id": latest_id,
        "latest_record_hash": curr_hash,
        "latest_action": latest["action"] if latest else "NONE",
        "signature_alg": "HMAC-SHA256",
        "signature_digest": _compute_checkpoint_hmac(total_count, latest_id, curr_hash),
    }

    with open(checkpoint_path, "w", encoding="utf-8") as f:
        json.dump(checkpoint_data, f, indent=2)

    return checkpoint_path


def verify_audit_checkpoint(checkpoint_file: Path) -> Dict[str, Any]:
    """Verifies the current audit log table against an exported HMAC-signed chain checkpoint."""
    p = Path(checkpoint_file)
    if not p.exists():
        return {"valid": False, "error": f"Checkpoint file not found: {checkpoint_file}"}

    with open(p, "r", encoding="utf-8") as f:
        cp = json.load(f)

    if cp.get("signature_alg") == "HMAC-SHA256":
        expected_sig = _compute_checkpoint_hmac(
            int(cp.get("total_records", 0)),
            int(cp.get("latest_record_id", 0)),
            str(cp.get("latest_record_hash", "")),
        )
        if not hmac.compare_digest(expected_sig, str(cp.get("signature_digest", ""))):
            return {
                "valid": False,
                "error": "Checkpoint HMAC signature invalid — checkpoint metadata may have been forged.",
            }

    conn = _get_conn()
    cursor = conn.cursor()
    cursor.execute("SELECT COUNT(*) FROM audit_logs")
    curr_count = cursor.fetchone()[0]
    cursor.execute("SELECT id, record_hash FROM audit_logs ORDER BY id DESC LIMIT 1")
    latest = cursor.fetchone()
    conn.close()

    if curr_count < cp["total_records"]:
        return {
            "valid": False,
            "error": f"Trailing truncation detected! Checkpoint expected {cp['total_records']} records, but table only contains {curr_count}.",
        }

    curr_hash = latest["record_hash"] if latest else "GENESIS"
    if cp["latest_record_id"] == (latest["id"] if latest else 0) and curr_hash != cp["latest_record_hash"]:
        return {
            "valid": False,
            "error": f"Chain head mismatch! Expected hash {cp['latest_record_hash']}, found {curr_hash}.",
        }

    return {
        "valid": True,
        "checkpoint_records": cp["total_records"],
        "current_records": curr_count,
        "details": "Audit chain matches or extends exported cryptographic checkpoint.",
    }
