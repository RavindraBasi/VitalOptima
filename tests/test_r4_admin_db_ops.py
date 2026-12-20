"""
VitalOptima Requirement R4 Priority 1.2 Tests: Administrative Database Operations RBAC & Safety.

Secures and verifies:
- db.postgres.sync_csvs_to_postgres()
- db.database.backup_database()
- db.database.restore_database()

Strictly preserves ONLY the project's two roles: ADMIN and ADMISSION_OFFICER.
"""
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import config  # noqa: E402
from db.database import (  # noqa: E402
    backup_database,
    init_db,
    restore_database,
)
from db.postgres import sync_csvs_to_postgres  # noqa: E402
from services.auth_service import (  # noqa: E402
    AccessDeniedError,
    AuthenticationRequiredError,
    ROLE_ADMIN,
    ROLE_ADMISSION_OFFICER,
    authenticate_user,
    clear_failed_login_attempts,
    get_recent_audit_logs,
    revoke_server_session,
)


def _run_explorer_for_test():
    """AppTest helper invoking show_historical_data_view."""
    from ui.views.postgres_explorer import show_historical_data_view

    show_historical_data_view()


class TestR4AdminDatabaseOperations(unittest.TestCase):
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
        self.tmp_dir = Path(tempfile.mkdtemp(prefix="r4_admin_db_"))

    def tearDown(self):
        for user in (self.admin_user, self.officer_user):
            if user and user.get("session_token"):
                revoke_server_session(user["session_token"])
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_01_admin_can_backup_and_restore_database_safely(self):
        """Verified ADMIN can create an atomic backup and restore into a target database."""
        backup_file = self.tmp_dir / "valid_backup.db"
        created = backup_database(backup_file, actor_user=self.admin_user)
        self.assertEqual(created, backup_file)
        self.assertTrue(backup_file.exists())
        self.assertGreater(backup_file.stat().st_size, 0)

        # Verify success audit entry logged without secrets
        logs = get_recent_audit_logs(limit=10, actor_user=self.admin_user)
        b_entry = next((r for r in logs if r["action"] == "db.backup" and r["status"] == "SUCCESS"), None)
        self.assertIsNotNone(b_entry)
        self.assertEqual(b_entry["actor_username"], "admin")
        self.assertEqual(b_entry["actor_role"], ROLE_ADMIN)

        # Restore into an isolated temporary live DB path so real DB_PATH is untouched
        isolated_live_db = self.tmp_dir / "isolated_live.db"
        shutil.copy2(backup_file, isolated_live_db)

        # Add a marker row only inside backup_file, then verify restore overwrites isolated_live_db cleanly
        conn_bk = sqlite3.connect(str(backup_file))
        conn_bk.execute("CREATE TABLE IF NOT EXISTS r4_restore_marker (id INTEGER PRIMARY KEY, marker TEXT)")
        conn_bk.execute("INSERT INTO r4_restore_marker (marker) VALUES ('RESTORED_OK')")
        conn_bk.commit()
        conn_bk.close()

        with patch.object(config, "DB_PATH", isolated_live_db):
            ok = restore_database(backup_file, actor_user=self.admin_user)
            logs_after = get_recent_audit_logs(limit=10, actor_user=self.admin_user)
        self.assertTrue(ok)

        conn_live = sqlite3.connect(str(isolated_live_db))
        marker_val = conn_live.execute("SELECT marker FROM r4_restore_marker").fetchone()[0]
        conn_live.close()
        self.assertEqual(marker_val, "RESTORED_OK")

        r_entry = next((r for r in logs_after if r["action"] == "db.restore" and r["status"] == "SUCCESS"), None)
        self.assertIsNotNone(r_entry)

    def test_02_admin_can_sync_csvs_to_postgres_and_audit_logged(self):
        """Verified ADMIN can run sync_csvs_to_postgres with atomic transaction and audit logging."""
        mock_conn = MagicMock()
        mock_conn.execute.return_value.scalar.return_value = 3
        mock_engine = MagicMock()
        mock_engine.begin.return_value.__enter__.return_value = mock_conn
        mock_engine.begin.return_value.__exit__.return_value = False

        with (
            patch("db.postgres.get_engine", return_value=mock_engine),
            patch("db.postgres.init_postgres_schema", return_value=True),
            patch("pandas.DataFrame.to_sql", return_value=None),
        ):
            results = sync_csvs_to_postgres(actor_user=self.admin_user)

        self.assertIn("department_resources", results)
        self.assertIn("hospital_census_daily", results)
        logs = get_recent_audit_logs(limit=10, actor_user=self.admin_user)
        s_entry = next((r for r in logs if r["action"] == "db.sync_csvs_to_postgres" and r["status"] == "SUCCESS"), None)
        self.assertIsNotNone(s_entry)

    def test_03_admission_officer_denied_all_admin_db_operations(self):
        """ADMISSION_OFFICER is blocked from sync_csvs_to_postgres, backup_database, and restore_database."""
        self.assertEqual(self.officer_user["role"], ROLE_ADMISSION_OFFICER)
        backup_target = self.tmp_dir / "officer_blocked.db"

        with self.assertRaises(AccessDeniedError):
            backup_database(backup_target, actor_user=self.officer_user)
        self.assertFalse(backup_target.exists())

        with self.assertRaises(AccessDeniedError):
            restore_database(backup_target, actor_user=self.officer_user)

        with patch("db.postgres.init_postgres_schema") as mock_init_pg:
            with self.assertRaises(AccessDeniedError):
                sync_csvs_to_postgres(actor_user=self.officer_user)
            mock_init_pg.assert_not_called()

    def test_04_unauthenticated_and_forged_actors_rejected(self):
        """Unauthenticated callers, token-less dicts, invalid tokens, and spoofed roles are rejected."""
        backup_target = self.tmp_dir / "forged_blocked.db"
        invalid_actors = [
            None,
            {"username": "admin", "role": ROLE_ADMIN},  # token-less dict supplied without valid auth
            {"username": "ghost_admin", "role": ROLE_ADMIN},
            {"username": "admin", "role": ROLE_ADMIN, "session_token": "forged-session-token"},
        ]

        for actor in invalid_actors:
            with self.assertRaises(AuthenticationRequiredError, msg=f"backup_database should reject {actor!r}"):
                backup_database(backup_target, actor_user=actor)
            with self.assertRaises(AuthenticationRequiredError, msg=f"restore_database should reject {actor!r}"):
                restore_database(backup_target, actor_user=actor)
            with self.assertRaises(AuthenticationRequiredError, msg=f"sync_csvs_to_postgres should reject {actor!r}"):
                sync_csvs_to_postgres(actor_user=actor)

        # Officer session dict with tampered role='ADMIN' must raise AccessDeniedError
        spoofed_officer = {**self.officer_user, "role": ROLE_ADMIN}
        with self.assertRaises(AccessDeniedError):
            backup_database(backup_target, actor_user=spoofed_officer)
        with self.assertRaises(AccessDeniedError):
            restore_database(backup_target, actor_user=spoofed_officer)
        with self.assertRaises(AccessDeniedError):
            sync_csvs_to_postgres(actor_user=spoofed_officer)

        self.assertFalse(backup_target.exists())

    def test_05_failed_backup_restore_and_sync_preserve_consistent_state(self):
        """Corrupted/failing restore preserves the live DB; failed backup leaves no partial file; failed sync scrubs credentials."""
        # 1. Backup target error leaves no partial .db or .tmp artifacts
        bad_dir = self.tmp_dir / "dir_target"
        bad_dir.mkdir(parents=True, exist_ok=True)
        with self.assertRaises(ValueError):
            backup_database(bad_dir, actor_user=self.admin_user)

        staged_target = self.tmp_dir / "failed_backup.db"
        with patch("db.database._validate_sqlite_backup_file", side_effect=sqlite3.DatabaseError("simulated backup check error")):
            with self.assertRaises(sqlite3.DatabaseError):
                backup_database(staged_target, actor_user=self.admin_user)
        self.assertFalse(staged_target.exists())
        leftover_tmps = list(self.tmp_dir.glob("*.tmp"))
        self.assertEqual(leftover_tmps, [])

        # 2. Corrupted backup restore fails pre-flight and preserves isolated live DB contents intact
        isolated_live = self.tmp_dir / "safe_live.db"
        backup_database(isolated_live, actor_user=self.admin_user)
        conn = sqlite3.connect(str(isolated_live))
        conn.execute("CREATE TABLE intact_records (id INTEGER PRIMARY KEY, val TEXT)")
        conn.execute("INSERT INTO intact_records (val) VALUES ('KEEP_ME')")
        conn.commit()
        conn.close()

        valid_other_bk = self.tmp_dir / "other.db"
        backup_database(valid_other_bk, actor_user=self.admin_user)

        corrupt_bk = self.tmp_dir / "corrupt.db"
        corrupt_bk.write_bytes(b"NOT_A_VALID_SQLITE_FILE" * 16)

        with patch.object(config, "DB_PATH", isolated_live):
            with self.assertRaises(sqlite3.DatabaseError):
                restore_database(corrupt_bk, actor_user=self.admin_user)
            with self.assertRaises(FileNotFoundError):
                restore_database(self.tmp_dir / "missing.db", actor_user=self.admin_user)

            # Simulate mid-restore failure after rollback snapshot -> original KEEP_ME table preserved
            with patch(
                "db.database._validate_sqlite_backup_file",
                side_effect=[None, sqlite3.DatabaseError("simulated post-restore failure")],
            ):
                with self.assertRaises(sqlite3.DatabaseError):
                    restore_database(valid_other_bk, actor_user=self.admin_user)
            isolated_logs = get_recent_audit_logs(limit=10, actor_user=self.admin_user)

        self.assertTrue(any(r["action"] == "db.restore" and r["status"] == "FAILED" for r in isolated_logs))

        conn_check = sqlite3.connect(str(isolated_live))
        kept = conn_check.execute("SELECT val FROM intact_records").fetchone()[0]
        conn_check.close()
        self.assertEqual(kept, "KEEP_ME")

        # 3. Failed PostgreSQL sync scrubs URI password before recording audit log
        mock_engine = MagicMock()
        mock_engine.begin.side_effect = RuntimeError("postgresql://dbuser:SUPERSECRET@host:5432/neondb connection failed")
        with (
            patch("db.postgres.get_engine", return_value=mock_engine),
            patch("db.postgres.init_postgres_schema", return_value=True),
        ):
            with self.assertRaises(RuntimeError) as ctx:
                sync_csvs_to_postgres(actor_user=self.admin_user)
            self.assertNotIn("SUPERSECRET", str(ctx.exception))

        logs = get_recent_audit_logs(limit=15, actor_user=self.admin_user)
        failed_sync = next((r for r in logs if r["action"] == "db.sync_csvs_to_postgres" and r["status"] == "FAILED"), None)
        self.assertIsNotNone(failed_sync)
        self.assertNotIn("SUPERSECRET", str(failed_sync.get("details") or ""))

    def test_06_postgres_explorer_ui_passes_verified_actor_to_sync(self):
        """Historical Data & Records UI forwards verified actor_user to sync_csvs_to_postgres."""
        from streamlit.testing.v1 import AppTest

        with (
            patch("db.postgres.get_engine", return_value=None),
            patch("ui.views.postgres_explorer.sync_csvs_to_postgres", return_value={"department_resources": 17}) as mock_sync,
        ):
            at = AppTest.from_function(_run_explorer_for_test, default_timeout=20)
            at.session_state["authenticated_user"] = dict(self.admin_user)
            at.run()
            self.assertFalse(at.exception)
            sync_btns = [b for b in at.button if "Sync CSVs" in b.label]
            self.assertTrue(sync_btns)
            sync_btns[0].click().run()
            self.assertFalse(at.exception)
            mock_sync.assert_called_once()
            self.assertEqual(mock_sync.call_args.kwargs.get("actor_user", {}).get("username"), "admin")


if __name__ == "__main__":
    unittest.main()
