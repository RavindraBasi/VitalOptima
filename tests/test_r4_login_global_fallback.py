"""
VitalOptima Requirement R4 Priority 3 Tests: Global Login Rate Limiting When Client IP Is Unavailable.

Covers ONLY the project's two configured roles:
- ADMIN
- ADMISSION_OFFICER

Verifies:
1. Preserved defaults: 5 per account, 15 per IP, 25 global fallback (IP unavailable), 900s window.
2. Repeated failed logins across different usernames with ip_address=None trigger persistent global fallback lockout.
3. Fallback applies ONLY when IP is unavailable; explicit client IP logins remain isolated and per-account/per-IP limits still work.
4. Global fallback lockout persists across in-memory reset and init_db() database reinitialization.
5. Concurrent failed login attempts with ip_address=None are thread-safe and accurately counted.
6. Successful login clears only the user's account failures without clearing existing global fallback counters.
7. Streamlit login UI returns safe, user-friendly cooldown messages when global fallback is locked without crashing.
"""
import os
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from config import (  # noqa: E402
    RATE_LIMIT_LOGIN_ATTEMPTS,
    RATE_LIMIT_LOGIN_GLOBAL_FALLBACK_ATTEMPTS,
    RATE_LIMIT_LOGIN_IP_ATTEMPTS,
    RATE_LIMIT_LOGIN_WINDOW_SECONDS,
)
from db.database import get_sqlite_connection, init_db  # noqa: E402
from services.auth_service import (  # noqa: E402
    GLOBAL_FALLBACK_ATTEMPT_TYPE,
    GLOBAL_FALLBACK_BUCKET_ID,
    ROLE_ADMIN,
    ROLE_ADMISSION_OFFICER,
    _FAILED_LOGINS,
    authenticate_user,
    clear_failed_login_attempts,
    clear_global_fallback_lockout,
    is_account_locked,
    is_global_fallback_locked,
    is_ip_locked,
    revoke_server_session,
)


def _run_login_view_for_test():
    """Top-level AppTest runner invoking show_login_view."""
    from ui.views.login_view import show_login_view

    show_login_view()


class TestR4GlobalLoginFallbackRateLimit(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        clear_failed_login_attempts("admin", clear_global=True)
        clear_failed_login_attempts("admit_officer", clear_global=True)
        self.created_tokens = []

    def tearDown(self):
        clear_global_fallback_lockout()
        clear_failed_login_attempts("admin")
        clear_failed_login_attempts("admit_officer")
        for token in self.created_tokens:
            if token:
                revoke_server_session(token)
        conn = get_sqlite_connection()
        conn.execute("DELETE FROM login_attempts WHERE identifier LIKE 'spray_u_%' OR identifier LIKE 'conc_u_%'")
        conn.commit()
        conn.close()

    def _global_fallback_count(self) -> int:
        conn = get_sqlite_connection()
        cnt = conn.execute(
            "SELECT COUNT(*) FROM login_attempts WHERE identifier = ? AND attempt_type = ? AND success = 0",
            (GLOBAL_FALLBACK_BUCKET_ID, GLOBAL_FALLBACK_ATTEMPT_TYPE),
        ).fetchone()[0]
        conn.close()
        return int(cnt)

    def test_01_preserved_and_global_fallback_threshold_defaults(self):
        """Per-account (5), per-IP (15), global-fallback (25), and window (900s) defaults are preserved."""
        self.assertEqual(RATE_LIMIT_LOGIN_ATTEMPTS, 5)
        self.assertEqual(RATE_LIMIT_LOGIN_IP_ATTEMPTS, 15)
        self.assertEqual(RATE_LIMIT_LOGIN_GLOBAL_FALLBACK_ATTEMPTS, 25)
        self.assertEqual(RATE_LIMIT_LOGIN_WINDOW_SECONDS, 900)
        self.assertEqual(is_ip_locked(None), (False, 0))

    def test_02_username_spraying_without_ip_triggers_persistent_global_lockout(self):
        """Failed logins across distinct usernames with ip_address=None lock unattributed logins persistently."""
        with patch.dict(os.environ, {"RATE_LIMIT_LOGIN_GLOBAL_FALLBACK_ATTEMPTS": "6"}):
            with patch("services.auth_service.hashlib.pbkdf2_hmac", return_value=b"0" * 32):
                for i in range(6):
                    uname = f"spray_u_{i}"
                    self.assertIsNone(authenticate_user(uname, f"SecretGuess{i}!", ip_address=None))
                    # Single attempt per distinct username must NOT trip 5-attempt account lockout
                    acct_locked, _ = is_account_locked(uname)
                    self.assertFalse(acct_locked)

            locked, rem = is_global_fallback_locked()
            self.assertTrue(locked)
            self.assertGreater(rem, 0)

            # Persists across memory clear & database/service reinitialization
            _FAILED_LOGINS.clear()
            init_db()
            locked_after, rem_after = is_global_fallback_locked()
            self.assertTrue(locked_after)
            self.assertGreater(rem_after, 0)

            # Even valid ADMIN and ADMISSION_OFFICER logins with IP=None are blocked during lockout
            self.assertIsNone(authenticate_user("admin", "Admin@Vital2026!", ip_address=None))
            self.assertIsNone(authenticate_user("admit_officer", "Admit@Vital2026!", ip_address=None))

            # No plaintext passwords stored in login_attempts
            conn = get_sqlite_connection()
            rows = conn.execute(
                "SELECT identifier, attempt_type, ip_address FROM login_attempts WHERE attempt_type = ?",
                (GLOBAL_FALLBACK_ATTEMPT_TYPE,),
            ).fetchall()
            conn.close()
            self.assertEqual(len(rows), 6)
            for row in rows:
                self.assertEqual(row["identifier"], GLOBAL_FALLBACK_BUCKET_ID)
                self.assertIsNone(row["ip_address"])
                self.assertNotIn("SecretGuess", row["identifier"])

    def test_03_fallback_applies_only_when_ip_unavailable_and_existing_limits_hold(self):
        """Requests with real client IP are unaffected by global fallback and still enforce per-IP/account limits."""
        explicit_ip = "198.51.100.42"
        clear_failed_login_attempts("admin", ip_address=explicit_ip)
        try:
            with patch.dict(os.environ, {"RATE_LIMIT_LOGIN_GLOBAL_FALLBACK_ATTEMPTS": "4"}):
                with patch("services.auth_service.hashlib.pbkdf2_hmac", return_value=b"0" * 32):
                    for i in range(4):
                        authenticate_user(f"spray_u_only_{i}", "BadPass@1!", ip_address=None)

                self.assertTrue(is_global_fallback_locked()[0])

                # Requests carrying an explicit client IP must NOT trigger or be blocked by global fallback
                admin_with_ip = authenticate_user("admin", "Admin@Vital2026!", ip_address=explicit_ip)
                self.assertIsNotNone(admin_with_ip)
                self.assertEqual(admin_with_ip["role"], ROLE_ADMIN)
                self.created_tokens.append(admin_with_ip["session_token"])

                officer_with_ip = authenticate_user("admit_officer", "Admit@Vital2026!", ip_address=explicit_ip)
                self.assertIsNotNone(officer_with_ip)
                self.assertEqual(officer_with_ip["role"], ROLE_ADMISSION_OFFICER)
                self.created_tokens.append(officer_with_ip["session_token"])

                # Normal per-account lockout (5 failed attempts) still triggers for explicit IP
                for i in range(5):
                    authenticate_user("spray_u_acct", f"Bad{i}!", ip_address=explicit_ip)
                self.assertTrue(is_account_locked("spray_u_acct")[0])
                clear_failed_login_attempts("spray_u_acct", ip_address=explicit_ip)
        finally:
            clear_failed_login_attempts("admin", ip_address=explicit_ip)
            clear_failed_login_attempts("admit_officer", ip_address=explicit_ip)

    def test_04_successful_login_resets_account_only_not_global_fallback(self):
        """Successful login clears user failures but never wipes out the shared global fallback counter."""
        with patch.dict(os.environ, {"RATE_LIMIT_LOGIN_GLOBAL_FALLBACK_ATTEMPTS": "10"}):
            with patch("services.auth_service.hashlib.pbkdf2_hmac", return_value=b"0" * 32):
                authenticate_user("admin", "WrongPass1!", ip_address=None)
                authenticate_user("spray_u_a", "WrongPass2!", ip_address=None)
                authenticate_user("spray_u_b", "WrongPass3!", ip_address=None)

            self.assertEqual(self._global_fallback_count(), 3)

            # Successful login by admin (below global threshold) clears admin's account failures ONLY
            user = authenticate_user("admin", "Admin@Vital2026!", ip_address=None)
            self.assertIsNotNone(user)
            self.created_tokens.append(user["session_token"])
            self.assertFalse(is_account_locked("admin")[0])
            self.assertEqual(self._global_fallback_count(), 3)

    def test_05_concurrent_failed_logins_without_ip_are_thread_safe(self):
        """Multi-threaded failed logins without IP safely persist all global fallback counts."""
        errors = []

        def worker(idx: int):
            try:
                authenticate_user(f"conc_u_{idx}", "BadConcurrentPass1!", ip_address=None)
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

        with patch("services.auth_service.hashlib.pbkdf2_hmac", return_value=b"0" * 32):
            threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

        self.assertEqual(errors, [])
        self.assertEqual(self._global_fallback_count(), 8)

    def test_06_login_ui_shows_safe_cooldown_message_when_global_fallback_locked(self):
        """Login UI rejects sign-in cleanly with safe cooldown guidance when IP is unavailable and throttled."""
        with patch.dict(os.environ, {"RATE_LIMIT_LOGIN_GLOBAL_FALLBACK_ATTEMPTS": "3"}):
            with patch("services.auth_service.hashlib.pbkdf2_hmac", return_value=b"0" * 32):
                for i in range(3):
                    authenticate_user(f"spray_u_ui_{i}", "WrongPass1!", ip_address=None)

            with patch("ui.views.login_view._get_client_ip", return_value=None):
                at = AppTest.from_function(_run_login_view_for_test, default_timeout=20)
                at.session_state["login_revealed"] = True
                at.run()
                self.assertFalse(at.exception)

                at.text_input(key="login_user_input").input("admin")
                at.text_input(key="login_pass_input").input("Admin@Vital2026!")
                for b in at.button:
                    if "Sign In" in b.label:
                        b.click()
                        break
                at.run()
                self.assertFalse(at.exception)
                self.assertNotIn("authenticated_user", at.session_state)
                errors = [e.value for e in at.error]
                self.assertTrue(
                    any("Too many failed login attempts" in msg for msg in errors),
                    msg=f"Expected cooldown alert, got: {errors}",
                )
                for msg in errors:
                    self.assertNotIn("sqlite3", msg.lower())
                    self.assertNotIn("__global_no_ip__", msg)


if __name__ == "__main__":
    unittest.main()
