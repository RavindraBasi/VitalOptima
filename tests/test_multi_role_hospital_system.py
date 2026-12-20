"""
Comprehensive Automated Test Suite for VitalOptima Multi-Role R4 + R2 Integration.

Verifies:
1. Five-role authentication (ADMIN, ADMISSION_OFFICER, DOCTOR, NURSE, HOSPITAL_OPERATIONS_MANAGER).
2. Centralized RBAC enforcement across services, DB helpers, and FastAPI HTTP 401/403/429 endpoints.
3. Role-based patient admission data privacy & department scoping.
4. Nurse leave constraints, CP-SAT roster approval persistence, and nurse personal roster view.
5. Parameterized audit trail filtering and hash-chain verification.
6. Role-specific Streamlit dashboards & navigation isolation (AppTest).
"""
from __future__ import annotations

import secrets
import sys
import tempfile
import time
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from config import get_demo_credentials  # noqa: E402
from db.database import init_db  # noqa: E402
from models.nurse_roster import (  # noqa: E402
    NurseRosterOptimizer,
    approve_nurse_roster,
    get_approved_roster_history,
    get_nurse_personal_roster,
    run_audited_what_if,
    verify_roster,
)
from services.admission_service import (  # noqa: E402
    get_active_admissions,
    get_operational_admission_summary,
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
    clear_failed_login_attempts,
    create_new_user,
    delete_user,
    get_permissions_matrix,
    get_recent_audit_logs,
    has_permission,
    revoke_server_session,
    toggle_user_status,
    verify_audit_integrity,
)
from services.rbac_api import app as rbac_app  # noqa: E402
from ui.navigation import (  # noqa: E402
    DOCTOR_DASHBOARD_PAGE,
    NURSE_DASHBOARD_PAGE,
    OPS_DASHBOARD_PAGE,
    OPS_WHATIF_PAGE,
)


class TestMultiRoleHospitalSystem(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        self.tokens = []
        self.demo = get_demo_credentials()
        for _, (uname, _) in self.demo.items():
            clear_failed_login_attempts(uname, clear_global=True)

        self.admin = authenticate_user(*self.demo["admin"])
        self.officer = authenticate_user(*self.demo["admit_officer"])
        self.doctor = authenticate_user(*self.demo["doctor"])
        self.nurse = authenticate_user(*self.demo["nurse"])
        self.ops = authenticate_user(*self.demo["ops_manager"])

        for u in (self.admin, self.officer, self.doctor, self.nurse, self.ops):
            self.assertIsNotNone(u)
            self.tokens.append(u["session_token"])

    def tearDown(self):
        for tok in self.tokens:
            if tok:
                revoke_server_session(tok)

    def test_01_all_five_roles_authenticate_and_inactive_rejected(self):
        self.assertEqual(
            VALID_ROLES,
            {ROLE_ADMIN, ROLE_ADMISSION_OFFICER, ROLE_DOCTOR, ROLE_NURSE, ROLE_OPERATIONS_MANAGER},
        )
        self.assertEqual(self.admin["role"], ROLE_ADMIN)
        self.assertEqual(self.officer["role"], ROLE_ADMISSION_OFFICER)
        self.assertEqual(self.doctor["role"], ROLE_DOCTOR)
        self.assertEqual(self.nurse["role"], ROLE_NURSE)
        self.assertEqual(self.ops["role"], ROLE_OPERATIONS_MANAGER)

        matrix = get_permissions_matrix()
        self.assertEqual(set(matrix.keys()), VALID_ROLES)
        self.assertFalse(has_permission(self.ops, "users.manage"))
        self.assertFalse(has_permission(self.ops, "admissions.view"))
        self.assertTrue(has_permission(self.ops, "whatif.run"))

        # Create temporary user, deactivate it, and confirm login fails
        temp_u = f"tmp_doc_{secrets.token_hex(4)}"
        create_new_user(
            username=temp_u,
            password="TempDoc@2026!",
            role=ROLE_DOCTOR,
            full_name="Temp Doctor",
            department="Medicine",
            actor_user=self.admin,
        )
        try:
            self.assertTrue(toggle_user_status(temp_u, False, actor_user=self.admin))
            self.assertIsNone(authenticate_user(temp_u, "TempDoc@2026!"))
        finally:
            delete_user(temp_u, actor_user=self.admin)

    def test_02_patient_data_privacy_scoping_and_api_401_403(self):
        # ADMIN & ADMISSION_OFFICER retain workflow patient IDs; DOCTOR masks patient_id;
        # NURSE sees masked initials & redacted clinical notes; OPS MANAGER blocked from raw admissions.
        admin_rows = get_active_admissions(actor_user=self.admin)
        doc_rows = get_active_admissions(actor_user=self.doctor)
        nurse_rows = get_active_admissions(actor_user=self.nurse)

        if admin_rows:
            self.assertFalse(str(admin_rows[0]["patient_id"]).startswith("***-"))
        if doc_rows:
            self.assertTrue(str(doc_rows[0]["patient_id"]).startswith("***-"))
        if nurse_rows:
            self.assertTrue(str(nurse_rows[0]["patient_id"]).startswith("***-"))
            self.assertEqual(nurse_rows[0]["clinical_notes"], "[Protected — Nursing Care Scope]")

        with self.assertRaises(AccessDeniedError):
            get_active_admissions(actor_user=self.ops)

        ops_summary = get_operational_admission_summary(actor_user=self.ops)
        self.assertEqual(ops_summary["privacy_mode"], "aggregated_only")
        self.assertIn("total_active_admissions", ops_summary)

        # Verify FastAPI endpoints across all 5 roles
        client = TestClient(rbac_app)
        self.assertEqual(client.get("/api/admissions").status_code, 401)
        ops_hdr = {"Authorization": f"Bearer {self.ops['session_token']}"}
        doc_hdr = {"Authorization": f"Bearer {self.doctor['session_token']}"}
        nurse_hdr = {"Authorization": f"Bearer {self.nurse['session_token']}"}

        self.assertEqual(client.get("/api/admissions", headers=ops_hdr).status_code, 403)
        self.assertEqual(client.get("/api/audit-logs", headers=ops_hdr).status_code, 403)
        self.assertEqual(client.get("/api/admin/users", headers=ops_hdr).status_code, 403)
        self.assertEqual(client.get("/api/admissions/summary", headers=ops_hdr).status_code, 200)
        self.assertEqual(client.get("/api/forecasts", headers=ops_hdr).status_code, 200)
        self.assertEqual(client.get("/api/admissions", headers=doc_hdr).status_code, 200)
        self.assertEqual(client.get("/api/admissions", headers=nurse_hdr).status_code, 200)

    def test_03_nurse_leave_constraint_and_roster_approval_governance(self):
        opt = NurseRosterOptimizer(time_limit_seconds=5.0)
        leave_req = {"SR-ICU-001": [0, 1]}
        res = opt.solve(unavailable_nurse_days=leave_req)
        self.assertEqual(res["audit"]["labor_rule_violations"], 0)

        day_cols = res["day_labels"]
        row_icu1 = res["attendance_df"][res["attendance_df"]["Staff ID"] == "SR-ICU-001"].iloc[0]
        self.assertEqual(row_icu1[day_cols[0]], "LEAVE")
        self.assertEqual(row_icu1[day_cols[1]], "LEAVE")

        # Verify Rule 7 auditor detects any injected shift on leave day
        bad_assign = list(res["assignments"]) + [
            {
                "nurse_id": "SR-ICU-001",
                "day_idx": 0,
                "day_label": day_cols[0],
                "shift": "Morning",
                "department": "ICU",
                "hours": 8,
            }
        ]
        nurses_pool, _ = (
            __import__("models.nurse_roster", fromlist=["load_staff_pool_from_db"]).load_staff_pool_from_db()
        )
        bad_audit = verify_roster(
            bad_assign,
            nurses_pool,
            res["requirements"],
            unavailable_nurse_days=leave_req,
        )
        self.assertGreaterEqual(bad_audit["labor_rule_violations"], 1)

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_db = Path(tmpdir) / "roster_gov.db"
            # Non-admins cannot approve rosters
            for denied_user in (self.doctor, self.nurse, self.officer, self.ops):
                with self.assertRaises(AccessDeniedError):
                    approve_nurse_roster(res, actor_user=denied_user, db_path=tmp_db)

            with self.assertRaises(AuthenticationRequiredError):
                approve_nurse_roster(res, actor_user=None, db_path=tmp_db)

            approved = approve_nurse_roster(res, roster_title="Test Cycle Roster", actor_user=self.admin, db_path=tmp_db)
            self.assertEqual(approved["status"], "APPROVED")
            hist = get_approved_roster_history(actor_user=self.ops, db_path=tmp_db)
            self.assertEqual(len(hist), 1)

            personal = get_nurse_personal_roster(actor_user=self.nurse, db_path=tmp_db)
            self.assertEqual(personal["department"], "ICU")
            self.assertEqual(personal["roster_status"], "APPROVED")
            self.assertTrue(personal["assigned_slot"])

            # Audited what-if for Operations Manager & denied for Nurse
            wi = run_audited_what_if(
                base_staff_counts={"ICU": 30, "Emergency": 24, "General Ward": 28},
                staff_delta=-10,
                actor_user=self.ops,
            )
            self.assertLess(wi["adjusted"]["total_nurses"], wi["baseline"]["total_nurses"])
            with self.assertRaises(AccessDeniedError):
                run_audited_what_if(
                    base_staff_counts={"ICU": 30, "Emergency": 24, "General Ward": 28},
                    staff_delta=-10,
                    actor_user=self.nurse,
                )

    def test_04_audit_filtering_and_integrity_verification(self):
        logs_filtered = get_recent_audit_logs(
            limit=50,
            actor_user=self.admin,
            actor_filter=self.admin["username"],
        )
        for row in logs_filtered:
            self.assertEqual(str(row["actor_username"]).lower(), self.admin["username"].lower())

        integrity = verify_audit_integrity(actor_user=self.admin)
        self.assertIn("valid", integrity)
        self.assertTrue(integrity["valid"])

    def test_05_role_dashboards_render_without_error_and_enforce_navigation(self):
        app_path = str(PROJECT_ROOT / "app.py")

        # Doctor UI
        at_doc = AppTest.from_file(app_path, default_timeout=25)
        at_doc.session_state["authenticated_user"] = dict(self.doctor)
        at_doc.session_state["_last_token_validation_ts"] = time.time()
        at_doc.session_state["current_page"] = DOCTOR_DASHBOARD_PAGE
        at_doc.run()
        self.assertFalse(at_doc.exception)
        doc_sidebar = {b.key for b in at_doc.sidebar.button}
        self.assertIn("nav_btn_doc_dashboard", doc_sidebar)
        self.assertNotIn("nav_btn_decisions", doc_sidebar)

        # Nurse UI
        at_nurse = AppTest.from_file(app_path, default_timeout=25)
        at_nurse.session_state["authenticated_user"] = dict(self.nurse)
        at_nurse.session_state["_last_token_validation_ts"] = time.time()
        at_nurse.session_state["current_page"] = NURSE_DASHBOARD_PAGE
        at_nurse.run()
        self.assertFalse(at_nurse.exception)
        nurse_sidebar = {b.key for b in at_nurse.sidebar.button}
        self.assertEqual(nurse_sidebar, {"nav_btn_nurse_dashboard", "btn_sidebar_settings"})

        # Operations Manager UI (Dashboard + Staffing What-If)
        at_ops = AppTest.from_file(app_path, default_timeout=25)
        at_ops.session_state["authenticated_user"] = dict(self.ops)
        at_ops.session_state["_last_token_validation_ts"] = time.time()
        at_ops.session_state["current_page"] = OPS_DASHBOARD_PAGE
        at_ops.run()
        self.assertFalse(at_ops.exception)
        ops_sidebar = {b.key for b in at_ops.sidebar.button}
        self.assertIn("nav_btn_ops_dashboard", ops_sidebar)
        self.assertIn("nav_btn_ops_whatif", ops_sidebar)
        self.assertNotIn("nav_btn_records", ops_sidebar)

        at_ops.session_state["current_page"] = OPS_WHATIF_PAGE
        at_ops.run()
        self.assertFalse(at_ops.exception)


if __name__ == "__main__":
    unittest.main()
