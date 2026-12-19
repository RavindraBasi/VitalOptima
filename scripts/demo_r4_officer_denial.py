"""
Safe, repeatable live demonstration of R4 RBAC denial for ADMISSION_OFFICER.

Demonstrates:
1. Real server-side authentication for the existing demo account `admit_officer`.
2. Verified user identity & role inspection (without printing secrets or session tokens).
3. Enforcement of backend RBAC (`audit.view`) when calling `get_recent_audit_logs(actor_user=officer)`.
4. Clean handling of `AccessDeniedError` without crashing.
5. Independent verification via `ADMIN` (`get_recent_audit_logs`) that a persistent `DENIED` audit record was recorded.

Read-only with respect to patient records, user accounts, passwords, and configuration.
"""
from __future__ import annotations

import importlib
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

# Ensure SQLite schema is initialized using existing application bootstrap
importlib.import_module("db.database")

from services.auth_service import (  # noqa: E402
    AccessDeniedError,
    authenticate_user,
    get_recent_audit_logs,
    revoke_server_session,
)


def run_demo() -> int:
    officer = None
    admin = None
    try:
        print("=== VitalOptima R4 RBAC Denial Live Demo (ADMISSION_OFFICER) ===")

        # Establish baseline audit ID using authorized ADMIN view before the denied attempt
        admin = authenticate_user("admin", "Admin@Vital2026!")
        if not admin:
            print(
                "[ERROR] Could not authenticate 'admin' to inspect baseline audit logs. "
                "Ensure local demo mode (APP_ENV=development, SEED_DEMO_USERS=true) is active."
            )
            return 1

        baseline_logs = get_recent_audit_logs(limit=10, actor_user=admin)
        max_id_before = max((int(row.get("id", 0)) for row in baseline_logs), default=0)

        # 1. Authenticate the existing ADMISSION_OFFICER demo account
        officer = authenticate_user("admit_officer", "Admit@Vital2026!")
        if not officer:
            print(
                "[ERROR] Could not authenticate 'admit_officer'. "
                "Verify demo mode is active and account is not locked out."
            )
            return 1

        # 2. Display verified authenticated user metadata (never printing tokens/passwords)
        print(
            "[1] Authenticated user verified: "
            f"username={officer['username']}, role={officer['role']}, "
            f"department={officer.get('department')}, session_active={bool(officer.get('session_token'))}"
        )

        # 3 & 4. Attempt Admin-only audit read and catch AccessDeniedError safely
        print("[2] Attempting restricted call: get_recent_audit_logs(actor_user=officer) ...")
        denied_caught = False
        try:
            get_recent_audit_logs(actor_user=officer)
            print("[FAIL] Unexpectedly succeeded; RBAC did not deny access.")
            return 1
        except AccessDeniedError as exc:
            denied_caught = True
            print(f"[3] Expected AccessDeniedError caught cleanly: {exc}")

        if not denied_caught:
            return 1

        # 5. Verify via authorized ADMIN call that a new DENIED audit record was persisted
        latest_logs = get_recent_audit_logs(limit=10, actor_user=admin)
        matching = [
            row
            for row in latest_logs
            if int(row.get("id", 0)) > max_id_before
            and row.get("actor_username") == "admit_officer"
            and row.get("actor_role") == "ADMISSION_OFFICER"
            and row.get("action") == "audit.view"
            and row.get("status") == "DENIED"
        ]
        if not matching:
            print("[FAIL] Expected persistent DENIED audit record was not found.")
            return 1

        evt = matching[0]
        print("[4] Verified persistent DENIED audit entry:")
        print(
            f"    id={evt.get('id')} | timestamp={evt.get('timestamp')} | "
            f"actor={evt.get('actor_username')} | role={evt.get('actor_role')} | "
            f"action={evt.get('action')} | status={evt.get('status')}"
        )
        print(f"    details={evt.get('details')}")
        print("=== Demo complete: RBAC denial enforced and audited with zero data mutation ===")
        return 0
    finally:
        if officer and officer.get("session_token"):
            revoke_server_session(officer["session_token"])
        if admin and admin.get("session_token"):
            revoke_server_session(admin["session_token"])


if __name__ == "__main__":
    raise SystemExit(run_demo())
