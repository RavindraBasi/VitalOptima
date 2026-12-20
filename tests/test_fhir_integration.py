"""
Comprehensive End-to-End & Integration Test Suite for R3: HL7 FHIR R4 Integration.
Uses a real in-process HTTP FHIR R4 server (ThreadingHTTPServer) so FhirClient
executes genuine HTTP requests/responses, plus simulated transient downtime for retry tests.
"""
from __future__ import annotations

import json
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import config
import db.database as db_database
import services.admission_service as admission_svc
import services.bed_board_service as bed_board_svc
import services.surge_service as surge_svc
from services.admission_service import (
    create_patient_admission,
    discharge_patient,
    get_active_admissions,
    get_available_beds_for_department,
)
from services.auth_service import authenticate_user
from services.bed_board_service import get_bed_board_data
from services.fhir_client import FhirClient, FhirPermanentError, FhirRecoverableError
from services.fhir_sync_service import (
    get_fhir_sync_queue,
    manual_retry_fhir_event,
    process_fhir_sync_queue,
    register_location_mapping,
    sync_incoming_encounters,
)


class _InMemoryFhirStore:
    def __init__(self):
        self.lock = threading.Lock()
        self.resources = {"Patient": {}, "Location": {}, "Encounter": {}}
        self.seq = 0
        self.force_status = None  # e.g. 503 to simulate server downtime

    def next_id(self, rtype: str) -> str:
        self.seq += 1
        return f"{rtype[:3].lower()}-{self.seq}"


def _make_handler(store: _InMemoryFhirStore):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def _send(self, code: int, body: dict):
            raw = json.dumps(body).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/fhir+json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            if store.force_status:
                self._send(store.force_status, {"resourceType": "OperationOutcome", "issue": [{"severity": "error", "diagnostics": "Simulated server outage"}]})
                return
            parsed = urlparse(self.path)
            parts = [p for p in parsed.path.split("/") if p]
            if parts == ["fhir", "metadata"]:
                self._send(200, {
                    "resourceType": "CapabilityStatement",
                    "status": "active",
                    "fhirVersion": "4.0.1",
                    "software": {"name": "VitalOptima HAPI FHIR Test Server"},
                })
                return
            if len(parts) == 2 and parts[0] == "fhir" and parts[1] in store.resources:
                rtype = parts[1]
                qs = parse_qs(parsed.query)
                items = list(store.resources[rtype].values())
                if "status" in qs:
                    items = [x for x in items if x.get("status") == qs["status"][0]]
                self._send(200, {
                    "resourceType": "Bundle",
                    "type": "searchset",
                    "total": len(items),
                    "entry": [{"resource": r} for r in items],
                })
                return
            if len(parts) == 3 and parts[0] == "fhir" and parts[1] in store.resources:
                rtype, rid = parts[1], parts[2]
                res = store.resources[rtype].get(rid)
                if not res:
                    self._send(404, {"resourceType": "OperationOutcome", "issue": [{"severity": "error", "diagnostics": f"{rtype}/{rid} not found"}]})
                    return
                self._send(200, res)
                return
            self._send(404, {"resourceType": "OperationOutcome", "issue": [{"severity": "error", "diagnostics": "Not found"}]})

        def do_POST(self):
            if store.force_status:
                self._send(store.force_status, {"resourceType": "OperationOutcome", "issue": [{"severity": "error", "diagnostics": "Simulated server outage"}]})
                return
            parsed = urlparse(self.path)
            parts = [p for p in parsed.path.split("/") if p]
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            if len(parts) == 2 and parts[0] == "fhir" and parts[1] in store.resources:
                rtype = parts[1]
                with store.lock:
                    rid = payload.get("id") or store.next_id(rtype)
                    payload["id"] = rid
                    payload["resourceType"] = rtype
                    store.resources[rtype][rid] = payload
                self._send(201, payload)
                return
            self._send(400, {"resourceType": "OperationOutcome", "issue": [{"severity": "error", "diagnostics": "Bad POST"}]})

        def do_PUT(self):
            if store.force_status:
                self._send(store.force_status, {"resourceType": "OperationOutcome", "issue": [{"severity": "error", "diagnostics": "Simulated server outage"}]})
                return
            parsed = urlparse(self.path)
            parts = [p for p in parsed.path.split("/") if p]
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            if len(parts) == 3 and parts[0] == "fhir" and parts[1] in store.resources:
                rtype, rid = parts[1], parts[2]
                with store.lock:
                    payload["id"] = rid
                    payload["resourceType"] = rtype
                    store.resources[rtype][rid] = payload
                self._send(200, payload)
                return
            self._send(400, {"resourceType": "OperationOutcome", "issue": [{"severity": "error", "diagnostics": "Bad PUT"}]})

    return Handler


class TestFhirIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp_dir = tempfile.TemporaryDirectory()
        cls.db_path = Path(cls._tmp_dir.name) / "fhir_test.db"
        cls._orig_db_paths = {
            "config": config.DB_PATH,
            "db.database": db_database.DB_PATH,
            "services.admission_service": admission_svc.DB_PATH,
            "services.bed_board_service": bed_board_svc.DB_PATH,
            "services.surge_service": surge_svc.DB_PATH,
        }
        config.DB_PATH = cls.db_path
        db_database.DB_PATH = cls.db_path
        admission_svc.DB_PATH = cls.db_path
        bed_board_svc.DB_PATH = cls.db_path
        surge_svc.DB_PATH = cls.db_path
        db_database.init_db()

        cls.store = _InMemoryFhirStore()
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(cls.store))
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.port}/fhir"
        cls.client = FhirClient(base_url=cls.base_url, timeout_seconds=5.0)
        cls.officer = authenticate_user("admit_officer", "Admit@Vital2026!")

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        config.DB_PATH = cls._orig_db_paths["config"]
        db_database.DB_PATH = cls._orig_db_paths["db.database"]
        admission_svc.DB_PATH = cls._orig_db_paths["services.admission_service"]
        bed_board_svc.DB_PATH = cls._orig_db_paths["services.bed_board_service"]
        surge_svc.DB_PATH = cls._orig_db_paths["services.surge_service"]
        cls._tmp_dir.cleanup()

    def setUp(self):
        self.store.force_status = None
        self.store.resources = {"Patient": {}, "Location": {}, "Encounter": {}}
        self.created_admissions = []
        # Clear FHIR queue/mappings test entries before each test
        conn = sqlite3.connect(str(self.db_path))
        conn.execute("DELETE FROM fhir_sync_queue")
        conn.execute("DELETE FROM fhir_resource_mappings")
        conn.commit()
        conn.close()

    def tearDown(self):
        self.store.force_status = None
        for adm_id in self.created_admissions:
            try:
                discharge_patient(adm_id, discharge_notes="Test cleanup", actor_user=self.officer, origin="FHIR")
            except Exception:
                pass
        conn = sqlite3.connect(str(self.db_path))
        if self.created_admissions:
            placeholders = ",".join("?" for _ in self.created_admissions)
            conn.execute(f"DELETE FROM patient_admissions WHERE admission_id IN ({placeholders})", self.created_admissions)
        conn.execute("DELETE FROM fhir_sync_queue")
        conn.execute("DELETE FROM fhir_resource_mappings")
        conn.commit()
        conn.close()

    def test_01_fhir_connectivity_and_crud(self):
        status = self.client.check_connectivity()
        self.assertTrue(status["connected"])
        self.assertEqual(status["fhir_version"], "4.0.1")
        self.assertTrue(status["r4_compatible"])

        pat = self.client.create_resource("Patient", {
            "resourceType": "Patient",
            "identifier": [{"system": "http://vitaloptima.local/patient-id", "value": "PAT-FHIR-100"}],
            "name": [{"text": "Kavya Rao", "family": "Rao", "given": ["Kavya"]}],
            "gender": "female",
        })
        fetched = self.client.read_resource("Patient", pat["id"])
        self.assertEqual(fetched["id"], pat["id"])

    def test_02_incoming_admission_outgoing_discharge_and_loop_prevention(self):
        avail_beds = get_available_beds_for_department("Medicine", actor_user=self.officer)
        self.assertTrue(len(avail_beds) > 0)
        target_bed = avail_beds[0]

        pat = self.client.create_resource("Patient", {
            "resourceType": "Patient",
            "identifier": [{"system": "http://vitaloptima.local/patient-id", "value": "PAT-MC3-01"}],
            "name": [{"text": "Vikram Desai", "family": "Desai", "given": ["Vikram"]}],
            "gender": "male",
            "birthDate": "1985-06-10",
        })
        loc = self.client.create_resource("Location", {
            "resourceType": "Location",
            "status": "active",
            "name": f"Medicine {target_bed}",
            "identifier": [
                {"system": "http://vitaloptima.local/bed", "value": target_bed},
                {"system": "http://vitaloptima.local/department", "value": "Medicine"},
            ],
        })
        enc = self.client.create_resource("Encounter", {
            "resourceType": "Encounter",
            "status": "in-progress",
            "class": {"system": "http://terminology.hl7.org/CodeSystem/v3-ActCode", "code": "IMP"},
            "subject": {"reference": f"Patient/{pat['id']}"},
            "location": [{"location": {"reference": f"Location/{loc['id']}"}, "status": "active"}],
        })

        # Sync incoming Encounter -> local admission via admission_service
        res1 = sync_incoming_encounters(client=self.client, actor_user=self.officer)
        self.assertEqual(res1["imported"], 1)
        adm_id = res1["details"][0]["admission_id"]
        self.created_admissions.append(adm_id)

        # Loop prevention: incoming FHIR admission must NOT enqueue outbound CREATE
        self.assertEqual(len(get_fhir_sync_queue()), 0)

        # Idempotency: repeated sync of unchanged Encounter must not duplicate
        res2 = sync_incoming_encounters(client=self.client, actor_user=self.officer)
        self.assertEqual(res2["imported"], 0)
        self.assertEqual(res2["unchanged"], 1)

        # Live Bed Board shows bed occupied with data_source = FHIR
        board_bed = next(b for b in get_bed_board_data(actor_user=self.officer) if b["bed_number"] == target_bed)
        self.assertEqual(board_bed["status"], "Occupied")
        self.assertEqual(board_bed["data_source"], "FHIR")
        self.assertEqual(board_bed["fhir_encounter_id"], enc["id"])
        self.assertEqual(board_bed["fhir_sync_status"], "SYNCED")

        # Discharge locally -> outbound queue updates HAPI FHIR Encounter to finished
        discharge_patient(adm_id, discharge_notes="Recovered", actor_user=self.officer, origin="LOCAL")
        q_res = process_fhir_sync_queue(client=self.client, ignore_backoff=True)
        self.assertEqual(q_res["synced"], 1)
        enc_after = self.client.read_resource("Encounter", enc["id"])
        self.assertEqual(enc_after["status"], "finished")
        self.assertIn("end", enc_after["period"])

    def test_03_incoming_completed_discharge_updates_local_admission(self):
        avail_beds = get_available_beds_for_department("Surgery", actor_user=self.officer)
        target_bed = avail_beds[0]
        pat = self.client.create_resource("Patient", {
            "resourceType": "Patient",
            "identifier": [{"system": "http://vitaloptima.local/patient-id", "value": "PAT-MC3-02"}],
            "name": [{"text": "Neha Joshi", "family": "Joshi", "given": ["Neha"]}],
            "gender": "female",
        })
        loc = self.client.create_resource("Location", {
            "resourceType": "Location",
            "status": "active",
            "name": f"Surgery {target_bed}",
        })
        register_location_mapping(loc["id"], target_bed, "Surgery")
        enc = self.client.create_resource("Encounter", {
            "resourceType": "Encounter",
            "status": "in-progress",
            "class": {"system": "http://terminology.hl7.org/CodeSystem/v3-ActCode", "code": "IMP"},
            "subject": {"reference": f"Patient/{pat['id']}"},
            "location": [{"location": {"reference": f"Location/{loc['id']}"}, "status": "active"}],
        })
        in_res = sync_incoming_encounters(client=self.client, actor_user=self.officer)
        self.assertEqual(in_res["imported"], 1)
        adm_id = in_res["details"][0]["admission_id"]
        self.created_admissions.append(adm_id)

        # Update Encounter on FHIR to finished
        enc["status"] = "finished"
        enc["period"] = {"start": "2026-12-19T08:00:00Z", "end": "2026-12-19T12:00:00Z"}
        self.client.update_resource("Encounter", enc["id"], enc)

        dis_sync = sync_incoming_encounters(client=self.client, actor_user=self.officer)
        self.assertEqual(dis_sync["discharged"], 1)
        active_ids = {a["admission_id"] for a in get_active_admissions(actor_user=self.officer)}
        self.assertNotIn(adm_id, active_ids)
        # Incoming discharge must NOT create an outbound loop event
        self.assertEqual(len(get_fhir_sync_queue()), 0)

    def test_04_safety_rejections_occupied_maintenance_evs_and_outpatient(self):
        pat = self.client.create_resource("Patient", {
            "resourceType": "Patient",
            "identifier": [{"system": "http://vitaloptima.local/patient-id", "value": "PAT-MC3-03"}],
            "name": [{"text": "Ritu Sharma", "family": "Sharma", "given": ["Ritu"]}],
            "gender": "female",
        })
        # 1. Maintenance bed (MED-B23) & EVS Cleaning bed (MED-B22) must be rejected
        for bad_bed in ("MED-B23", "MED-B22", "MED-B12"):  # Maintenance, EVS Cleaning, Occupied
            loc = self.client.create_resource("Location", {
                "resourceType": "Location",
                "status": "active",
                "name": f"Medicine {bad_bed}",
                "identifier": [
                    {"system": "http://vitaloptima.local/bed", "value": bad_bed},
                    {"system": "http://vitaloptima.local/department", "value": "Medicine"},
                ],
            })
            self.client.create_resource("Encounter", {
                "resourceType": "Encounter",
                "status": "in-progress",
                "class": {"system": "http://terminology.hl7.org/CodeSystem/v3-ActCode", "code": "IMP"},
                "subject": {"reference": f"Patient/{pat['id']}"},
                "location": [{"location": {"reference": f"Location/{loc['id']}"}, "status": "active"}],
            })

        # 2. Outpatient AMB encounter must be rejected
        avail_med = get_available_beds_for_department("Medicine", actor_user=self.officer)[0]
        loc_ok = self.client.create_resource("Location", {
            "resourceType": "Location",
            "status": "active",
            "name": f"Medicine {avail_med}",
            "identifier": [
                {"system": "http://vitaloptima.local/bed", "value": avail_med},
                {"system": "http://vitaloptima.local/department", "value": "Medicine"},
            ],
        })
        self.client.create_resource("Encounter", {
            "resourceType": "Encounter",
            "status": "in-progress",
            "class": {"system": "http://terminology.hl7.org/CodeSystem/v3-ActCode", "code": "AMB"},
            "subject": {"reference": f"Patient/{pat['id']}"},
            "location": [{"location": {"reference": f"Location/{loc_ok['id']}"}, "status": "active"}],
        })

        res = sync_incoming_encounters(client=self.client, actor_user=self.officer)
        self.assertEqual(res["imported"], 0)
        self.assertEqual(len(res["errors"]), 4)

    def test_05_server_downtime_three_retries_exhaustion_and_manual_recovery(self):
        # Simulate FHIR server outage (HTTP 503)
        self.store.force_status = 503
        down_status = self.client.check_connectivity()
        self.assertFalse(down_status["connected"])

        # Local admission MUST succeed even when HAPI FHIR is down
        avail_med = get_available_beds_for_department("Medicine", actor_user=self.officer)[0]
        adm = create_patient_admission(
            patient_id="PAT-LOCAL-999",
            patient_name="Suresh Nair",
            department="Medicine",
            admission_type="Emergency",
            age=47,
            gender="Male",
            bed_number=avail_med,
            actor_user=self.officer,
        )
        adm_id = adm["admission_id"]
        self.created_admissions.append(adm_id)
        self.assertEqual(adm["data_source"], "LOCAL")
        self.assertEqual(adm["fhir_sync_status"], "PENDING")

        # Initial attempt + 3 retries = 4 total attempts before FAILED
        for expected_attempt in (1, 2, 3):
            r = process_fhir_sync_queue(client=self.client, ignore_backoff=True)
            self.assertEqual(r["retrying"], 1)
            q_item = get_fhir_sync_queue(limit=5)[0]
            self.assertEqual(q_item["status"], "RETRYING")
            self.assertEqual(q_item["attempt_count"], expected_attempt)

        # 4th attempt exhausts max_retries=3 -> FAILED
        r4 = process_fhir_sync_queue(client=self.client, ignore_backoff=True)
        self.assertEqual(r4["failed"], 1)
        q_item = get_fhir_sync_queue(limit=5)[0]
        self.assertEqual(q_item["status"], "FAILED")
        self.assertEqual(q_item["attempt_count"], 4)
        self.assertIn("503", q_item["last_error"])

        # Restore FHIR server and manually recover
        self.store.force_status = None
        rec = manual_retry_fhir_event(q_item["queue_id"], client=self.client, actor_user=self.officer)
        self.assertEqual(rec["synced"], 1)
        q_after = get_fhir_sync_queue(limit=5)[0]
        self.assertEqual(q_after["status"], "SYNCED")
        self.assertIsNotNone(q_after["fhir_resource_id"])

        # Verify Bed Board shows LOCAL + SYNCED
        board_bed = next(b for b in get_bed_board_data(actor_user=self.officer) if b["bed_number"] == avail_med)
        self.assertEqual(board_bed["data_source"], "LOCAL")
        self.assertEqual(board_bed["fhir_sync_status"], "SYNCED")

    def test_06_invalid_fhir_payload_rejected_without_retry(self):
        with self.assertRaises(FhirPermanentError):
            self.client.create_resource("Patient", {"resourceType": "WrongType"})
        self.store.force_status = 503
        with self.assertRaises(FhirRecoverableError):
            self.client.read_resource("Patient", "missing")

    def test_07_outbound_sync_statuses_bed_board_and_admin_sync_idempotency(self):
        avail_med = get_available_beds_for_department("Medicine", actor_user=self.officer)
        self.assertTrue(len(avail_med) >= 2)
        bed_local_ok = avail_med[0]
        bed_local_fail = avail_med[1]

        # 1 & 3. Local admission -> pending queue -> Bed Board shows LOCAL + PENDING
        adm_ok = create_patient_admission(
            patient_id="PAT-OUT-OK-1",
            patient_name="Meera Krishnan",
            department="Medicine",
            admission_type="Emergency",
            age=38,
            gender="Female",
            bed_number=bed_local_ok,
            actor_user=self.officer,
        )
        adm_ok_id = adm_ok["admission_id"]
        self.created_admissions.append(adm_ok_id)

        board_pending = next(b for b in get_bed_board_data(actor_user=self.officer) if b["bed_number"] == bed_local_ok)
        self.assertEqual(board_pending["data_source"], "LOCAL")
        self.assertEqual(board_pending["fhir_sync_status"], "PENDING")

        # Successful outbound sync -> Bed Board shows LOCAL + SYNCED with Encounter ID & timestamp
        out_res = process_fhir_sync_queue(client=self.client, ignore_backoff=True)
        self.assertEqual(out_res["synced"], 1)

        board_synced = next(b for b in get_bed_board_data(actor_user=self.officer) if b["bed_number"] == bed_local_ok)
        self.assertEqual(board_synced["data_source"], "LOCAL")
        self.assertEqual(board_synced["fhir_sync_status"], "SYNCED")
        self.assertIsNotNone(board_synced["fhir_encounter_id"])
        self.assertIsNotNone(board_synced["fhir_last_synced_at"])

        # 5 & 6. Repeated Admin Sync (inbound + outbound) must NOT reset SYNCED to PENDING or duplicate
        active_before = len(get_active_admissions(actor_user=self.officer))
        for _ in range(2):
            in_admin = sync_incoming_encounters(client=self.client, actor_user=self.officer)
            out_admin = process_fhir_sync_queue(client=self.client, ignore_backoff=True)
            self.assertEqual(in_admin["imported"], 0)
            self.assertEqual(out_admin["processed"], 0)
        active_after = len(get_active_admissions(actor_user=self.officer))
        self.assertEqual(active_after, active_before)

        board_after_admin = next(b for b in get_bed_board_data(actor_user=self.officer) if b["bed_number"] == bed_local_ok)
        self.assertEqual(board_after_admin["data_source"], "LOCAL")
        self.assertEqual(board_after_admin["fhir_sync_status"], "SYNCED")
        self.assertEqual(board_after_admin["fhir_encounter_id"], board_synced["fhir_encounter_id"])

        # 2 & 4. Local admission -> failed outbound sync (422/503 exhausted) -> FAILED -> retry -> SYNCED
        adm_fail = create_patient_admission(
            patient_id="PAT-OUT-FAIL-1",
            patient_name="Aravind Nair",
            department="Medicine",
            admission_type="Urgent",
            age=52,
            gender="Male",
            bed_number=bed_local_fail,
            actor_user=self.officer,
        )
        adm_fail_id = adm_fail["admission_id"]
        self.created_admissions.append(adm_fail_id)

        self.store.force_status = 503
        for _ in range(4):
            process_fhir_sync_queue(client=self.client, ignore_backoff=True)

        board_failed = next(b for b in get_bed_board_data(actor_user=self.officer) if b["bed_number"] == bed_local_fail)
        self.assertEqual(board_failed["data_source"], "LOCAL")
        self.assertEqual(board_failed["fhir_sync_status"], "FAILED")

        self.store.force_status = None
        q_failed = next(q for q in get_fhir_sync_queue(limit=10) if q["local_record_id"] == adm_fail_id)
        retry_res = manual_retry_fhir_event(q_failed["queue_id"], client=self.client, actor_user=self.officer)
        self.assertEqual(retry_res["synced"], 1)

        board_recovered = next(b for b in get_bed_board_data(actor_user=self.officer) if b["bed_number"] == bed_local_fail)
        self.assertEqual(board_recovered["data_source"], "LOCAL")
        self.assertEqual(board_recovered["fhir_sync_status"], "SYNCED")
        self.assertIsNotNone(board_recovered["fhir_encounter_id"])

    def test_08_untracked_local_admission_backfill_and_inbound_fhir_source(self):
        # Simulate a seeded/untracked LOCAL PENDING admission without a queue row (e.g. OBS-B05)
        avail_obs = get_available_beds_for_department("Obstetrics", actor_user=self.officer)
        self.assertTrue(len(avail_obs) > 0)
        obs_bed = avail_obs[0]

        adm_seeded = create_patient_admission(
            patient_id="PAT-SEED-OBS",
            patient_name="Ananya Test",
            department="Obstetrics",
            admission_type="Urgent",
            age=29,
            gender="Female",
            bed_number=obs_bed,
            actor_user=self.officer,
        )
        adm_seeded_id = adm_seeded["admission_id"]
        self.created_admissions.append(adm_seeded_id)

        # Delete queue row to mirror seeded baseline admissions in db/database.py
        conn = sqlite3.connect(str(self.db_path))
        conn.execute("DELETE FROM fhir_sync_queue WHERE local_record_id = ?", (adm_seeded_id,))
        conn.commit()
        conn.close()

        # Sync with include_untracked_local=True (used by Admission & Admin Sync buttons)
        out_res = process_fhir_sync_queue(
            client=self.client,
            ignore_backoff=True,
            include_untracked_local=True,
        )
        self.assertGreaterEqual(out_res["synced"], 1)

        board_obs = next(b for b in get_bed_board_data(actor_user=self.officer) if b["bed_number"] == obs_bed)
        self.assertEqual(board_obs["data_source"], "LOCAL")
        self.assertEqual(board_obs["fhir_sync_status"], "SYNCED")

        # 7. Inbound FHIR admission still displays FHIR · SYNCED
        avail_ped = get_available_beds_for_department("Pediatrics", actor_user=self.officer)[0]
        pat = self.client.create_resource("Patient", {
            "resourceType": "Patient",
            "identifier": [{"system": "http://vitaloptima.local/patient-id", "value": "PAT-INB-PED"}],
            "name": [{"text": "Aarav Mehta", "family": "Mehta", "given": ["Aarav"]}],
            "gender": "male",
        })
        loc = self.client.create_resource("Location", {
            "resourceType": "Location",
            "status": "active",
            "name": f"Pediatrics {avail_ped}",
            "identifier": [
                {"system": "http://vitaloptima.local/bed", "value": avail_ped},
                {"system": "http://vitaloptima.local/department", "value": "Pediatrics"},
            ],
        })
        self.client.create_resource("Encounter", {
            "resourceType": "Encounter",
            "status": "in-progress",
            "class": {"system": "http://terminology.hl7.org/CodeSystem/v3-ActCode", "code": "IMP"},
            "subject": {"reference": f"Patient/{pat['id']}"},
            "location": [{"location": {"reference": f"Location/{loc['id']}"}, "status": "active"}],
        })
        in_res = sync_incoming_encounters(client=self.client, actor_user=self.officer)
        self.assertEqual(in_res["imported"], 1)
        self.created_admissions.append(in_res["details"][0]["admission_id"])

        board_ped = next(b for b in get_bed_board_data(actor_user=self.officer) if b["bed_number"] == avail_ped)
        self.assertEqual(board_ped["data_source"], "FHIR")
        self.assertEqual(board_ped["fhir_sync_status"], "SYNCED")

    def test_09_concurrent_fhir_queue_processing_no_duplicates(self):
        """Multiple concurrent workers calling process_fhir_sync_queue must claim items atomically without duplicate FHIR posts."""
        avail_med = get_available_beds_for_department("Medicine", actor_user=self.officer)
        self.assertGreaterEqual(len(avail_med), 3)
        for idx in range(3):
            adm = create_patient_admission(
                patient_id=f"PAT-FHIR-CONC-{idx}",
                patient_name=f"Concurrent Patient {idx}",
                department="Medicine",
                admission_type="Urgent",
                age=40 + idx,
                gender="Male",
                bed_number=avail_med[idx],
                actor_user=self.officer,
            )
            self.created_admissions.append(adm["admission_id"])

        with ThreadPoolExecutor(max_workers=6) as pool:
            futures = [
                pool.submit(process_fhir_sync_queue, client=self.client, ignore_backoff=True)
                for _ in range(6)
            ]
            worker_results = [f.result() for f in futures]

        total_synced = sum(r["synced"] for r in worker_results)
        self.assertEqual(total_synced, 3, f"Expected exact 3 unique syncs, got {worker_results}")
        self.assertEqual(len(self.store.resources["Encounter"]), 3)
        queue_after = get_fhir_sync_queue(limit=20)
        self.assertTrue(all(q["status"] == "SYNCED" for q in queue_after))
        self.assertFalse(any(q["status"] == "PROCESSING" for q in queue_after))


if __name__ == "__main__":
    unittest.main()
