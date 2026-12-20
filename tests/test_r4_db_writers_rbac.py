"""
VitalOptima Requirement R4 Priority 1 Tests: Backend RBAC for Operational DB Writers.

Enforces authorization inside:
- db/database.py: log_decision(), get_decision_logs(), save_scenario(), get_scenarios()
- db/postgres.py: log_decision_pg(), save_scenario_pg(), get_scenarios_pg()
- models/simulator.py: ScenarioSimulator.save_and_log_simulation()

Strictly preserves ONLY the two project roles:
- ADMIN
- ADMISSION_OFFICER
"""
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from db.database import (  # noqa: E402
    get_decision_logs,
    get_scenarios,
    get_sqlite_connection,
    init_db,
    log_decision,
    save_scenario,
)
from db.postgres import get_scenarios_pg, log_decision_pg, save_scenario_pg  # noqa: E402
from models.simulator import ScenarioSimulator  # noqa: E402
from services.admission_service import (  # noqa: E402
    create_patient_admission,
    discharge_patient,
    get_active_admissions,
)
from services.auth_service import (  # noqa: E402
    AccessDeniedError,
    AuthenticationRequiredError,
    ROLE_ADMIN,
    ROLE_ADMISSION_OFFICER,
    authenticate_user,
    clear_failed_login_attempts,
    revoke_server_session,
)


class TestR4DatabaseWritersRBAC(unittest.TestCase):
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

    def tearDown(self):
        for user in (self.admin_user, self.officer_user):
            if user and user.get("session_token"):
                revoke_server_session(user["session_token"])
        conn = get_sqlite_connection()
        conn.execute("DELETE FROM decision_log WHERE category LIKE 'R4P1-%'")
        conn.execute("DELETE FROM scenarios WHERE name LIKE 'R4P1-%'")
        conn.execute("DELETE FROM patient_admissions WHERE patient_id LIKE 'PAT-R4P1-%'")
        conn.commit()
        conn.close()

    def _counts(self) -> tuple[int, int]:
        conn = get_sqlite_connection()
        dec_cnt = conn.execute("SELECT COUNT(*) FROM decision_log").fetchone()[0]
        scen_cnt = conn.execute("SELECT COUNT(*) FROM scenarios").fetchone()[0]
        conn.close()
        return int(dec_cnt), int(scen_cnt)

    def test_01_admin_permitted_operations_and_simulator_flow(self):
        """ADMIN can read/write decision_log, scenarios, and commit simulator reviews."""
        before_dec, before_scen = self._counts()

        log_decision(
            category="R4P1-Decision",
            recommendation="Approve 2 float nurses",
            decision="Accepted",
            modified_details="Approved for evening peak",
            administrator="ignored-fallback-check",
            rationale="Capacity safeguard",
            actor_user=self.admin_user,
        )
        logs = get_decision_logs(actor_user=self.admin_user)
        self.assertGreaterEqual(len(logs), before_dec + 1)
        self.assertEqual(logs[0]["category"], "R4P1-Decision")

        saved_ok = save_scenario(
            name="R4P1-Scenario-Alpha",
            surge_pct=25.0,
            icu_reduction=2,
            staff_loss=10.0,
            results_json='{"status":"ok"}',
            actor_user=self.admin_user,
        )
        self.assertTrue(saved_ok)
        scenarios = get_scenarios(limit=10, actor_user=self.admin_user)
        self.assertGreaterEqual(len(scenarios), 1)
        self.assertEqual(scenarios[0]["name"], "R4P1-Scenario-Alpha")

        sim = ScenarioSimulator()
        sim_res = sim.run_simulation(surge_pct=20, icu_loss_beds=1, staff_shortage_pct=5)
        sim_res["scenario_name"] = "R4P1-SimCommit"
        self.assertTrue(
            sim.save_and_log_simulation(
                sim_res,
                decision="Accepted",
                administrator=self.admin_user["full_name"],
                rationale="R4P1 simulator test",
                actor_user=self.admin_user,
            )
        )
        after_dec, after_scen = self._counts()
        self.assertEqual(after_dec, before_dec + 2)
        self.assertEqual(after_scen, before_scen + 2)

    def test_02_admission_officer_denied_admin_db_ops_but_keeps_admission_access(self):
        """ADMISSION_OFFICER is denied decision/scenario DB ops while keeping admission workflow."""
        self.assertEqual(self.officer_user["role"], ROLE_ADMISSION_OFFICER)
        before_dec, before_scen = self._counts()
        sim = ScenarioSimulator()
        sim_res = sim.run_simulation(surge_pct=15, icu_loss_beds=0, staff_shortage_pct=5)

        with self.assertRaises(AccessDeniedError):
            log_decision("R4P1-Deny", "Rec", "Accepted", actor_user=self.officer_user)
        with self.assertRaises(AccessDeniedError):
            get_decision_logs(actor_user=self.officer_user)
        with self.assertRaises(AccessDeniedError):
            save_scenario("R4P1-Deny-Scen", 10, 0, 5, actor_user=self.officer_user)
        with self.assertRaises(AccessDeniedError):
            get_scenarios(limit=5, actor_user=self.officer_user)
        with self.assertRaises(AccessDeniedError):
            sim.save_and_log_simulation(sim_res, actor_user=self.officer_user)
        with self.assertRaises(AccessDeniedError):
            log_decision_pg("R4P1-DenyPG", "Rec", "Accepted", actor_user=self.officer_user)
        with self.assertRaises(AccessDeniedError):
            save_scenario_pg("R4P1-DenyPG", 10.0, 0, 5.0, actor_user=self.officer_user)
        with self.assertRaises(AccessDeniedError):
            get_scenarios_pg(limit=5, actor_user=self.officer_user)

        after_dec, after_scen = self._counts()
        self.assertEqual((after_dec, after_scen), (before_dec, before_scen))

        # Permitted admission operations for ADMISSION_OFFICER still succeed
        from services.admission_service import get_available_beds_for_department
        avail_bed = get_available_beds_for_department("Medicine", actor_user=self.officer_user)[0]
        adm = create_patient_admission(
            patient_id="PAT-R4P1-01",
            patient_name="Permitted Patient",
            department="Medicine",
            admission_type="Emergency",
            age=44,
            gender="Male",
            bed_number=avail_bed,
            actor_user=self.officer_user,
        )
        self.assertTrue(adm["success"])
        active = get_active_admissions(actor_user=self.officer_user)
        self.assertTrue(any(r["admission_id"] == adm["admission_id"] for r in active))
        dis = discharge_patient(adm["admission_id"], actor_user=self.officer_user)
        self.assertTrue(dis["success"])

    def test_03_unauthenticated_and_forged_actors_rejected(self):
        """Missing, forged-token, unregistered, or UI-spoofed actors are rejected cleanly."""
        before_dec, before_scen = self._counts()
        sim = ScenarioSimulator()
        sim_res = sim.run_simulation(surge_pct=10, icu_loss_beds=0, staff_shortage_pct=0)

        # Unauthenticated (None)
        with self.assertRaises(AuthenticationRequiredError):
            log_decision("R4P1-Anon", "Rec", "Accepted", actor_user=None)
        with self.assertRaises(AuthenticationRequiredError):
            get_decision_logs(actor_user=None)
        with self.assertRaises(AuthenticationRequiredError):
            save_scenario("R4P1-Anon-Scen", 10, 0, 5, actor_user=None)
        with self.assertRaises(AuthenticationRequiredError):
            get_scenarios(limit=5, actor_user=None)
        with self.assertRaises(AuthenticationRequiredError):
            sim.save_and_log_simulation(sim_res, actor_user=None)
        with self.assertRaises(AuthenticationRequiredError):
            log_decision_pg("R4P1-AnonPG", "Rec", "Accepted", actor_user=None)
        with self.assertRaises(AuthenticationRequiredError):
            save_scenario_pg("R4P1-AnonPG", 10.0, 0, 5.0, actor_user=None)
        with self.assertRaises(AuthenticationRequiredError):
            get_scenarios_pg(limit=5, actor_user=None)

        # Forged session token claiming ADMIN
        forged_token_actor = {"username": "admin", "role": ROLE_ADMIN, "session_token": "forged-tok"}
        with self.assertRaises(AuthenticationRequiredError):
            log_decision("R4P1-BadTok", "Rec", "Accepted", actor_user=forged_token_actor)
        with self.assertRaises(AuthenticationRequiredError):
            save_scenario("R4P1-BadTok", 10, 0, 5, actor_user=forged_token_actor)

        # Forged unregistered actor claiming ADMIN without server session
        ghost_actor = {"username": "forged_ghost_admin", "role": ROLE_ADMIN}
        with self.assertRaises(AuthenticationRequiredError):
            log_decision("R4P1-Ghost", "Rec", "Accepted", actor_user=ghost_actor)
        with self.assertRaises(AuthenticationRequiredError):
            get_scenarios(limit=5, actor_user=ghost_actor)

        # Officer spoofing role='ADMIN' + UI administrator label
        spoofed_officer = {"username": "admit_officer", "role": ROLE_ADMIN}
        with self.assertRaises(AccessDeniedError):
            log_decision(
                "R4P1-Spoof", "Rec", "Accepted", administrator="Admin (AD)", actor_user=spoofed_officer
            )
        with self.assertRaises(AccessDeniedError):
            log_decision(
                "R4P1-UISpoof", "Rec", "Accepted", administrator="Admin (AD)", actor_user=self.officer_user
            )

        # Invalid role value
        with self.assertRaises((AuthenticationRequiredError, AccessDeniedError)):
            save_scenario("R4P1-BadRole", 10, 0, 5, actor_user={"username": "admit_officer", "role": "NURSE"})

        # Bad input values for ADMIN fail safely
        with self.assertRaises(ValueError):
            get_scenarios(limit=0, actor_user=self.admin_user)
        with self.assertRaises(ValueError):
            save_scenario("", 10, 0, 5, actor_user=self.admin_user)
        with self.assertRaises(ValueError):
            log_decision("R4P1-Bad", "", "Accepted", actor_user=self.admin_user)

        after_dec, after_scen = self._counts()
        self.assertEqual((after_dec, after_scen), (before_dec, before_scen))

    def test_04_existing_admin_ui_pages_render_without_regression(self):
        """Dashboard, Decision Log, Optimization, and Simulator pages and actions work for ADMIN."""
        for page_name in ("Dashboard", "Decision Log", "What-if Simulator"):
            at = AppTest.from_file(str(PROJECT_ROOT / "app.py"), default_timeout=25)
            at.session_state["authenticated_user"] = dict(self.admin_user)
            at.session_state["_last_token_validation_ts"] = time.time()
            at.session_state["current_page"] = page_name
            at.run()
            self.assertFalse(at.exception, msg=f"Page '{page_name}' raised exception: {at.exception}")
            self.assertEqual(at.session_state["current_page"], page_name)

        # Verify Dashboard button-click calling log_decision(..., actor_user=u)
        at_dash = AppTest.from_file(str(PROJECT_ROOT / "app.py"), default_timeout=25)
        at_dash.session_state["authenticated_user"] = dict(self.admin_user)
        at_dash.session_state["_last_token_validation_ts"] = time.time()
        at_dash.session_state["current_page"] = "Dashboard"
        at_dash.run()
        before_dec, _ = self._counts()
        at_dash.button(key="btn_rec_act_ack").click().run()
        self.assertFalse(at_dash.exception)
        after_dec, _ = self._counts()
        self.assertGreaterEqual(after_dec, before_dec + 1)

        # Verify Optimization MILP recommendations + Accept decision button (stub heavy CP-SAT tab)
        with patch("ui.views.r2_rostering_panel.render_r2_rostering_panel"):
            at_opt = AppTest.from_file(str(PROJECT_ROOT / "app.py"), default_timeout=60)
            at_opt.session_state["authenticated_user"] = dict(self.admin_user)
            at_opt.session_state["_last_token_validation_ts"] = time.time()
            at_opt.session_state["current_page"] = "Optimization"
            at_opt.run()
            self.assertFalse(at_opt.exception, msg=f"Optimization page raised: {at_opt.exception}")
            accept_btns = [b for b in at_opt.button if "Accept" in b.label]
            self.assertGreater(len(accept_btns), 0)
            accept_btns[0].click()
            at_opt.run()
            self.assertFalse(at_opt.exception)


if __name__ == "__main__":
    unittest.main()
