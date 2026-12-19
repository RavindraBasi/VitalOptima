import importlib
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


class TestR1SurgeAndBedValidation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import config

        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.db_path = Path(cls.temp_dir.name) / "r1_test.db"
        cls.config_path_patch = patch.object(config, "DB_PATH", cls.db_path)
        cls.config_path_patch.start()
        cls.database = importlib.import_module("db.database")
        cls.admissions = importlib.import_module("services.admission_service")
        cls.surge = importlib.import_module("services.surge_service")
        cls.bed_board = importlib.import_module("services.bed_board_service")
        cls._orig_db_paths = (
            cls.database.DB_PATH,
            cls.admissions.DB_PATH,
            cls.surge.DB_PATH,
            cls.bed_board.DB_PATH,
        )
        cls.database.DB_PATH = cls.db_path
        cls.admissions.DB_PATH = cls.db_path
        cls.surge.DB_PATH = cls.db_path
        cls.bed_board.DB_PATH = cls.db_path
        cls.database.init_db()
        cls.admin = {"username": "r1-admin", "role": "ADMIN"}

    @classmethod
    def tearDownClass(cls):
        orig_db, orig_adm, orig_surge, orig_bed = cls._orig_db_paths
        cls.database.DB_PATH = orig_db
        cls.admissions.DB_PATH = orig_adm
        cls.surge.DB_PATH = orig_surge
        cls.bed_board.DB_PATH = orig_bed
        cls.config_path_patch.stop()
        cls.temp_dir.cleanup()

    def setUp(self):
        self.database.init_db()
        conn = self.admissions.get_sqlite_conn()
        cursor = conn.cursor()
        cursor.execute("DELETE FROM patient_admissions WHERE patient_id LIKE 'R1-%'")
        cursor.execute("DELETE FROM bed_status")
        cursor.execute("DELETE FROM surge_events")
        cursor.execute("""
            UPDATE surge_current_state
            SET is_active = 0, surge_type = '', surge_level_pct = 0,
                affected_departments_json = '[]',
                capacity_reductions_json = '{}', reason = '',
                playbook_action = '', activated_at = NULL,
                deactivated_at = NULL, updated_by = 'test'
            WHERE id = 1
        """)
        cursor.execute("""
            UPDATE department_resources
            SET total_capacity = 30, unavailable_capacity = 1,
                occupied_capacity = 0, available_capacity = 29
            WHERE department = 'Medicine'
        """)
        conn.commit()
        conn.close()

    def _register_bed(self, bed_number, department, status="Available"):
        conn = self.admissions.get_sqlite_conn()
        conn.execute("""
            INSERT INTO bed_status (
                bed_number, department, status, updated_at, updated_by
            ) VALUES (?, ?, ?, '2026-12-19 00:00:00', 'test')
        """, (bed_number, department, status))
        conn.commit()
        conn.close()

    def _admit(self, patient_id, department, bed_number):
        return self.admissions.create_patient_admission(
            patient_id=patient_id,
            patient_name="R1 Test Patient",
            department=department,
            admission_type="Emergency",
            bed_number=bed_number,
            actor_user=self.admin,
        )

    def test_admission_rejects_wrong_department_and_keeps_resources_unchanged(self):
        conn = self.admissions.get_sqlite_conn()
        before = conn.execute("""
            SELECT occupied_capacity, available_capacity
            FROM department_resources WHERE department = 'Medicine'
        """).fetchone()
        conn.close()

        with self.assertRaisesRegex(ValueError, "belongs to"):
            self._admit("R1-WRONG-DEPT", "Medicine", "SUR-B01")

        conn = self.admissions.get_sqlite_conn()
        after = conn.execute("""
            SELECT occupied_capacity, available_capacity
            FROM department_resources WHERE department = 'Medicine'
        """).fetchone()
        count = conn.execute("""
            SELECT COUNT(*) FROM patient_admissions
            WHERE patient_id = 'R1-WRONG-DEPT'
        """).fetchone()[0]
        conn.close()
        self.assertEqual(tuple(before), tuple(after))
        self.assertEqual(count, 0)

    def test_unknown_department_bed_is_rejected_and_status_must_be_available(self):
        with self.assertRaisesRegex(ValueError, "not in the inventory"):
            self._admit("R1-UNKNOWN-BED", "Medicine", "XYZ-CUSTOM-1")

        for status in ("Maintenance", "EVS Cleaning", "Blocked"):
            bed = f"MED-CUSTOM-{status.replace(' ', '').upper()}"
            self._register_bed(bed, "Medicine", status)
            with self.assertRaisesRegex(ValueError, "unavailable"):
                self._admit(f"R1-{status.replace(' ', '')}", "Medicine", bed)

    def test_valid_admission_updates_bed_board_and_failed_update_rolls_back(self):
        result = self._admit("R1-VALID", "Medicine", "MED-B01")
        board = self.bed_board.get_bed_board_data(actor_user=self.admin)
        bed = next(item for item in board if item["bed_number"] == "MED-B01")
        self.assertEqual(result["bed_number"], "MED-B01")
        self.assertEqual(bed["status"], "Occupied")
        self.assertEqual(bed["patient_id"], "R1-VALID")

        conn = self.admissions.get_sqlite_conn()
        before = conn.execute("""
            SELECT occupied_capacity, available_capacity
            FROM department_resources WHERE department = 'Medicine'
        """).fetchone()
        conn.execute("""
            CREATE TRIGGER reject_test_resource_update
            BEFORE UPDATE OF available_capacity ON department_resources
            WHEN NEW.department = 'Medicine'
            BEGIN SELECT RAISE(ABORT, 'test resource failure'); END
        """)
        conn.commit()
        conn.close()

        with self.assertRaisesRegex(Exception, "test resource failure"):
            self._admit("R1-ROLLBACK", "Medicine", "MED-B02")

        conn = self.admissions.get_sqlite_conn()
        after = conn.execute("""
            SELECT occupied_capacity, available_capacity
            FROM department_resources WHERE department = 'Medicine'
        """).fetchone()
        count = conn.execute("""
            SELECT COUNT(*) FROM patient_admissions
            WHERE patient_id = 'R1-ROLLBACK'
        """).fetchone()[0]
        conn.execute("DROP TRIGGER reject_test_resource_update")
        conn.commit()
        conn.close()
        self.assertEqual(tuple(before), tuple(after))
        self.assertEqual(count, 0)

    def test_surge_activation_optimizer_capacity_event_and_deactivation(self):
        baseline = self.surge.get_optimizer_operational_context()
        initial = baseline["available_capacities"]["Internal Medicine"]

        activated = self.surge.activate_surge(
            surge_type="Mass Casualty Incident",
            surge_level_pct=25,
            affected_departments=["Medicine"],
            capacity_reductions={"Medicine": 2},
            reason="R1 integration test",
            playbook_action="Open triage overflow",
            actor_user=self.admin,
        )
        self.assertTrue(activated["current"]["is_active"])
        context = self.surge.get_optimizer_operational_context()
        self.assertEqual(context["available_capacities"]["Internal Medicine"], initial - 2)

        available_beds = self.admissions.get_available_beds_for_department(
            "Medicine", actor_user=self.admin
        )
        self.assertEqual(len(available_beds), 27)
        admission = self._admit("R1-DURING-SURGE", "Medicine", available_beds[0])
        self.assertTrue(admission["success"])

        book = self.surge.get_surge_book()
        self.assertTrue(book["current"]["is_active"])
        self.assertTrue(any(
            event["event_type"] == "ADMISSION_DURING_SURGE"
            for event in book["events"]
        ))

        self.surge.record_surge_playbook_action(
            "Activate overflow triage", actor_user=self.admin
        )
        deactivated = self.surge.deactivate_surge(
            reason="Operational test complete",
            actor_user=self.admin,
        )
        self.assertFalse(deactivated["current"]["is_active"])
        self.assertEqual(
            self.admissions.get_active_admissions(actor_user=self.admin)[0]["patient_id"],
            "R1-DURING-SURGE",
        )
        events = self.surge.get_surge_book()["events"]
        event_types = {event["event_type"] for event in events}
        self.assertIn("ACTIVATED", event_types)
        self.assertIn("PLAYBOOK_ACTION_RECORDED", event_types)
        self.assertIn("ADMISSION_DURING_SURGE", event_types)
        self.assertIn("DEACTIVATED", event_types)

    def test_surge_validation_rejects_unknown_departments(self):
        with self.assertRaisesRegex(ValueError, "Unknown affected department"):
            self.surge.activate_surge(
                surge_type="Test",
                surge_level_pct=10,
                affected_departments=["Imaginary Unit"],
                reason="Should reject",
                actor_user=self.admin,
            )

    def test_legacy_bed_status_migration_preserves_rows_and_adds_statuses(self):
        legacy_path = Path(self.temp_dir.name) / "legacy.db"
        conn = sqlite3.connect(legacy_path)
        conn.execute("""
            CREATE TABLE bed_status (
                bed_number TEXT PRIMARY KEY,
                department TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'Available'
                    CHECK (status IN (
                        'Available', 'Occupied', 'EVS Cleaning', 'Maintenance'
                    )),
                updated_at TEXT NOT NULL,
                updated_by TEXT NOT NULL DEFAULT 'system'
            )
        """)
        conn.execute("""
            INSERT INTO bed_status
            VALUES ('MED-B99', 'Medicine', 'Maintenance', '2026-12-19', 'test')
        """)
        conn.commit()
        conn.close()

        original_path = self.database.DB_PATH
        self.database.DB_PATH = legacy_path
        try:
            with patch("config.DB_PATH", legacy_path):
                self.database.init_db()
        finally:
            self.database.DB_PATH = original_path

        conn = sqlite3.connect(legacy_path)
        preserved = conn.execute(
            "SELECT department, status FROM bed_status WHERE bed_number = 'MED-B99'"
        ).fetchone()
        schema_sql = conn.execute("""
            SELECT sql FROM sqlite_master
            WHERE type = 'table' AND name = 'bed_status'
        """).fetchone()[0]
        conn.close()
        self.assertEqual(preserved, ("Medicine", "Maintenance"))
        self.assertIn("'Blocked'", schema_sql)
        self.assertIn("'Unavailable'", schema_sql)


if __name__ == "__main__":
    unittest.main()
