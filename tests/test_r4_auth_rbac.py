"""
VitalOptima Requirement R4 Automated Test Suite: Authentication & Role-Based Access Control (RBAC).

Covers ONLY the project's two authoritative roles:
- ADMIN
- ADMISSION_OFFICER

Verifies:
1. Successful login and server session creation for both roles.
2. Rejection of invalid credentials and non-existent accounts.
3. PBKDF2 password hashing and zero exposure of hashes/salts/plaintext passwords.
4. Service-layer RBAC enforcement on reads, writes, users, audit logs, and bed board.
5. Unauthenticated access rejection (AuthenticationRequiredError) and insufficient-role
   denial (AccessDeniedError) — without fake HTTP responses in this Streamlit app.
6. Prevention of self-role modification and st.session_state role/page tampering.
7. Direct UI view guard enforcement (AppTest) and restricted SQL table blocking.
"""
import secrets
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from db.database import init_db, get_sqlite_connection  # noqa: E402
from db.postgres import fetch_table_df, run_custom_query  # noqa: E402
from services.admission_service import (  # noqa: E402
    create_patient_admission,
    discharge_patient,
    get_active_admissions,
    get_all_admission_history,
    get_available_beds_for_department,
    transfer_patient,
)
from services.auth_service import (  # noqa: E402
    AccessDeniedError,
    AuthenticationRequiredError,
    ROLE_ADMIN,
    ROLE_ADMISSION_OFFICER,
    ROLE_DOCTOR,
    ROLE_NURSE,
    ROLE_OPERATIONS_MANAGER,
    VALID_ROLES,
    authenticate_user,
    change_user_password,
    clear_failed_login_attempts,
    create_new_user,
    delete_user,
    get_all_users,
    get_current_user,
    get_recent_audit_logs,
    has_permission,
    logout_user,
    require_permission,
    require_role,
    revoke_server_session,
    toggle_user_status,
    update_user_password,
    update_user_profile,
    validate_server_session,
)
from services.bed_board_service import get_bed_board_data  # noqa: E402
from ui.navigation import ADMISSION_REGISTER_PAGE  # noqa: E402


def _run_guarded_views_app():
    """AppTest helper invoking protected Streamlit view entrypoints directly."""
    import streamlit as st
    from ui.views.ai_insights import show_ai_insights
    from ui.views.dashboard import show_dashboard
    from ui.views.decision_log import show_decision_log
    from ui.views.demand_forecast import show_demand_forecast
    from ui.views.optimization import show_optimization
    from ui.views.postgres_explorer import show_historical_data_view
    from ui.views.resource_mgmt import show_resource_mgmt
    from ui.views.settings_view import show_settings_view
    from ui.views.simulator import show_simulator

    target = st.session_state.get("test_target_view", "dashboard")
    dispatch = {
        "dashboard": show_dashboard,
        "ai_insights": show_ai_insights,
        "decision_log": show_decision_log,
        "demand_forecast": show_demand_forecast,
        "optimization": show_optimization,
        "postgres_explorer": show_historical_data_view,
        "resource_mgmt": show_resource_mgmt,
        "settings": show_settings_view,
        "simulator": show_simulator,
    }
    dispatch[target]()


class TestR4AuthenticationAndRBAC(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        clear_failed_login_attempts("admin")
        clear_failed_login_attempts("admit_officer")
        self.created_tokens = []
        self.admin_user = authenticate_user("admin", "Admin@Vital2026!")
        self.officer_user = authenticate_user("admit_officer", "Admit@Vital2026!")
        self.assertIsNotNone(self.admin_user)
        self.assertIsNotNone(self.officer_user)
        self.created_tokens.extend(
            [self.admin_user["session_token"], self.officer_user["session_token"]]
        )

    def tearDown(self):
        for token in self.created_tokens:
            if token:
                revoke_server_session(token)

    def test_01_login_for_both_supported_roles_and_session_validation(self):
        """Both ADMIN and ADMISSION_OFFICER log in cleanly with valid signed server sessions."""
        self.assertEqual(self.admin_user["role"], ROLE_ADMIN)
        self.assertEqual(self.officer_user["role"], ROLE_ADMISSION_OFFICER)
        self.assertTrue(self.admin_user.get("session_token"))
        self.assertTrue(self.officer_user.get("session_token"))
        self.assertTrue(self.admin_user.get("_session_sig"))
        self.assertTrue(self.officer_user.get("_session_sig"))

        validated_admin = validate_server_session(self.admin_user["session_token"])
        validated_officer = validate_server_session(self.officer_user["session_token"])
        self.assertEqual(validated_admin["role"], ROLE_ADMIN)
        self.assertEqual(validated_officer["role"], ROLE_ADMISSION_OFFICER)

    def test_02_invalid_credentials_rejected(self):
        """Wrong passwords, blank inputs, and unknown accounts return None."""
        self.assertIsNone(authenticate_user("admin", "WrongPassword123!"))
        self.assertIsNone(authenticate_user("admit_officer", "WrongPassword123!"))
        self.assertIsNone(authenticate_user("unknown_nurse_role", "Admin@Vital2026!"))
        self.assertIsNone(authenticate_user("", ""))

    def test_03_passwords_never_stored_or_returned_in_plaintext(self):
        """Stored credentials use salted PBKDF2 hashes and user views omit hash/salt."""
        conn = get_sqlite_connection()
        rows = conn.execute(
            "SELECT username, password_hash, salt FROM users WHERE username IN ('admin', 'admit_officer')"
        ).fetchall()
        conn.close()
        self.assertEqual(len(rows), 2)
        for row in rows:
            self.assertNotIn("Admin@Vital2026!", row["password_hash"])
            self.assertNotIn("Admit@Vital2026!", row["password_hash"])
            self.assertTrue(row["salt"])
            self.assertGreaterEqual(len(row["password_hash"]), 64)

        for secret_field in ("password", "password_hash", "salt"):
            self.assertNotIn(secret_field, self.admin_user)
            self.assertNotIn(secret_field, self.officer_user)
        for listed in get_all_users(actor_user=self.admin_user):
            for secret_field in ("password", "password_hash", "salt"):
                self.assertNotIn(secret_field, listed)

    def test_04_admission_officer_denied_admin_services(self):
        """ADMISSION_OFFICER cannot invoke admin permissions, user management, or audit log APIs."""
        admin_only_perms = [
            "analytics.view",
            "forecasting.view",
            "forecasting.manage",
            "optimization.view",
            "optimization.manage",
            "simulator.view",
            "decisions.manage",
            "inventory.view",
            "users.manage",
            "audit.view",
        ]
        for perm in admin_only_perms:
            self.assertFalse(has_permission(self.officer_user, perm))
            with self.assertRaises(AccessDeniedError):
                require_permission(perm, self.officer_user)

        with self.assertRaises(AccessDeniedError):
            require_role([ROLE_ADMIN], self.officer_user)
        with self.assertRaises(AccessDeniedError):
            get_all_users(actor_user=self.officer_user)
        with self.assertRaises(AccessDeniedError):
            get_recent_audit_logs(limit=10, actor_user=self.officer_user)
        with self.assertRaises(AccessDeniedError):
            create_new_user(
                "r4_blocked_usr", "TestPass@2026!", "Blocked", ROLE_ADMISSION_OFFICER,
                actor_user=self.officer_user,
            )
        with self.assertRaises(AccessDeniedError):
            toggle_user_status("admit_officer", False, actor_user=self.officer_user)
        with self.assertRaises(AccessDeniedError):
            delete_user("admit_officer", actor_user=self.officer_user)
        with self.assertRaises(AccessDeniedError):
            update_user_password("admit_officer", "NewPass@2026!", actor_user=self.officer_user)
        with self.assertRaises(AccessDeniedError):
            update_user_profile("admit_officer", role=ROLE_ADMIN, actor_user=self.officer_user)

    def test_05_admin_can_access_audit_logs_and_required_fields(self):
        """ADMIN can read audit logs containing actor identity, role, timestamp, and action."""
        logs = get_recent_audit_logs(limit=25, actor_user=self.admin_user)
        self.assertGreater(len(logs), 0)
        sample = logs[0]
        for field in ("timestamp", "actor_username", "actor_role", "action", "target_id", "status"):
            self.assertIn(field, sample)

    def test_06_unauthenticated_access_rejected_across_services(self):
        """Calling protected auth, admission, and bed-board functions without auth raises AuthenticationRequiredError."""
        with self.assertRaises(AuthenticationRequiredError):
            require_permission("admissions.view", user=None)
        with self.assertRaises(AuthenticationRequiredError):
            require_role([ROLE_ADMIN, ROLE_ADMISSION_OFFICER], user=None)
        with self.assertRaises(AuthenticationRequiredError):
            get_all_users(actor_user=None)
        with self.assertRaises(AuthenticationRequiredError):
            get_recent_audit_logs(limit=10, actor_user=None)
        with self.assertRaises(AuthenticationRequiredError):
            get_active_admissions(actor_user=None)
        with self.assertRaises(AuthenticationRequiredError):
            get_all_admission_history(actor_user=None)
        with self.assertRaises(AuthenticationRequiredError):
            get_available_beds_for_department("Medicine", actor_user=None)
        with self.assertRaises(AuthenticationRequiredError):
            get_bed_board_data(actor_user=None)
        with self.assertRaises(AuthenticationRequiredError):
            create_patient_admission(
                patient_id="R4-UNAUTH-1",
                patient_name="Unauth Patient",
                department="Medicine",
                admission_type="Emergency",
                actor_user=None,
            )
        with self.assertRaises(AuthenticationRequiredError):
            discharge_patient("R4-UNAUTH-1", actor_user=None)
        with self.assertRaises(AuthenticationRequiredError):
            transfer_patient(
                "R4-UNAUTH-1",
                "Surgery",
                target_bed_number="SUR-B01",
                actor_user=None,
            )

    def test_07_forged_caller_dict_and_role_tampering_rejected(self):
        """Service calls reject forged tokens, DB role spoofing, cache tampering, and self-role escalation."""
        # Forged invalid session_token claiming ADMIN is rejected
        forged_admin = {"username": "admin", "role": ROLE_ADMIN, "session_token": "forged-token-123"}
        with self.assertRaises(AuthenticationRequiredError):
            require_permission("audit.view", forged_admin)
        with self.assertRaises(AuthenticationRequiredError):
            get_recent_audit_logs(actor_user=forged_admin)

        # Even without a session_token, claiming ADMIN for an ADMISSION_OFFICER DB account is rejected
        spoofed_officer_claim = {"username": "admit_officer", "role": ROLE_ADMIN}
        with self.assertRaises(AccessDeniedError):
            require_permission("audit.view", spoofed_officer_claim)

        # ADMISSION_OFFICER dict tampered in-memory to claim ADMIN role is rejected
        tampered_officer = dict(self.officer_user)
        tampered_officer["role"] = ROLE_ADMIN
        with self.assertRaises(AccessDeniedError):
            require_permission("audit.view", tampered_officer)

        # ADMIN cannot modify/demote their own active role
        with self.assertRaises(ValueError):
            update_user_profile(
                "admin",
                role=ROLE_ADMISSION_OFFICER,
                actor_user=self.admin_user,
            )

        # st.session_state spoofing scenarios handled by get_current_user()
        import streamlit as st

        fake_state = {
            "authenticated_user": {"username": "admin", "role": ROLE_ADMIN},
        }
        with patch.object(st, "session_state", fake_state):
            self.assertIsNone(get_current_user())
            self.assertNotIn("authenticated_user", fake_state)

        tampered_state = {
            "authenticated_user": {
                **self.officer_user,
                "role": ROLE_ADMIN,
            },
            "_last_session_check": 1e12,  # attempt to abuse cache check
        }
        with patch.object(st, "session_state", tampered_state):
            resolved = get_current_user()
            self.assertIsNotNone(resolved)
            # Server session truth overrides tampered session_state role immediately
            self.assertEqual(resolved["role"], ROLE_ADMISSION_OFFICER)

    def test_08_direct_ui_view_guards_block_unauthenticated_and_officer(self):
        """Calling protected view functions directly fails closed for None and ADMISSION_OFFICER."""
        protected_views = [
            "dashboard",
            "ai_insights",
            "decision_log",
            "demand_forecast",
            "optimization",
            "postgres_explorer",
            "resource_mgmt",
            "settings",
            "simulator",
        ]
        for view_key in protected_views:
            # Unauthenticated invocation
            at_anon = AppTest.from_function(_run_guarded_views_app, default_timeout=15)
            at_anon.session_state["test_target_view"] = view_key
            at_anon.run()
            self.assertFalse(at_anon.exception, msg=f"Anon view crashed on {view_key}")
            errors = [e.value for e in at_anon.error]
            self.assertTrue(
                any("Authentication required" in msg or "⛔" in msg for msg in errors),
                msg=f"Anon access was not denied in {view_key}: errors={errors}",
            )

            # ADMISSION_OFFICER direct invocation
            at_off = AppTest.from_function(_run_guarded_views_app, default_timeout=15)
            at_off.session_state["test_target_view"] = view_key
            at_off.session_state["authenticated_user"] = dict(self.officer_user)
            at_off.run()
            self.assertFalse(at_off.exception, msg=f"Officer view crashed on {view_key}")
            errors_off = [e.value for e in at_off.error]
            self.assertTrue(
                any("Access Denied" in msg or "⛔" in msg for msg in errors_off),
                msg=f"Officer access was not denied in {view_key}: errors={errors_off}",
            )

    def test_09_app_router_prevents_officer_from_forcing_admin_page(self):
        """Main app router keeps ADMISSION_OFFICER away from Admin pages even if current_page is modified."""
        at = AppTest.from_file(str(PROJECT_ROOT / "app.py"), default_timeout=20)
        at.session_state["authenticated_user"] = dict(self.officer_user)
        at.session_state["current_page"] = "Settings"
        at.run()
        self.assertFalse(at.exception)
        self.assertEqual(at.session_state["current_page"], ADMISSION_REGISTER_PAGE)

    def test_10_restricted_tables_blocked_in_postgres_explorer_sql(self):
        """Sensitive auth, admission, and audit tables cannot be queried via Explorer helpers."""
        restricted = (
            "users",
            "login_attempts",
            "active_sessions",
            "patient_admissions",
            "audit_logs",
        )
        for tbl in restricted:
            with self.assertRaises(ValueError):
                fetch_table_df(tbl)
            with self.assertRaises(ValueError):
                run_custom_query(f"SELECT * FROM {tbl} LIMIT 5")

        # Existing allowed telemetry tables remain queryable
        df = run_custom_query("SELECT department, total_capacity FROM department_resources LIMIT 3")
        self.assertFalse(df.empty)

    def test_11_audit_entries_created_without_patient_pii_or_secrets_and_protected(self):
        """Critical admission actions log non-PII audit entries only admins can view and SQL cannot mutate."""
        from services.admission_service import get_available_beds_for_department
        avail_bed = get_available_beds_for_department("Medicine", actor_user=self.officer_user)[0]
        res = create_patient_admission(
            patient_id="PAT-R4-PII-99",
            patient_name="Confidential Patient Name",
            department="Medicine",
            admission_type="Emergency",
            age=41,
            gender="Female",
            bed_number=avail_bed,
            actor_user=self.officer_user,
        )
        adm_id = res["admission_id"]
        try:
            logs = get_recent_audit_logs(limit=20, actor_user=self.admin_user)
            entry = next(
                (row for row in logs if row.get("action") == "admissions.create" and row.get("target_id") == adm_id),
                None,
            )
            self.assertIsNotNone(entry)
            self.assertEqual(entry["actor_username"], "admit_officer")
            self.assertEqual(entry["actor_role"], ROLE_ADMISSION_OFFICER)
            self.assertTrue(entry["timestamp"])
            # Audit entry must not expose patient name/MRN, passwords, or session tokens
            details = str(entry.get("details") or "")
            self.assertNotIn("Confidential Patient Name", details)
            self.assertNotIn("PAT-R4-PII-99", details)
            self.assertNotIn("Admin@Vital2026!", details)
            self.assertNotIn(self.officer_user["session_token"], details)

            # Ordinary user cannot view, update, or delete audit entries
            with self.assertRaises(AccessDeniedError):
                get_recent_audit_logs(limit=5, actor_user=self.officer_user)
            with self.assertRaises(ValueError):
                run_custom_query("DELETE FROM audit_logs")
            with self.assertRaises(ValueError):
                run_custom_query("UPDATE audit_logs SET details = 'tamper'")
        finally:
            discharge_patient(adm_id, actor_user=self.officer_user)
            conn = get_sqlite_connection()
            conn.execute("DELETE FROM patient_admissions WHERE admission_id = ?", (adm_id,))
            conn.commit()
            conn.close()

    def test_12_session_impersonation_and_logout_invalidation(self):
        """Session-state user impersonation is defeated and logout revokes server sessions."""
        import streamlit as st

        self.assertEqual(
            VALID_ROLES,
            {ROLE_ADMIN, ROLE_ADMISSION_OFFICER, ROLE_NURSE, ROLE_DOCTOR, ROLE_OPERATIONS_MANAGER},
        )

        # 1. Forged st.session_state claim without a valid server session_token is rejected
        forged_state = {
            "authenticated_user": {"username": "ghost_admin", "role": ROLE_ADMIN},
            "_last_token_validation_ts": 1e12,
        }
        with patch.object(st, "session_state", forged_state):
            self.assertIsNone(get_current_user())
            self.assertNotIn("authenticated_user", forged_state)
            with self.assertRaises(AuthenticationRequiredError):
                require_permission("audit.view", user=None)

        # 2. Tampering session_state username + role to impersonate ADMIN using officer token
        impersonated_state = {
            "authenticated_user": {
                **self.officer_user,
                "username": "admin",
                "role": ROLE_ADMIN,
            },
            "_last_token_validation_ts": 1e12,
        }
        with patch.object(st, "session_state", impersonated_state):
            resolved = get_current_user()
            self.assertIsNotNone(resolved)
            self.assertEqual(resolved["username"], "admit_officer")
            self.assertEqual(resolved["role"], ROLE_ADMISSION_OFFICER)

        logs_after_tamper = get_recent_audit_logs(limit=10, actor_user=self.admin_user)
        self.assertTrue(any(r.get("action") == "auth.session_tamper_detected" for r in logs_after_tamper))

        # 3. Logout clears Streamlit state, revokes token in active_sessions, and blocks reuse
        temp_session = authenticate_user("admit_officer", "Admit@Vital2026!")
        self.assertIsNotNone(temp_session)
        revoked_token = temp_session["session_token"]
        logout_state = {
            "authenticated_user": dict(temp_session),
            "_last_token_validation_ts": 1e12,
            "current_page": "Admission Workspace",
        }
        with patch.object(st, "session_state", logout_state):
            logout_user()
            self.assertNotIn("authenticated_user", logout_state)
            self.assertNotIn("_last_token_validation_ts", logout_state)

        self.assertIsNone(validate_server_session(revoked_token))
        with self.assertRaises(AuthenticationRequiredError):
            get_active_admissions(actor_user=temp_session)

        logs_after_logout = get_recent_audit_logs(limit=10, actor_user=self.admin_user)
        self.assertTrue(any(r.get("action") == "auth.logout" for r in logs_after_logout))

    def test_13_password_rotation_deactivation_and_read_param_validation(self):
        """Forced password change & deactivation revoke old tokens; invalid read params fail safely."""
        uname = f"r4_rot_{secrets.token_hex(4)}"
        create_new_user(
            username=uname,
            password="TempPass@2026!",
            role=ROLE_ADMISSION_OFFICER,
            full_name="Rotation Test Officer",
            department="Admissions",
            actor_user=self.admin_user,
            must_change_password=True,
        )
        try:
            first_login = authenticate_user(uname, "TempPass@2026!")
            self.assertIsNotNone(first_login)
            self.assertTrue(first_login["must_change_password"])
            old_token = first_login["session_token"]

            ok, msg = change_user_password(uname, "TempPass@2026!", "StrongNew@2026!")
            self.assertTrue(ok, msg)
            self.assertIsNone(validate_server_session(old_token))

            # Fresh re-authentication succeeds with valid non-revoked session
            second_login = authenticate_user(uname, "StrongNew@2026!")
            self.assertIsNotNone(second_login)
            self.assertFalse(second_login["must_change_password"])
            self.created_tokens.append(second_login["session_token"])

            # Deactivating user immediately revokes their active session
            toggle_user_status(uname, False, actor_user=self.admin_user)
            self.assertIsNone(validate_server_session(second_login["session_token"]))
        finally:
            conn = get_sqlite_connection()
            conn.execute("DELETE FROM users WHERE username = ?", (uname,))
            conn.commit()
            conn.close()

        # Invalid read query arguments fail cleanly with ValueError
        with self.assertRaises(ValueError):
            get_available_beds_for_department(12345, actor_user=self.officer_user)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            get_active_admissions(limit=0, actor_user=self.officer_user)
        with self.assertRaises(ValueError):
            get_all_admission_history(limit=5000, actor_user=self.officer_user)

    def test_14_nurse_doctor_admin_rbac_and_http_403_429_api(self):
        """NURSE, DOCTOR, and ADMIN authenticate and enforce per-role HTTP 403 / 401 / 429."""
        from fastapi.testclient import TestClient
        from services.rbac_api import app as rbac_app
        from services.auth_service import clear_rate_limit_events, check_and_consume_rate_limit

        nurse_uname = f"r4_nurse_{secrets.token_hex(4)}"
        doctor_uname = f"r4_doc_{secrets.token_hex(4)}"
        create_new_user(
            username=nurse_uname,
            password="NursePass@2026!",
            role=ROLE_NURSE,
            full_name="Test Nurse",
            department="ICU",
            actor_user=self.admin_user,
        )
        create_new_user(
            username=doctor_uname,
            password="DoctorPass@2026!",
            role=ROLE_DOCTOR,
            full_name="Test Doctor",
            department="Medicine",
            actor_user=self.admin_user,
        )
        client = TestClient(rbac_app)
        try:
            # 1. Unauthenticated request returns HTTP 401
            self.assertEqual(client.get("/api/beds").status_code, 401)

            # 2. Login as NURSE, DOCTOR; reuse admin session token
            nurse_login = client.post("/api/auth/login", json={"username": nurse_uname, "password": "NursePass@2026!"})
            doc_login = client.post("/api/auth/login", json={"username": doctor_uname, "password": "DoctorPass@2026!"})
            self.assertEqual(nurse_login.status_code, 200)
            self.assertEqual(doc_login.status_code, 200)

            nurse_hdr = {"Authorization": f"Bearer {nurse_login.json()['session_token']}"}
            doc_hdr = {"Authorization": f"Bearer {doc_login.json()['session_token']}"}
            admin_hdr = {"Authorization": f"Bearer {self.admin_user['session_token']}"}

            # 3. NURSE: allowed on /api/beds (200), forbidden (403) on discharge, forecasts, audit-logs, user creation
            self.assertEqual(client.get("/api/beds", headers=nurse_hdr).status_code, 200)
            self.assertEqual(
                client.post("/api/admissions/ADM-NONEXISTENT/discharge", json={"discharge_notes": "x"}, headers=nurse_hdr).status_code,
                403,
            )
            self.assertEqual(client.get("/api/forecasts", headers=nurse_hdr).status_code, 403)
            self.assertEqual(client.get("/api/audit-logs", headers=nurse_hdr).status_code, 403)
            self.assertEqual(
                client.post(
                    "/api/admin/users",
                    json={"username": "blocked_u", "password": "TestPass@2026!", "role": ROLE_NURSE, "full_name": "Blocked"},
                    headers=nurse_hdr,
                ).status_code,
                403,
            )

            # 4. DOCTOR: allowed on /api/beds and /api/forecasts (200), forbidden (403) on audit-logs & admin user mgmt
            self.assertEqual(client.get("/api/beds", headers=doc_hdr).status_code, 200)
            self.assertEqual(client.get("/api/forecasts", headers=doc_hdr).status_code, 200)
            self.assertEqual(client.get("/api/audit-logs", headers=doc_hdr).status_code, 403)
            self.assertEqual(
                client.post(
                    "/api/admin/users",
                    json={"username": "blocked_u2", "password": "TestPass@2026!", "role": ROLE_NURSE, "full_name": "Blocked"},
                    headers=doc_hdr,
                ).status_code,
                403,
            )

            # 5. ADMIN: allowed on /api/audit-logs (200)
            self.assertEqual(client.get("/api/audit-logs", headers=admin_hdr).status_code, 200)

            # 6. Rate-limit exceeded returns HTTP 429 with Retry-After header
            clear_rate_limit_events("admission_ops", nurse_uname)
            for _ in range(30):
                check_and_consume_rate_limit("admission_ops", nurse_uname, actor_role=ROLE_NURSE)
            rl_resp = client.post(
                "/api/admissions",
                json={"patient_id": "PAT-RL", "patient_name": "RL Patient", "department": "Medicine"},
                headers=nurse_hdr,
            )
            self.assertEqual(rl_resp.status_code, 429)
            self.assertIn("Retry-After", rl_resp.headers)
        finally:
            clear_rate_limit_events("admission_ops", nurse_uname)
            conn = get_sqlite_connection()
            conn.execute("DELETE FROM users WHERE username IN (?, ?)", (nurse_uname, doctor_uname))
            conn.commit()
            conn.close()


if __name__ == "__main__":
    unittest.main()
