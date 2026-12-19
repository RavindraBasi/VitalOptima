"""
VitalOptima Requirement R4 Automated Test Suite: Input Validation & Rate Limiting.

Supports ONLY the project's two configured roles:
- ADMIN
- ADMISSION_OFFICER

Verifies:
1. Patient admission input validation (required fields, types, identifiers, age, gender,
   dates, clinical notes, and ensuring rejected records never reach patient_admissions).
2. Login and user-management input validation without crashes or leaked tracebacks.
3. Brute-force login protection (per-account and per-IP) persisting across restarts/sessions.
4. Configurable application-level rate limiting on admission & user-management actions,
   persisting across new login sessions / page refreshes without blocking other users.
5. Application and UI stability after rejected requests (via Streamlit AppTest).
"""
import os
import secrets
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from config import (  # noqa: E402
    RATE_LIMIT_ADMISSION_MAX_REQUESTS,
    RATE_LIMIT_ADMISSION_WINDOW_SECONDS,
    RATE_LIMIT_LOGIN_ATTEMPTS,
    RATE_LIMIT_LOGIN_IP_ATTEMPTS,
    RATE_LIMIT_LOGIN_WINDOW_SECONDS,
    RATE_LIMIT_USER_MGMT_MAX_REQUESTS,
    RATE_LIMIT_USER_MGMT_WINDOW_SECONDS,
)
from db.database import get_sqlite_connection, init_db  # noqa: E402
from services.admission_service import (  # noqa: E402
    create_patient_admission,
    discharge_patient,
    transfer_patient,
)
from services.auth_service import (  # noqa: E402
    ROLE_ADMISSION_OFFICER,
    RateLimitExceededError,
    _FAILED_LOGINS,
    authenticate_user,
    clear_failed_login_attempts,
    clear_rate_limit_events,
    create_new_user,
    is_account_locked,
    is_ip_locked,
    revoke_server_session,
    update_user_profile,
)
from ui.components import format_safe_ui_error  # noqa: E402


def _run_admission_ui_for_test():
    """Minimal Streamlit runner for testing Admission Workspace stability on invalid submissions."""
    from ui.views.admission_workspace import show_admission_workspace

    show_admission_workspace()


class TestR4ValidationAndRateLimiting(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        clear_failed_login_attempts("admin", clear_global=True)
        clear_failed_login_attempts("admit_officer")
        clear_rate_limit_events()
        self.created_tokens = []
        self.cleanup_patient_prefix = "PAT-R4V-"
        self.admin_user = authenticate_user("admin", "Admin@Vital2026!")
        self.officer_user = authenticate_user("admit_officer", "Admit@Vital2026!")
        self.assertIsNotNone(self.admin_user)
        self.assertIsNotNone(self.officer_user)
        self.created_tokens.extend(
            [self.admin_user["session_token"], self.officer_user["session_token"]]
        )

    def tearDown(self):
        clear_rate_limit_events()
        clear_failed_login_attempts("admin", clear_global=True)
        clear_failed_login_attempts("admit_officer")
        for token in self.created_tokens:
            if token:
                revoke_server_session(token)
        conn = get_sqlite_connection()
        conn.execute("DELETE FROM patient_admissions WHERE patient_id LIKE 'PAT-R4V-%'")
        conn.execute("DELETE FROM users WHERE username LIKE 'r4_temp_%'")
        conn.commit()
        conn.close()

    def _count_test_admissions(self) -> int:
        conn = get_sqlite_connection()
        cnt = conn.execute(
            "SELECT COUNT(*) FROM patient_admissions WHERE patient_id LIKE 'PAT-R4V-%'"
        ).fetchone()[0]
        conn.close()
        return int(cnt)

    def test_01_configurable_rate_limit_defaults_loaded(self):
        """Rate-limiting config constants exist and have sensible positive defaults."""
        self.assertEqual(RATE_LIMIT_LOGIN_ATTEMPTS, 5)
        self.assertEqual(RATE_LIMIT_LOGIN_IP_ATTEMPTS, 15)
        self.assertEqual(RATE_LIMIT_LOGIN_WINDOW_SECONDS, 900)
        self.assertEqual(RATE_LIMIT_ADMISSION_MAX_REQUESTS, 30)
        self.assertEqual(RATE_LIMIT_ADMISSION_WINDOW_SECONDS, 60)
        self.assertEqual(RATE_LIMIT_USER_MGMT_MAX_REQUESTS, 20)
        self.assertEqual(RATE_LIMIT_USER_MGMT_WINDOW_SECONDS, 60)

    def test_02_missing_and_invalid_patient_fields_rejected_before_db(self):
        """Missing required fields, invalid types, age, gender, bed, and notes never touch DB."""
        before_count = self._count_test_admissions()

        invalid_payloads = [
            # Missing required patient_id / name / department
            dict(patient_id="", patient_name="Alice Brown", department="Medicine", admission_type="Emergency"),
            dict(patient_id="   ", patient_name="Alice Brown", department="Medicine", admission_type="Emergency"),
            dict(patient_id="PAT-R4V-001", patient_name="", department="Medicine", admission_type="Emergency"),
            dict(patient_id="PAT-R4V-001", patient_name="Alice Brown", department="", admission_type="Emergency"),
            # Bad data types
            dict(patient_id=12345, patient_name="Alice Brown", department="Medicine", admission_type="Emergency"),
            dict(patient_id="PAT-R4V-001", patient_name=["Alice"], department="Medicine", admission_type="Emergency"),
            # Malformed identifier / XSS in name / notes
            dict(patient_id="PAT;DROP TABLE", patient_name="Alice Brown", department="Medicine", admission_type="Emergency"),
            dict(patient_id="PAT-R4V-001", patient_name="<script>alert(1)</script>", department="Medicine", admission_type="Emergency"),
            dict(patient_id="PAT-R4V-001", patient_name="123456", department="Medicine", admission_type="Emergency"),
            # Invalid age (negative, >120, float, bool, string)
            dict(patient_id="PAT-R4V-001", patient_name="Alice Brown", department="Medicine", admission_type="Emergency", age=-1),
            dict(patient_id="PAT-R4V-001", patient_name="Alice Brown", department="Medicine", admission_type="Emergency", age=121),
            dict(patient_id="PAT-R4V-001", patient_name="Alice Brown", department="Medicine", admission_type="Emergency", age=42.5),
            dict(patient_id="PAT-R4V-001", patient_name="Alice Brown", department="Medicine", admission_type="Emergency", age=True),
            dict(patient_id="PAT-R4V-001", patient_name="Alice Brown", department="Medicine", admission_type="Emergency", age="45"),
            # Invalid gender / admission type / bed / notes
            dict(patient_id="PAT-R4V-001", patient_name="Alice Brown", department="Medicine", admission_type="Emergency", gender="Alien"),
            dict(patient_id="PAT-R4V-001", patient_name="Alice Brown", department="Medicine", admission_type="UnknownType"),
            dict(patient_id="PAT-R4V-001", patient_name="Alice Brown", department="Medicine", admission_type="Emergency", bed_number="BAD BED!"),
            dict(patient_id="PAT-R4V-001", patient_name="Alice Brown", department="Medicine", admission_type="Emergency", clinical_notes="<script>x</script>"),
            dict(patient_id="PAT-R4V-001", patient_name="Alice Brown", department="Medicine", admission_type="Emergency", clinical_notes="A" * 2001),
        ]

        for kwargs in invalid_payloads:
            with self.assertRaises(ValueError, msg=f"Should reject invalid admission payload: {kwargs}"):
                create_patient_admission(actor_user=self.officer_user, **kwargs)

        # Invalid discharge & transfer inputs
        with self.assertRaises(ValueError):
            discharge_patient("", actor_user=self.officer_user)
        with self.assertRaises(ValueError):
            transfer_patient("", "Medicine", "MED-B01", actor_user=self.officer_user)
        with self.assertRaises(ValueError):
            transfer_patient("ADM-12345", "", "MED-B01", actor_user=self.officer_user)
        with self.assertRaises(ValueError):
            transfer_patient("ADM-12345", "Medicine", "", actor_user=self.officer_user)

        self.assertEqual(self._count_test_admissions(), before_count)

    def test_03_invalid_and_valid_admission_discharge_dates(self):
        """Invalid dates (bad format, impossible calendar day, too far future, discharge < admit) are rejected."""
        future_date = (datetime.utcnow() + timedelta(days=5)).strftime("%Y-%m-%d %H:%M:%S")
        for bad_date in ("not-a-date", "2026-02-30", "2026-13-01", "1850-01-01", future_date, 12345, True):
            with self.assertRaises(ValueError, msg=f"Should reject invalid admitted_at={bad_date!r}"):
                create_patient_admission(
                    patient_id="PAT-R4V-DATE-BAD",
                    patient_name="Date Check Patient",
                    department="Medicine",
                    admission_type="Elective",
                    age=40,
                    gender="Female",
                    admitted_at=bad_date,
                    actor_user=self.officer_user,
                )

        # Valid explicit admission date succeeds, then invalid discharge before admit fails
        admit_time = (datetime.utcnow() - timedelta(hours=4)).strftime("%Y-%m-%d %H:%M:%S")
        earlier_discharge = (datetime.utcnow() - timedelta(hours=8)).strftime("%Y-%m-%d %H:%M:%S")
        created = create_patient_admission(
            patient_id="PAT-R4V-DATE-OK",
            patient_name="Valid Date Patient",
            department="Medicine",
            admission_type="Elective",
            age=52,
            gender="Male",
            bed_number="MED-B20",
            admitted_at=admit_time,
            actor_user=self.officer_user,
        )
        self.assertTrue(created["success"])
        with self.assertRaises(ValueError):
            discharge_patient(
                created["admission_id"],
                discharged_at=earlier_discharge,
                actor_user=self.officer_user,
            )
        # Valid discharge succeeds
        discharged = discharge_patient(
            created["admission_id"],
            discharge_notes="Stable discharge",
            discharged_at=datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S"),
            actor_user=self.officer_user,
        )
        self.assertTrue(discharged["success"])

    def test_04_login_and_user_management_input_validation(self):
        """Malformed login and user-management inputs fail safely without crashes or plaintext exposure."""
        # Non-string / oversized / null-byte credentials do not raise TypeError or AttributeError
        self.assertIsNone(authenticate_user(None, "Admin@Vital2026!"))  # type: ignore[arg-type]
        self.assertIsNone(authenticate_user(12345, ["Admin@Vital2026!"]))  # type: ignore[arg-type]
        self.assertIsNone(authenticate_user("admin\x00", "Admin@Vital2026!"))
        self.assertIsNone(authenticate_user("admin", "P" * 300))

        # Invalid create_new_user payloads (preserving 2 roles only)
        bad_users = [
            dict(username="ab", password="ValidPass@2026!", role=ROLE_ADMISSION_OFFICER, full_name="John Doe"),
            dict(username="bad user!", password="ValidPass@2026!", role=ROLE_ADMISSION_OFFICER, full_name="John Doe"),
            dict(username="valid_usr1", password="weak", role=ROLE_ADMISSION_OFFICER, full_name="John Doe"),
            dict(username="valid_usr1", password="ValidPass@2026!", role="nurse", full_name="John Doe"),
            dict(username="valid_usr1", password="ValidPass@2026!", role=ROLE_ADMISSION_OFFICER, full_name="<script>x</script>"),
            dict(username="valid_usr1", password="ValidPass@2026!", role=ROLE_ADMISSION_OFFICER, full_name="12345"),
        ]
        for kwargs in bad_users:
            with self.assertRaises(ValueError, msg=f"Should reject user payload: {kwargs}"):
                create_new_user(actor_user=self.admin_user, **kwargs)

        with self.assertRaises(ValueError):
            update_user_profile("admit_officer", full_name="<b>Hack</b>", actor_user=self.admin_user)

    def test_05_repeated_login_attempts_trigger_persistent_lockout_and_ip_limit(self):
        """Repeated failed logins lock both account and client IP persistently across memory clears."""
        test_ip = "203.0.113.77"
        try:
            for i in range(RATE_LIMIT_LOGIN_ATTEMPTS):
                res = authenticate_user("admit_officer", f"WrongPass{i}!", ip_address=test_ip)
                self.assertIsNone(res)

            locked, rem = is_account_locked("admit_officer")
            self.assertTrue(locked)
            self.assertGreater(rem, 0)

            # Clearing in-memory dict simulates page refresh / server restart — DB still locks!
            _FAILED_LOGINS.clear()
            locked_after_refresh, _ = is_account_locked("admit_officer")
            self.assertTrue(locked_after_refresh)
            self.assertIsNone(authenticate_user("admit_officer", "Admit@Vital2026!", ip_address=test_ip))

            # Further failed attempts across random usernames lock the IP too
            for j in range(RATE_LIMIT_LOGIN_IP_ATTEMPTS - RATE_LIMIT_LOGIN_ATTEMPTS):
                authenticate_user(f"nonexistent_u_{j}", "BadPass@2026!", ip_address=test_ip)
            ip_locked, ip_rem = is_ip_locked(test_ip)
            self.assertTrue(ip_locked)
            self.assertGreater(ip_rem, 0)
        finally:
            clear_failed_login_attempts("admit_officer", ip_address=test_ip)

    def test_06_rate_limiting_allows_within_limit_blocks_excess_and_persists_across_sessions(self):
        """Requests within limit succeed; excess raises RateLimitExceededError and new session cannot bypass it."""
        with patch.dict(
            os.environ,
            {
                "RATE_LIMIT_ADMISSION_MAX_REQUESTS": "3",
                "RATE_LIMIT_ADMISSION_WINDOW_SECONDS": "60",
                "RATE_LIMIT_USER_MGMT_MAX_REQUESTS": "2",
                "RATE_LIMIT_USER_MGMT_WINDOW_SECONDS": "60",
            },
        ):
            # 3 admission calls within limit succeed
            adm = create_patient_admission(
                patient_id="PAT-R4V-RL1",
                patient_name="Rate Limit Patient One",
                department="Medicine",
                admission_type="Emergency",
                age=33,
                gender="Male",
                bed_number="MED-B21",
                actor_user=self.officer_user,
            )
            self.assertTrue(adm["success"])
            tr = transfer_patient(
                adm["admission_id"], "Surgery", "SUR-B10", transfer_notes="Step-down", actor_user=self.officer_user
            )
            self.assertTrue(tr["success"])
            dis = discharge_patient(adm["admission_id"], discharge_notes="Recovered", actor_user=self.officer_user)
            self.assertTrue(dis["success"])

            # 4th call from SAME officer exceeds limit
            with self.assertRaises(RateLimitExceededError) as ctx:
                create_patient_admission(
                    patient_id="PAT-R4V-RL2",
                    patient_name="Rate Limit Blocked Patient",
                    department="Medicine",
                    admission_type="Emergency",
                    actor_user=self.officer_user,
                )
            self.assertGreaterEqual(ctx.exception.retry_after_seconds, 1)

            # Opening a brand-new login session for the SAME user cannot bypass the limit!
            fresh_officer_session = authenticate_user("admit_officer", "Admit@Vital2026!")
            self.assertIsNotNone(fresh_officer_session)
            self.created_tokens.append(fresh_officer_session["session_token"])
            with self.assertRaises(RateLimitExceededError):
                create_patient_admission(
                    patient_id="PAT-R4V-RL3",
                    patient_name="Bypass Attempt Patient",
                    department="Medicine",
                    admission_type="Emergency",
                    actor_user=fresh_officer_session,
                )

            # Another legitimate hospital user (admin) is NOT unnecessarily blocked!
            from services.admission_service import get_available_beds_for_department
            avail_bed = get_available_beds_for_department("Medicine", actor_user=self.admin_user)[0]
            adm_other = create_patient_admission(
                patient_id="PAT-R4V-OTHER",
                patient_name="Other Clinician Patient",
                department="Medicine",
                admission_type="Elective",
                age=29,
                gender="Female",
                bed_number=avail_bed,
                actor_user=self.admin_user,
            )
            self.assertTrue(adm_other["success"])
            discharge_patient(adm_other["admission_id"], actor_user=self.admin_user)

            # User-management rate limit (2 allowed, 3rd blocked)
            temp_uname = f"r4_temp_{secrets.token_hex(4)}"
            created_u = create_new_user(
                username=temp_uname,
                password="OfficerPass@2026!",
                role=ROLE_ADMISSION_OFFICER,
                full_name="Temp Officer R4",
                department="Admissions",
                actor_user=self.admin_user,
            )
            self.assertEqual(created_u["username"], temp_uname)
            update_user_profile(temp_uname, department="Emergency", actor_user=self.admin_user)
            with self.assertRaises(RateLimitExceededError):
                update_user_profile(temp_uname, department="Surgery", actor_user=self.admin_user)

    def test_07_safe_ui_error_formatting_and_stability_after_rejected_requests(self):
        """UI stays stable after rejected requests and hides raw SQL/stack internals."""
        msg_rl = format_safe_ui_error(
            RateLimitExceededError("Too many requests", retry_after_seconds=10, action_name="admission_ops", limit=3, window_seconds=60)
        )
        self.assertIn("Too many requests", msg_rl)

        msg_val = format_safe_ui_error(ValueError("Patient age must be between 0 and 120."))
        self.assertEqual(msg_val, "Patient age must be between 0 and 120.")

        # Unexpected internal exception must NOT leak SQL paths or stack traces to UI
        msg_internal = format_safe_ui_error(RuntimeError("sqlite3 OperationalError at C:/secret/db/path"))
        self.assertNotIn("sqlite3", msg_internal)
        self.assertNotIn("C:/secret", msg_internal)

        # Verify Streamlit Admission Workspace remains stable across invalid input submission
        at = AppTest.from_function(_run_admission_ui_for_test, default_timeout=20)
        at.session_state["authenticated_user"] = dict(self.officer_user)
        at.run()
        self.assertFalse(at.exception)

        # Submit with blank patient name -> shows clean validation error without crashing
        for btn in at.button:
            if "Confirm Admission" in btn.label:
                btn.click()
                break
        at.run()
        self.assertFalse(at.exception)
        self.assertTrue(any("required" in e.value.lower() for e in at.error))


if __name__ == "__main__":
    unittest.main()
