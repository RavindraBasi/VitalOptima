"""
VitalOptima Admission Officer UI Alignment & Settings Tests
Verifies:
1. ADMISSION_OFFICER sidebar shows the 3 SVG-mapped options matching Admin styling plus bottom-left Settings.
2. Register, Roster, and Bed Capacity pages render cleanly with compact KPIs, Plotly charts, and resolved 'Beds' unit labels.
3. Officer Settings supports language switching, audio preferences, telemetry refresh, and Sign Out without exposing Admin controls.
4. ADMIN experience and RBAC restrictions remain completely unchanged.
"""
import sys
import time
import unittest
from pathlib import Path

from streamlit.testing.v1 import AppTest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from db.database import init_db  # noqa: E402
from localization import set_current_language  # noqa: E402
from services.auth_service import (  # noqa: E402
    authenticate_user,
    clear_failed_login_attempts,
    revoke_server_session,
)
from ui.navigation import (  # noqa: E402
    ADMISSION_MATRIX_PAGE,
    ADMISSION_REGISTER_PAGE,
    ADMISSION_ROSTER_PAGE,
    ADMISSION_SETTINGS_PAGE,
)

APP_PATH = str(PROJECT_ROOT / "app.py")


class TestAdmissionOfficerUIAlignment(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        init_db()

    def setUp(self):
        clear_failed_login_attempts("admin", clear_global=True)
        clear_failed_login_attempts("admit_officer", clear_global=True)
        self.tokens = []
        self.officer = authenticate_user("admit_officer", "Admit@Vital2026!")
        self.admin = authenticate_user("admin", "Admin@Vital2026!")
        self.assertIsNotNone(self.officer)
        self.assertIsNotNone(self.admin)
        self.tokens.extend([self.officer["session_token"], self.admin["session_token"]])

    def tearDown(self):
        for tok in self.tokens:
            if tok:
                revoke_server_session(tok)
        set_current_language("en", persist=True)

    def _run_app_as(self, user_dict: dict, page: str) -> AppTest:
        at = AppTest.from_file(APP_PATH, default_timeout=25)
        at.session_state["authenticated_user"] = dict(user_dict)
        at.session_state["_last_token_validation_ts"] = time.time()
        at.session_state["current_page"] = page
        at.run()
        return at

    def test_01_officer_sidebar_and_register_ui_match_admin_style(self):
        """Officer sidebar renders the 3 SVG-mapped buttons + bottom Settings, and Register renders clean KPIs + chart."""
        at = self._run_app_as(self.officer, ADMISSION_REGISTER_PAGE)
        self.assertFalse(at.exception)

        sidebar_keys = {b.key for b in at.sidebar.button}
        self.assertIn("nav_btn_adm_register", sidebar_keys)
        self.assertIn("nav_btn_adm_roster", sidebar_keys)
        self.assertIn("nav_btn_adm_matrix", sidebar_keys)
        self.assertIn("btn_sidebar_settings", sidebar_keys)

        # Ensure raw 'beds_unit' key bug is resolved and clumsy prose wall / shift / notification bell are absent
        rendered_text = "\n".join([m.value for m in at.markdown] + [h.body for h in at.get("html")])
        self.assertNotIn("beds_unit", rendered_text)
        self.assertNotIn("Concurrency & Integrity Protections Active", rendered_text)
        self.assertNotIn("Shift", rendered_text)
        self.assertNotIn("btn_top_nav_notifications", {b.key for b in at.button})
        self.assertIn("Admission Control Center", rendered_text)
        self.assertGreaterEqual(len(at.get("plotly_chart")), 1)

    def test_02_officer_roster_and_capacity_matrix_render_cleanly(self):
        """Roster and Bed Capacity sidebar pages render cleanly with visualizations."""
        at_roster = self._run_app_as(self.officer, ADMISSION_ROSTER_PAGE)
        self.assertFalse(at_roster.exception)
        self.assertIn("Active Inpatient Roster", "\n".join(m.value for m in at_roster.markdown))

        at_matrix = self._run_app_as(self.officer, ADMISSION_MATRIX_PAGE)
        self.assertFalse(at_matrix.exception)
        self.assertGreaterEqual(len(at_matrix.get("plotly_chart")), 1)
        self.assertGreaterEqual(len(at_matrix.dataframe), 1)

    def test_03_officer_settings_language_and_signout(self):
        """Clicking bottom-left Settings opens clean Officer Preferences with Language change and Sign Out (no audio/notification bell)."""
        at = self._run_app_as(self.officer, ADMISSION_REGISTER_PAGE)
        self.assertFalse(at.exception)

        at.sidebar.button(key="btn_sidebar_settings").click().run()
        self.assertFalse(at.exception)
        self.assertEqual(at.session_state["current_page"], ADMISSION_SETTINGS_PAGE)

        btn_keys = {b.key for b in at.button}
        self.assertIn("btn_officer_save_language", btn_keys)
        self.assertIn("btn_officer_back_adm", btn_keys)
        self.assertIn("btn_officer_refresh_cache", btn_keys)
        self.assertIn("btn_officer_settings_signout", btn_keys)

        # Must NOT show top-nav notification bell, Audio Preferences, or sub-matter clutter
        self.assertNotIn("btn_top_nav_notifications", btn_keys)
        self.assertNotIn("btn_officer_save_audio", btn_keys)
        settings_text = "\n".join([m.value for m in at.markdown] + [h.body for h in at.get("html")])
        self.assertNotIn("Notification & Audio Preferences", settings_text)
        self.assertNotIn("Configure your personal workspace language", settings_text)
        self.assertNotIn("Select your preferred display language", settings_text)
        self.assertNotIn("Shift", settings_text)

        # Must NOT expose Admin-only user management or audit trail controls
        self.assertNotIn("btn_submit_new_user", btn_keys)
        self.assertNotIn("btn_verify_audit_integrity", btn_keys)

        # Change language to Hindi and verify translation applied cleanly
        at.radio(key="officer_settings_language_radio").set_value("hi")
        at.button(key="btn_officer_save_language").click().run()
        self.assertFalse(at.exception)
        self.assertEqual(at.session_state["language"], "hi")

        # Sign out works cleanly from Officer Settings
        at.button(key="btn_officer_settings_signout").click().run()
        self.assertFalse(at.exception)
        self.assertNotIn("authenticated_user", at.session_state)

    def test_04_admin_navigation_and_dashboard_unchanged(self):
        """Admin sidebar, Dashboard, and Admin Settings remain untouched."""
        at_admin = self._run_app_as(self.admin, "Dashboard")
        self.assertFalse(at_admin.exception)
        sidebar_keys = {b.key for b in at_admin.sidebar.button}
        self.assertIn("nav_btn_dashboard", sidebar_keys)
        self.assertIn("btn_sidebar_settings", sidebar_keys)
        self.assertNotIn("nav_btn_adm_register", sidebar_keys)
        # Admin top bar retains notification bell and shift indicator
        self.assertIn("btn_top_nav_notifications", {b.key for b in at_admin.button})
        admin_text = "\n".join([m.value for m in at_admin.markdown] + [h.body for h in at_admin.get("html")])
        self.assertIn("Shift", admin_text)

        at_admin.sidebar.button(key="btn_sidebar_settings").click().run()
        self.assertFalse(at_admin.exception)
        self.assertEqual(at_admin.session_state["current_page"], "Settings")


if __name__ == "__main__":
    unittest.main()
