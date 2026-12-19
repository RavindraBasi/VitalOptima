"""
VitalOptima Requirement R4 Priority 2 Tests: Admin Audit Integrity Verification Interface.

Covers ONLY the project's two configured roles:
- ADMIN
- ADMISSION_OFFICER

Verifies:
1. ADMIN can trigger read-only audit integrity verification via backend and Settings UI.
2. ADMISSION_OFFICER, unauthenticated callers, and forged actors are denied.
3. Valid audit chain displays success, record counts, timestamp, SQLite scope, and Postgres limitation.
4. Tampered audit chain displays failure cleanly without leaking sensitive payload/credentials.
5. Database errors during verification are handled safely without crashes or traceback leakage.
6. Verification never modifies or deletes audit records.
"""
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import config  # noqa: E402
from db.database import init_db  # noqa: E402
from services.auth_service import (  # noqa: E402
    AccessDeniedError,
    AuthenticationRequiredError,
    ROLE_ADMIN,
    ROLE_ADMISSION_OFFICER,
    authenticate_user,
    clear_failed_login_attempts,
    get_sqlite_conn,
    revoke_server_session,
    verify_audit_integrity,
)


def _run_settings_view_for_test():
    """Top-level AppTest runner for Settings & Access Management view."""
    from ui.views.settings_view import show_settings_view

    show_settings_view()


class TestR4AuditIntegrityInterface(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        clear_failed_login_attempts("admin")
        clear_failed_login_attempts("admit_officer")
        self.admin_user = authenticate_user("admin", "Admin@Vital2026!")
        self.officer_user = authenticate_user("admit_officer", "Admit@Vital2026!")
        self.assertIsNotNone(self.admin_user)
        self.assertIsNotNone(self.officer_user)
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="r4_audit_int_"))

    def tearDown(self):
        for user in (self.admin_user, self.officer_user):
            if user and user.get("session_token"):
                revoke_server_session(user["session_token"])
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def _audit_snapshot(self) -> tuple[int, int]:
        conn = get_sqlite_conn()
        row = conn.execute("SELECT COUNT(*), COALESCE(MAX(id), 0) FROM audit_logs").fetchone()
        conn.close()
        return int(row[0]), int(row[1])

    def test_01_admin_can_verify_audit_integrity_without_mutating_records(self):
        """ADMIN can run read-only verification and inspect SQLite scope + Postgres limitation."""
        before_cnt, before_max = self._audit_snapshot()
        res = verify_audit_integrity(actor_user=self.admin_user)
        after_cnt, after_max = self._audit_snapshot()

        self.assertTrue(res["valid"])
        self.assertTrue(res["hash_chain_valid"])
        self.assertEqual(res["status"], "VERIFIED")
        self.assertGreater(res["total_records"], 0)
        self.assertIsNone(res["first_failure"])
        self.assertTrue(res["verified_at"])
        self.assertEqual(res["database_checked"], "SQLite (local audit_logs)")
        self.assertFalse(res["postgresql_verified"])
        self.assertIn("PostgreSQL", res["limitation_note"])
        # Strictly read-only: no audit rows inserted, modified, or deleted
        self.assertEqual((after_cnt, after_max), (before_cnt, before_max))

    def test_02_officer_unauthenticated_and_forged_actors_denied(self):
        """ADMISSION_OFFICER, None, and forged actor dicts cannot verify audit integrity."""
        self.assertEqual(self.officer_user["role"], ROLE_ADMISSION_OFFICER)
        with self.assertRaises(AccessDeniedError):
            verify_audit_integrity(actor_user=self.officer_user)

        for bad_actor in (
            None,
            {"username": "admin", "role": ROLE_ADMIN},
            {"username": "admin", "role": ROLE_ADMIN, "session_token": "fake-token"},
        ):
            with self.assertRaises(AuthenticationRequiredError):
                verify_audit_integrity(actor_user=bad_actor)

        with self.assertRaises(AccessDeniedError):
            verify_audit_integrity(actor_user={**self.officer_user, "role": ROLE_ADMIN})

        # Officer denied in Settings UI as well
        at_off = AppTest.from_function(_run_settings_view_for_test, default_timeout=20)
        at_off.session_state["authenticated_user"] = dict(self.officer_user)
        at_off.run()
        self.assertFalse(at_off.exception)
        self.assertTrue(any("Access Denied" in e.value or "⛔" in e.value for e in at_off.error))
        self.assertFalse(any("Verify Audit Log Integrity" in b.label for b in at_off.button))

    def test_03_valid_chain_displays_success_in_settings_ui(self):
        """Clicking 'Verify Audit Log Integrity' in Settings UI displays SQLite verification metrics."""
        at = AppTest.from_function(_run_settings_view_for_test, default_timeout=20)
        at.session_state["authenticated_user"] = dict(self.admin_user)
        at.run()
        self.assertFalse(at.exception)

        verify_btn = next((b for b in at.button if "Verify Audit Log Integrity" in b.label), None)
        self.assertIsNotNone(verify_btn)
        verify_btn.click().run()
        self.assertFalse(at.exception)

        res = at.session_state["audit_integrity_result"]
        self.assertTrue(res["valid"])
        self.assertEqual(res["database_checked"], "SQLite (local audit_logs)")
        self.assertTrue(any("SQLite audit hash chain is valid" in s.value for s in at.success))
        self.assertTrue(any("SQLite" in i.value and "PostgreSQL" in i.value for i in at.info))
        metric_labels = {m.label: m.value for m in at.metric}
        self.assertEqual(metric_labels.get("Integrity Status"), "VERIFIED")
        self.assertEqual(metric_labels.get("Hash Chain Valid"), "Yes")

    def test_04_tampered_chain_displays_failure_safely_without_leaking_payload(self):
        """Tampered audit chain displays sanitized failure in backend & UI on an isolated DB copy."""
        isolated_db = self.tmp_dir / "tampered_audit.db"
        shutil.copy2(config.DB_PATH, isolated_db)

        conn = sqlite3.connect(str(isolated_db))
        conn.row_factory = sqlite3.Row
        target_row = conn.execute(
            "SELECT id FROM audit_logs WHERE record_hash IS NOT NULL ORDER BY id DESC LIMIT 1"
        ).fetchone()
        self.assertIsNotNone(target_row)
        tampered_id = int(target_row["id"])
        conn.execute(
            "UPDATE audit_logs SET details = 'SECRET_PATIENT_JOHN_DOE_TAMPER' WHERE id = ?",
            (tampered_id,),
        )
        conn.commit()
        conn.close()

        with patch.object(config, "DB_PATH", isolated_db):
            res = verify_audit_integrity(actor_user=self.admin_user)
            self.assertFalse(res["valid"])
            self.assertFalse(res["hash_chain_valid"])
            self.assertEqual(res["status"], "TAMPERED")
            self.assertEqual(res["tampered_at_id"], tampered_id)
            self.assertIn(str(tampered_id), str(res["first_failure"]))
            # Must not leak record details/payload or hashes
            self.assertNotIn("SECRET_PATIENT_JOHN_DOE_TAMPER", str(res["first_failure"]))

            at = AppTest.from_function(_run_settings_view_for_test, default_timeout=20)
            at.session_state["authenticated_user"] = dict(self.admin_user)
            at.run()
            verify_btn = next((b for b in at.button if "Verify Audit Log Integrity" in b.label), None)
            self.assertIsNotNone(verify_btn)
            verify_btn.click().run()
            self.assertFalse(at.exception)
            self.assertTrue(any(str(tampered_id) in e.value for e in at.error))
            self.assertFalse(any("SECRET_PATIENT_JOHN_DOE_TAMPER" in e.value for e in at.error))

    def test_05_database_error_handled_safely_in_backend_and_ui(self):
        """DB errors during verification return safe ERROR status and never expose tracebacks/paths."""
        with patch(
            "services.auth_service.verify_audit_log_chain",
            return_value={
                "valid": False,
                "total_records": 0,
                "chained_records": 0,
                "tampered_at_id": None,
                "details": "Verification error: sqlite3 OperationalError C:/secret/db/vitaloptima.db locked",
            },
        ):
            res = verify_audit_integrity(actor_user=self.admin_user)
            self.assertFalse(res["valid"])
            self.assertEqual(res["status"], "ERROR")
            self.assertNotIn("C:/secret", str(res["first_failure"]))
            self.assertNotIn("sqlite3", str(res["first_failure"]))

            at = AppTest.from_function(_run_settings_view_for_test, default_timeout=20)
            at.session_state["authenticated_user"] = dict(self.admin_user)
            at.run()
            verify_btn = next((b for b in at.button if "Verify Audit Log Integrity" in b.label), None)
            self.assertIsNotNone(verify_btn)
            verify_btn.click().run()
            self.assertFalse(at.exception)
            self.assertTrue(any("Unable to verify" in e.value for e in at.error))
            self.assertFalse(any("C:/secret" in e.value for e in at.error))


if __name__ == "__main__":
    unittest.main()
