"""
VitalOptima MC-3 HL7 FHIR End-to-End Demonstration Script
Executes real HTTP requests against the configured HAPI FHIR R4 server
using synthetic patient data only.

Usage:
    docker compose up -d hapi-fhir
    python scripts/mc3_fhir_demo.py
"""
from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from config import get_demo_credentials
from services.admission_service import (
    discharge_patient,
    get_active_admissions,
    get_available_beds_for_department,
)
from services.auth_service import authenticate_user
from services.bed_board_service import get_bed_board_data
from services.fhir_client import FhirClient
from services.fhir_sync_service import (
    process_fhir_sync_queue,
    sync_incoming_encounters,
)


def main() -> int:
    client = FhirClient()
    print(f"[1/8] Checking HAPI FHIR connectivity at {client.base_url} ...")
    conn = client.check_connectivity()
    if not conn.get("connected"):
        print(f"ERROR: HAPI FHIR server is not reachable: {conn.get('error')}")
        print("Start it first with: docker compose up -d hapi-fhir")
        return 1
    print(f"      Connected: {conn['server_name']} (FHIR {conn['fhir_version']}, {conn['latency_ms']} ms)")

    demo_creds = get_demo_credentials()
    officer_u, officer_p = demo_creds.get("admit_officer", ("admit_officer", ""))
    officer = authenticate_user(officer_u, officer_p) if officer_p else None
    if not officer:
        print("ERROR: Could not authenticate demo admission officer.")
        return 1

    avail = get_available_beds_for_department("Medicine", actor_user=officer)
    if not avail:
        print("ERROR: No available Medicine beds for demonstration.")
        return 1
    target_bed = avail[0]

    print("[2/8] Creating synthetic FHIR Patient ...")
    pat = client.create_resource("Patient", {
        "resourceType": "Patient",
        "identifier": [{"system": "http://vitaloptima.local/patient-id", "value": "FHIR-DEMO-9001"}],
        "name": [{"text": "Aarav Kulkarni", "family": "Kulkarni", "given": ["Aarav"]}],
        "gender": "male",
        "birthDate": "1982-04-12",
    })
    print(f"      Created Patient/{pat['id']}")

    print(f"[3/8] Creating FHIR Location mapped to existing VitalOptima bed {target_bed} (Medicine) ...")
    loc = client.create_resource("Location", {
        "resourceType": "Location",
        "status": "active",
        "name": f"Medicine - Bed {target_bed}",
        "identifier": [
            {"system": "http://vitaloptima.local/bed", "value": target_bed},
            {"system": "http://vitaloptima.local/department", "value": "Medicine"},
        ],
    })
    print(f"      Created Location/{loc['id']}")

    print("[4/8] Creating inpatient FHIR Encounter referencing Patient & Location ...")
    enc = client.create_resource("Encounter", {
        "resourceType": "Encounter",
        "status": "in-progress",
        "class": {"system": "http://terminology.hl7.org/CodeSystem/v3-ActCode", "code": "IMP"},
        "subject": {"reference": f"Patient/{pat['id']}"},
        "location": [{"location": {"reference": f"Location/{loc['id']}"}, "status": "active"}],
    })
    print(f"      Created Encounter/{enc['id']}")

    print("[5/8] Synchronizing incoming FHIR Encounter into VitalOptima ...")
    sync_res = sync_incoming_encounters(client=client, actor_user=officer)
    print(f"      Sync result: {sync_res}")

    print("[6/8] Verifying admission and Live Bed Board data source = FHIR ...")
    active = [a for a in get_active_admissions(actor_user=officer) if a.get("fhir_encounter_id") == enc["id"]]
    if not active:
        print("ERROR: Admission not found in VitalOptima.")
        return 1
    adm = active[0]
    board_match = [b for b in get_bed_board_data(actor_user=officer) if b["bed_number"] == target_bed]
    print(f"      Admission: {adm['admission_id']} | Source={adm['data_source']} | Bed={adm['bed_number']}")
    print(f"      Live Bed Board: {board_match[0]['bed_number']} -> {board_match[0]['status']} (source={board_match[0]['data_source']})")

    print("[7/8] Discharging patient in VitalOptima and syncing Encounter=finished to HAPI FHIR ...")
    dis = discharge_patient(adm["admission_id"], discharge_notes="MC-3 Demo Discharge", actor_user=officer)
    q_res = process_fhir_sync_queue(client=client, ignore_backoff=True)
    enc_after = client.read_resource("Encounter", enc["id"])
    print(f"      Discharge: {dis['released_bed']} released | Outbound queue: {q_res} | FHIR Encounter status: {enc_after['status']}")

    print("[8/8] MC-3 Demonstration completed successfully.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
