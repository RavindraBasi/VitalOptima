"""
VitalOptima — Repeatable HAPI FHIR R4 Demo Data Setup
Creates or reuses synthetic Patient, Location (mapped to an actual VitalOptima bed),
and in-progress inpatient Encounter resources on the configured HAPI FHIR R4 server.

Safe to execute repeatedly: searches by stable identifiers before creating resources,
retrieves actual HAPI-assigned IDs, and never creates duplicate resources or bed inventory.

Usage:
    python scripts/seed_fhir_demo.py
    python scripts/seed_fhir_demo.py --sync
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from services.admission_service import get_available_beds_for_department  # noqa: E402
from services.auth_service import authenticate_user  # noqa: E402
from services.fhir_client import FhirClient  # noqa: E402
from services.fhir_sync_service import sync_incoming_encounters  # noqa: E402

DEMO_PATIENT_SYSTEM = "http://vitaloptima.local/patient-id"
DEMO_PATIENT_VALUE = "FHIR-DEMO-9001"
DEMO_ENCOUNTER_SYSTEM = "http://vitaloptima.local/encounter-id"
DEMO_ENCOUNTER_VALUE = "FHIR-DEMO-ENC-9001"
BED_SYSTEM = "http://vitaloptima.local/bed"
DEPT_SYSTEM = "http://vitaloptima.local/department"


def _find_or_create_demo_patient(client: FhirClient) -> Tuple[Dict[str, Any], bool]:
    matches = client.search_resources(
        "Patient",
        params={"identifier": f"{DEMO_PATIENT_SYSTEM}|{DEMO_PATIENT_VALUE}"},
    )
    if matches:
        return matches[0], False

    created = client.create_resource(
        "Patient",
        {
            "resourceType": "Patient",
            "active": True,
            "identifier": [
                {"system": DEMO_PATIENT_SYSTEM, "value": DEMO_PATIENT_VALUE}
            ],
            "name": [
                {
                    "use": "official",
                    "text": "Aarav Kulkarni",
                    "family": "Kulkarni",
                    "given": ["Aarav"],
                }
            ],
            "gender": "male",
            "birthDate": "1982-04-12",
        },
    )
    return created, True


def _pick_available_bed(actor_user: Dict[str, Any]) -> Tuple[str, str]:
    preferred_order = ["Medicine", "ICU", "Surgery", "Emergency", "Pediatrics", "Obstetrics"]
    for dept in preferred_order:
        beds = get_available_beds_for_department(dept, actor_user=actor_user)
        if beds:
            return dept, beds[0]
    raise RuntimeError("No available beds found in VitalOptima database for FHIR demo setup.")


def _find_or_create_demo_location(
    client: FhirClient, department: str, bed_number: str
) -> Tuple[Dict[str, Any], bool]:
    matches = client.search_resources(
        "Location",
        params={"identifier": f"{BED_SYSTEM}|{bed_number}"},
    )
    if matches:
        return matches[0], False

    created = client.create_resource(
        "Location",
        {
            "resourceType": "Location",
            "status": "active",
            "name": f"{department} - Bed {bed_number}",
            "description": f"VitalOptima {department} Ward Inpatient Bed {bed_number}",
            "mode": "instance",
            "type": [{"text": department}],
            "physicalType": {
                "coding": [
                    {
                        "system": "http://terminology.hl7.org/CodeSystem/location-physical-type",
                        "code": "bd",
                        "display": "Bed",
                    }
                ],
                "text": "Bed",
            },
            "identifier": [
                {"system": BED_SYSTEM, "value": bed_number},
                {"system": DEPT_SYSTEM, "value": department},
            ],
        },
    )
    return created, True


def _extract_location_bed(loc: Dict[str, Any]) -> Tuple[Optional[str], Optional[str]]:
    bed_val: Optional[str] = None
    dept_val: Optional[str] = None
    for ident in loc.get("identifier") or []:
        if not isinstance(ident, dict):
            continue
        if ident.get("system") == BED_SYSTEM and ident.get("value"):
            bed_val = str(ident["value"]).strip().upper()
        elif ident.get("system") == DEPT_SYSTEM and ident.get("value"):
            dept_val = str(ident["value"]).strip()
    return dept_val, bed_val


def seed_demo_fhir_resources(
    client: Optional[FhirClient] = None,
) -> Dict[str, Any]:
    """
    Idempotently create or reuse Patient, Location (mapped to an actual VitalOptima bed),
    and in-progress inpatient Encounter on HAPI FHIR.
    """
    fhir_client = client or FhirClient()
    conn = fhir_client.check_connectivity()
    if not conn.get("connected"):
        raise RuntimeError(
            f"HAPI FHIR server is not reachable at {fhir_client.base_url}: {conn.get('error')}"
        )

    pat, pat_created = _find_or_create_demo_patient(fhir_client)
    pat_id = str(pat["id"])

    # Check if an active in-progress demo Encounter already exists
    existing_encs = fhir_client.search_resources(
        "Encounter",
        params={
            "identifier": f"{DEMO_ENCOUNTER_SYSTEM}|{DEMO_ENCOUNTER_VALUE}",
            "status": "in-progress",
        },
    )
    if existing_encs:
        enc = existing_encs[0]
        enc_id = str(enc["id"])
        loc_ref = (((enc.get("location") or [{}])[0]).get("location") or {}).get("reference") or ""
        loc_id = loc_ref.split("/", 1)[1] if "/" in loc_ref else ""
        loc = fhir_client.read_resource("Location", loc_id)
        dept_val, bed_val = _extract_location_bed(loc)
        return {
            "base_url": fhir_client.base_url,
            "server_name": conn.get("server_name"),
            "fhir_version": conn.get("fhir_version"),
            "patient_id": pat_id,
            "patient_created": pat_created,
            "location_id": str(loc["id"]),
            "location_created": False,
            "encounter_id": enc_id,
            "encounter_created": False,
            "department": dept_val or "Medicine",
            "bed_number": bed_val,
            "encounter_status": enc.get("status"),
            "patient_ref": f"Patient/{pat_id}",
            "location_ref": f"Location/{loc['id']}",
        }

    officer = authenticate_user("admit_officer", "Admit@Vital2026!")
    if not officer:
        raise RuntimeError("Could not authenticate demo admission officer for bed lookup.")
    department, bed_number = _pick_available_bed(officer)
    loc, loc_created = _find_or_create_demo_location(fhir_client, department, bed_number)
    loc_id = str(loc["id"])

    start_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    enc = fhir_client.create_resource(
        "Encounter",
        {
            "resourceType": "Encounter",
            "identifier": [
                {"system": DEMO_ENCOUNTER_SYSTEM, "value": DEMO_ENCOUNTER_VALUE}
            ],
            "status": "in-progress",
            "class": {
                "system": "http://terminology.hl7.org/CodeSystem/v3-ActCode",
                "code": "IMP",
                "display": "inpatient encounter",
            },
            "subject": {"reference": f"Patient/{pat_id}"},
            "period": {"start": start_iso},
            "location": [
                {
                    "location": {"reference": f"Location/{loc_id}"},
                    "status": "active",
                }
            ],
        },
    )
    enc_id = str(enc["id"])

    return {
        "base_url": fhir_client.base_url,
        "server_name": conn.get("server_name"),
        "fhir_version": conn.get("fhir_version"),
        "patient_id": pat_id,
        "patient_created": pat_created,
        "location_id": loc_id,
        "location_created": loc_created,
        "encounter_id": enc_id,
        "encounter_created": True,
        "department": department,
        "bed_number": bed_number,
        "encounter_status": enc.get("status"),
        "patient_ref": f"Patient/{pat_id}",
        "location_ref": f"Location/{loc_id}",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Seed repeatable HAPI FHIR R4 demo data for VitalOptima.")
    parser.add_argument(
        "--sync",
        action="store_true",
        help="Also synchronize the seeded Encounter into VitalOptima immediately.",
    )
    args = parser.parse_args()

    client = FhirClient()
    result = seed_demo_fhir_resources(client=client)

    print(f"Connected to {result['server_name']} (FHIR {result['fhir_version']}) at {result['base_url']}")
    print(f"Patient   : Patient/{result['patient_id']} ({'created' if result['patient_created'] else 'reused'})")
    print(
        f"Location  : Location/{result['location_id']} -> Bed {result['bed_number']} "
        f"[{result['department']}] ({'created' if result['location_created'] else 'reused'})"
    )
    print(
        f"Encounter : Encounter/{result['encounter_id']} [status={result['encounter_status']}, class=IMP] "
        f"({'created' if result['encounter_created'] else 'reused'})"
    )
    print(f"References: subject={result['patient_ref']}, location={result['location_ref']}")

    if args.sync:
        officer = authenticate_user("admit_officer", "Admit@Vital2026!")
        sync_res = sync_incoming_encounters(client=client, actor_user=officer)
        print(f"Sync Result: {sync_res}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
