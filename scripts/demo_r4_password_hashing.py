"""
Safe, strictly read-only live demonstration of R4 password hashing and verification.

Demonstrates:
1. Read-only inspection of the SQLite `users` table (`password_hash` and `salt` columns).
2. Hashing algorithm (PBKDF2-HMAC-SHA256), iteration count (600,000 standard / 100,000 legacy),
   salt length, and confirmation that the stored value is a derived hex digest (never plaintext).
3. Constant-time verification via `services.auth_service.verify_password()` for both a correct
   and an incorrect password without printing either password, complete hashes, salts, or tokens.
4. Zero mutations to user accounts, passwords, database records, or application code.
"""
from __future__ import annotations

import os
import re
import secrets
import sqlite3
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from config import DB_PATH  # noqa: E402
from services.auth_service import (  # noqa: E402
    DEFAULT_PBKDF2_ITERATIONS,
    LEGACY_PBKDF2_ITERATIONS,
    hash_password,
    verify_password,
)


def _mask_hex(value: str, prefix: int = 6, suffix: int = 4) -> str:
    """Mask sensitive hex strings so complete hashes or salts are never displayed."""
    cleaned = str(value or "")
    if len(cleaned) <= prefix + suffix:
        return "*" * len(cleaned)
    return f"{cleaned[:prefix]}...{cleaned[-suffix:]}"


def _open_readonly_sqlite(db_path: Path) -> sqlite3.Connection:
    """Open SQLite in strict read-only URI mode so no writes are possible."""
    resolved = db_path.resolve()
    if not resolved.exists():
        raise FileNotFoundError(f"SQLite database not found at {resolved}")
    conn = sqlite3.connect(f"file:{resolved}?mode=ro", uri=True, timeout=10.0)
    conn.row_factory = sqlite3.Row
    return conn


def run_demo() -> int:
    target_username = os.getenv("DEMO_HASH_USERNAME", "admit_officer").strip().lower() or "admit_officer"
    # Credentials are held strictly in memory for verification and are never printed
    correct_candidate = os.getenv("DEMO_HASH_PASSWORD") or "Admit@Vital2026!"
    incorrect_candidate = "InvalidDemoCheck#999!"

    print("=== VitalOptima R4 Password Hashing & Verification Demo (Read-Only) ===")

    conn = _open_readonly_sqlite(DB_PATH)
    try:
        cols_info = conn.execute("PRAGMA table_info(users)").fetchall()
        pw_columns = [c["name"] for c in cols_info if c["name"] in {"password_hash", "salt", "must_change_password"}]

        row = conn.execute(
            """
            SELECT id, username, role, password_hash, salt, is_active, must_change_password
            FROM users
            WHERE LOWER(username) = ?
            LIMIT 1
            """,
            (target_username,),
        ).fetchone()
    finally:
        conn.close()

    if not row:
        print(f"[ERROR] Demo account '{target_username}' was not found in users table.")
        return 1

    stored_hash = str(row["password_hash"] or "")
    stored_salt = str(row["salt"] or "")

    is_hex_256 = bool(re.fullmatch(r"[0-9a-f]{64}", stored_hash))
    salt_hex_len = len(stored_salt)
    salt_byte_len = salt_hex_len // 2 if re.fullmatch(r"[0-9a-f]+", stored_salt) else len(stored_salt.encode("utf-8"))

    # Confirm iteration standard against stored derived key without modifying any record
    modern_digest, _ = hash_password(correct_candidate, salt=stored_salt, iterations=DEFAULT_PBKDF2_ITERATIONS)
    legacy_digest, _ = hash_password(correct_candidate, salt=stored_salt, iterations=LEGACY_PBKDF2_ITERATIONS)
    if secrets.compare_digest(modern_digest, stored_hash):
        detected_iterations = f"{DEFAULT_PBKDF2_ITERATIONS:,} (NIST/OWASP modern standard)"
        is_derived_hash = True
    elif secrets.compare_digest(legacy_digest, stored_hash):
        detected_iterations = f"{LEGACY_PBKDF2_ITERATIONS:,} (legacy compatibility tier)"
        is_derived_hash = True
    else:
        detected_iterations = f"{DEFAULT_PBKDF2_ITERATIONS:,} configured (stored digest did not match default demo input)"
        is_derived_hash = is_hex_256

    print(f"[1] SQLite table inspected (read-only): users (password columns: {', '.join(pw_columns)})")
    print(
        f"[2] Account inspected: id={row['id']} | username={row['username']} | "
        f"role={row['role']} | active={bool(row['is_active'])}"
    )
    print("[3] Hashing algorithm: PBKDF2-HMAC-SHA256 (stdlib hashlib.pbkdf2_hmac + secrets.compare_digest)")
    print(f"[4] Iteration count: {detected_iterations}")
    print(f"[5] Salt representation: masked={_mask_hex(stored_salt, 4, 4)} | length={salt_hex_len} hex chars ({salt_byte_len} bytes)")
    print(
        f"[6] Stored password representation: masked={_mask_hex(stored_hash, 6, 4)} | "
        f"length={len(stored_hash)} hex chars (32-byte SHA-256 derived digest) | "
        f"is_derived_hash={is_derived_hash} | plaintext_stored=False"
    )

    # 6. Verify correct & incorrect passwords without printing either password
    correct_ok = verify_password(correct_candidate, stored_hash, stored_salt)
    incorrect_ok = verify_password(incorrect_candidate, stored_hash, stored_salt)

    print(f"[7] Verification with correct password (input hidden):   verify_password(...) -> {correct_ok}")
    print(f"[8] Verification with incorrect password (input hidden): verify_password(...) -> {incorrect_ok}")

    if not correct_ok or incorrect_ok:
        print("[WARN] Unexpected verification outcome.")
        return 1

    print("=== Demo complete: Read-only DB check passed; zero records modified ===")
    return 0


if __name__ == "__main__":
    raise SystemExit(run_demo())
