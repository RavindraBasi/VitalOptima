"""
VitalOptima HL7 FHIR R4 Mapping, Synchronization & Retry Queue Service
Bridges HAPI FHIR R4 (Patient, Encounter, Location) with VitalOptima's
authoritative admission_service, bed_board_service, and department_resources.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

_FHIR_WORKER_LOCK = threading.Lock()
_FHIR_WORKER_THREAD: Optional[threading.Thread] = None
_FHIR_WORKER_STOP = threading.Event()
_FHIR_WORKER_LAST_RUN: Optional[str] = None
_FHIR_WORKER_LAST_RESULT: Optional[Dict[str, Any]] = None
_STALE_PROCESSING_SECONDS = 300

from config import FHIR_MAX_RETRIES, FHIR_VERSION
from db.database import get_sqlite_connection
from services.auth_service import log_audit_event
from services.fhir_client import (
    FhirClient,
    FhirPermanentError,
    FhirRecoverableError,
)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_str(dt: Optional[datetime] = None) -> str:
    return (dt or _utc_now()).strftime("%Y-%m-%d %H:%M:%S")


def _iso_utc(dt: Optional[datetime] = None) -> str:
    return (dt or _utc_now()).strftime("%Y-%m-%dT%H:%M:%SZ")


def _hash_payload(payload: Dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _extract_patient_name(fhir_patient: Dict[str, Any]) -> str:
    names = fhir_patient.get("name") or []
    for n in names:
        if not isinstance(n, dict):
            continue
        if n.get("text"):
            return str(n["text"]).strip()
        given = " ".join(str(g).strip() for g in (n.get("given") or []) if g)
        family = str(n.get("family") or "").strip()
        combined = f"{given} {family}".strip()
        if combined:
            return combined
    return ""


def _extract_patient_age(fhir_patient: Dict[str, Any]) -> Optional[int]:
    birth_date = fhir_patient.get("birthDate")
    if not birth_date:
        return None
    try:
        year = int(str(birth_date)[:4])
        age = _utc_now().year - year
        return max(0, min(120, age))
    except (TypeError, ValueError) as exc:
        logger.debug("Unparseable FHIR birthDate '%s': %s", birth_date, exc)
        return None


def _extract_patient_gender(fhir_patient: Dict[str, Any]) -> str:
    g = str(fhir_patient.get("gender") or "").strip().lower()
    if g == "male":
        return "Male"
    if g == "female":
        return "Female"
    return "Other"


def _extract_stable_identifier(resource: Dict[str, Any], preferred_system: Optional[str] = None) -> Optional[str]:
    identifiers = resource.get("identifier") or []
    if preferred_system:
        for ident in identifiers:
            if isinstance(ident, dict) and ident.get("system") == preferred_system and ident.get("value"):
                return str(ident["value"]).strip()
    for ident in identifiers:
        if isinstance(ident, dict) and ident.get("value"):
            return str(ident["value"]).strip()
    return None


def _get_mapping(resource_type: str, fhir_id: Optional[str] = None, local_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
    conn = get_sqlite_connection()
    try:
        cur = conn.cursor()
        if fhir_id:
            cur.execute(
                "SELECT * FROM fhir_resource_mappings WHERE resource_type = ? AND fhir_id = ? LIMIT 1",
                (resource_type, str(fhir_id)),
            )
        elif local_id:
            cur.execute(
                "SELECT * FROM fhir_resource_mappings WHERE resource_type = ? AND local_id = ? ORDER BY id DESC LIMIT 1",
                (resource_type, str(local_id)),
            )
        else:
            return None
        row = cur.fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def _upsert_mapping(
    resource_type: str,
    fhir_id: str,
    local_id: str,
    department: Optional[str] = None,
    last_origin: str = "LOCAL",
    payload_hash: Optional[str] = None,
    sync_status: str = "SYNCED",
    attempt_count: int = 1,
    last_error: Optional[str] = None,
) -> None:
    now_ts = _utc_str()
    conn = get_sqlite_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO fhir_resource_mappings (
                resource_type, fhir_id, local_id, department, fhir_version,
                last_origin, payload_hash, sync_status, attempt_count,
                last_attempt_at, last_synced_at, next_retry_at, last_error,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?)
            ON CONFLICT(resource_type, fhir_id) DO UPDATE SET
                local_id = excluded.local_id,
                department = COALESCE(excluded.department, fhir_resource_mappings.department),
                last_origin = excluded.last_origin,
                payload_hash = COALESCE(excluded.payload_hash, fhir_resource_mappings.payload_hash),
                sync_status = excluded.sync_status,
                attempt_count = excluded.attempt_count,
                last_attempt_at = excluded.last_attempt_at,
                last_synced_at = CASE WHEN excluded.sync_status = 'SYNCED' THEN excluded.last_synced_at ELSE fhir_resource_mappings.last_synced_at END,
                last_error = excluded.last_error,
                updated_at = excluded.updated_at
            """,
            (
                resource_type,
                str(fhir_id),
                str(local_id),
                department,
                FHIR_VERSION,
                last_origin,
                payload_hash,
                sync_status,
                int(attempt_count),
                now_ts,
                now_ts if sync_status == "SYNCED" else None,
                last_error,
                now_ts,
                now_ts,
            ),
        )
        conn.commit()
    finally:
        conn.close()


def register_location_mapping(fhir_location_id: str, bed_number: str, department: str) -> Dict[str, Any]:
    """Explicitly bind a FHIR Location resource ID to an existing VitalOptima bed & department."""
    norm_bed = str(bed_number or "").strip().upper()
    norm_dept = str(department or "").strip()
    if not fhir_location_id or not norm_bed or not norm_dept:
        raise FhirPermanentError("Location mapping requires fhir_location_id, bed_number, and department.")

    conn = get_sqlite_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT department FROM department_resources WHERE LOWER(department) = LOWER(?) LIMIT 1",
            (norm_dept,),
        )
        dept_row = cur.fetchone()
        if not dept_row:
            raise FhirPermanentError(f"Mapped department '{norm_dept}' does not exist in VitalOptima.")
        canonical_dept = dept_row["department"]
    finally:
        conn.close()

    _upsert_mapping(
        resource_type="Location",
        fhir_id=str(fhir_location_id).strip(),
        local_id=norm_bed,
        department=canonical_dept,
        last_origin="LOCAL",
        sync_status="SYNCED",
    )
    return {"fhir_id": str(fhir_location_id).strip(), "bed_number": norm_bed, "department": canonical_dept}


def resolve_or_map_patient(fhir_patient: Dict[str, Any]) -> Tuple[str, str, str, Optional[int]]:
    """
    Map a FHIR Patient resource to a stable local patient_id without matching by name alone.
    """
    fhir_id = str(fhir_patient.get("id") or "").strip()
    if not fhir_id or fhir_patient.get("resourceType") != "Patient":
        raise FhirPermanentError("Invalid FHIR Patient resource: missing resourceType or id.")

    patient_name = _extract_patient_name(fhir_patient)
    if not patient_name:
        raise FhirPermanentError(f"FHIR Patient/{fhir_id} is missing required patient name.")

    gender = _extract_patient_gender(fhir_patient)
    age = _extract_patient_age(fhir_patient)

    existing = _get_mapping("Patient", fhir_id=fhir_id)
    if existing:
        return existing["local_id"], patient_name, gender, age

    stable_ident = _extract_stable_identifier(fhir_patient, "http://vitaloptima.local/patient-id")
    local_patient_id = stable_ident or f"FHIR-PAT-{fhir_id}"

    # Check if local patient_admissions already holds this stable patient_id
    conn = get_sqlite_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT patient_id FROM patient_admissions WHERE patient_id = ? LIMIT 1",
            (local_patient_id,),
        )
        row = cur.fetchone()
        if row:
            local_patient_id = row["patient_id"]
    finally:
        conn.close()

    _upsert_mapping(
        resource_type="Patient",
        fhir_id=fhir_id,
        local_id=local_patient_id,
        last_origin="FHIR",
        payload_hash=_hash_payload(fhir_patient),
        sync_status="SYNCED",
    )
    return local_patient_id, patient_name, gender, age


def resolve_location_to_bed(fhir_location: Dict[str, Any]) -> Tuple[str, str]:
    """
    Map a FHIR Location resource to an existing VitalOptima (department, bed_number).
    Never invents a separate bed inventory.
    """
    fhir_id = str(fhir_location.get("id") or "").strip()
    if not fhir_id or fhir_location.get("resourceType") != "Location":
        raise FhirPermanentError("Invalid FHIR Location resource: missing resourceType or id.")

    existing = _get_mapping("Location", fhir_id=fhir_id)
    if existing and existing.get("local_id") and existing.get("department"):
        return str(existing["department"]), str(existing["local_id"]).upper()

    bed_ident = _extract_stable_identifier(fhir_location, "http://vitaloptima.local/bed")
    dept_ident = _extract_stable_identifier(fhir_location, "http://vitaloptima.local/department")
    if not dept_ident:
        # Check physicalType/type/partOf display or name fallback when structured identifier is provided
        for t in (fhir_location.get("type") or []):
            if isinstance(t, dict) and t.get("text"):
                dept_ident = str(t["text"]).strip()
                break
        if not dept_ident and isinstance(fhir_location.get("partOf"), dict):
            dept_ident = str(fhir_location["partOf"].get("display") or "").strip()

    if not bed_ident:
        raise FhirPermanentError(
            f"FHIR Location/{fhir_id} has no VitalOptima bed identifier or mapping; cannot assume Location.id == local bed ID."
        )

    bed_number = bed_ident.strip().upper()
    conn = get_sqlite_connection()
    try:
        cur = conn.cursor()
        # Verify department correspondence if department was supplied, or infer from bed_status / prefix
        if dept_ident:
            cur.execute(
                "SELECT department FROM department_resources WHERE LOWER(department) = LOWER(?) LIMIT 1",
                (dept_ident,),
            )
            drow = cur.fetchone()
            if not drow:
                raise FhirPermanentError(f"Location/{fhir_id} references unknown department '{dept_ident}'.")
            department = drow["department"]
        else:
            cur.execute(
                "SELECT department FROM bed_status WHERE UPPER(bed_number) = ? LIMIT 1",
                (bed_number,),
            )
            brow = cur.fetchone()
            if brow:
                department = brow["department"]
            else:
                raise FhirPermanentError(
                    f"Location/{fhir_id} for bed '{bed_number}' is missing department mapping."
                )
    finally:
        conn.close()

    _upsert_mapping(
        resource_type="Location",
        fhir_id=fhir_id,
        local_id=bed_number,
        department=department,
        last_origin="FHIR",
        payload_hash=_hash_payload(fhir_location),
        sync_status="SYNCED",
    )
    return department, bed_number


def validate_bed_for_fhir_admission(
    department: str,
    bed_number: str,
    actor_user: Optional[Dict[str, Any]] = None,
) -> None:
    """
    Validate that the target bed exists, belongs to the mapped department,
    and is strictly available (not Occupied, Maintenance, EVS Cleaning, Blocked, or Surge-held).
    """
    from services.admission_service import get_available_beds_for_department

    norm_bed = str(bed_number or "").strip().upper()
    if not norm_bed:
        raise FhirPermanentError("FHIR inpatient admission requires a valid mapped bed number.")

    conn = get_sqlite_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT * FROM department_resources WHERE LOWER(department) = LOWER(?) LIMIT 1",
            (department,),
        )
        dept_row = cur.fetchone()
        if not dept_row:
            raise FhirPermanentError(f"Department '{department}' not found in department_resources.")

        cur.execute(
            "SELECT admission_id, patient_name FROM patient_admissions WHERE UPPER(bed_number) = ? AND status = 'Admitted' LIMIT 1",
            (norm_bed,),
        )
        occ = cur.fetchone()
        if occ:
            raise FhirPermanentError(
                f"Bed '{norm_bed}' is already occupied by admission {occ['admission_id']} ({occ['patient_name']})."
            )

        cur.execute(
            "SELECT department, status FROM bed_status WHERE UPPER(bed_number) = ? LIMIT 1",
            (norm_bed,),
        )
        bs = cur.fetchone()
        if bs:
            if bs["department"].strip().lower() != department.strip().lower():
                raise FhirPermanentError(
                    f"Bed '{norm_bed}' belongs to '{bs['department']}', not mapped department '{department}'."
                )
            if bs["status"] != "Available":
                raise FhirPermanentError(
                    f"Bed '{norm_bed}' in '{department}' is '{bs['status']}' and cannot accept FHIR admission."
                )
    finally:
        conn.close()

    avail_beds = get_available_beds_for_department(department, actor_user=actor_user)
    if norm_bed not in avail_beds:
        raise FhirPermanentError(
            f"Bed '{norm_bed}' is not in available capacity for '{department}' (occupied, unavailable, or surge-restricted)."
        )


def _extract_encounter_class_code(encounter: Dict[str, Any]) -> str:
    cls_obj = encounter.get("class")
    if isinstance(cls_obj, dict):
        return str(cls_obj.get("code") or "").strip().upper()
    return ""


def _extract_ref_id(reference_str: Optional[str], expected_type: str) -> str:
    ref = str(reference_str or "").strip()
    if not ref:
        raise FhirPermanentError(f"Missing {expected_type} reference on Encounter.")
    if ref.startswith(f"{expected_type}/"):
        return ref.split("/", 1)[1].strip()
    if f"/{expected_type}/" in ref:
        return ref.rsplit(f"/{expected_type}/", 1)[1].strip()
    raise FhirPermanentError(f"Invalid {expected_type} reference '{ref}'.")


def _record_sync_failure(
    local_record_id: str,
    fhir_resource_id: Optional[str],
    resource_type: str,
    operation_type: str,
    sync_direction: str,
    origin: str,
    error_message: str,
    payload: Dict[str, Any],
) -> str:
    queue_id = f"FHIR-{uuid.uuid4().hex[:10].upper()}"
    now_ts = _utc_str()
    conn = get_sqlite_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO fhir_sync_queue (
                queue_id, local_record_id, fhir_resource_id, resource_type,
                operation_type, sync_direction, origin, status, attempt_count,
                max_retries, last_attempt_at, last_synced_at, next_retry_at,
                last_error, payload_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'FAILED', 1, ?, ?, NULL, NULL, ?, ?, ?)
            """,
            (
                queue_id,
                local_record_id,
                fhir_resource_id,
                resource_type,
                operation_type,
                sync_direction,
                origin,
                FHIR_MAX_RETRIES,
                now_ts,
                error_message[:1000],
                json.dumps(payload, default=str),
                now_ts,
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return queue_id


def sync_single_encounter(
    encounter: Dict[str, Any],
    client: FhirClient,
    actor_user: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Idempotently import or update a single FHIR Encounter into VitalOptima
    via existing admission_service workflows.
    """
    from services.admission_service import create_patient_admission, discharge_patient

    enc_id = str(encounter.get("id") or "").strip()
    if not enc_id or encounter.get("resourceType") != "Encounter":
        raise FhirPermanentError("Invalid FHIR Encounter resource.")

    enc_status = str(encounter.get("status") or "").strip().lower()
    enc_class = _extract_encounter_class_code(encounter)
    payload_hash = _hash_payload(encounter)

    if enc_class not in ("IMP", "ACUTE", "NONAC", "INPATIENT"):
        raise FhirPermanentError(
            f"Encounter/{enc_id} class '{enc_class or 'unknown'}' is not an inpatient admission (expected IMP)."
        )
    if enc_status in ("planned", "cancelled", "entered-in-error"):
        raise FhirPermanentError(
            f"Encounter/{enc_id} status '{enc_status}' is not an active or completed inpatient admission."
        )

    existing_map = _get_mapping("Encounter", fhir_id=enc_id)

    # Idempotency check: unchanged Encounter does not duplicate or alter capacity
    if existing_map and existing_map.get("payload_hash") == payload_hash and existing_map.get("sync_status") == "SYNCED":
        return {
            "action": "unchanged",
            "encounter_id": enc_id,
            "admission_id": existing_map["local_id"],
        }

    # Case A: Existing mapped Encounter updated to finished -> invoke local discharge_patient
    if existing_map:
        admission_id = existing_map["local_id"]
        if enc_status == "finished":
            conn = get_sqlite_connection()
            try:
                cur = conn.cursor()
                cur.execute(
                    "SELECT status FROM patient_admissions WHERE admission_id = ? LIMIT 1",
                    (admission_id,),
                )
                adm_row = cur.fetchone()
            finally:
                conn.close()

            if adm_row and adm_row["status"] == "Admitted":
                dis_res = discharge_patient(
                    admission_id=admission_id,
                    discharge_notes=f"Synchronized completed discharge from HL7 FHIR Encounter/{enc_id}",
                    actor_user=actor_user,
                    origin="FHIR",
                )
                _upsert_mapping(
                    resource_type="Encounter",
                    fhir_id=enc_id,
                    local_id=admission_id,
                    department=dis_res.get("department"),
                    last_origin="FHIR",
                    payload_hash=payload_hash,
                    sync_status="SYNCED",
                )
                _update_admission_fhir_fields(admission_id, enc_id, "SYNCED")
                return {
                    "action": "discharged",
                    "encounter_id": enc_id,
                    "admission_id": admission_id,
                    "released_bed": dis_res.get("released_bed"),
                }
        _upsert_mapping(
            resource_type="Encounter",
            fhir_id=enc_id,
            local_id=admission_id,
            last_origin="FHIR",
            payload_hash=payload_hash,
            sync_status="SYNCED",
        )
        return {"action": "updated", "encounter_id": enc_id, "admission_id": admission_id}

    # Case B: New incoming inpatient admission (must be active inpatient status)
    if enc_status not in ("in-progress", "arrived", "triaged", "onleave"):
        raise FhirPermanentError(
            f"New unmapped Encounter/{enc_id} has status '{enc_status}'; cannot create active admission."
        )

    pat_ref = (encounter.get("subject") or {}).get("reference")
    pat_fhir_id = _extract_ref_id(pat_ref, "Patient")
    fhir_patient = client.read_resource("Patient", pat_fhir_id)
    local_patient_id, patient_name, gender, age = resolve_or_map_patient(fhir_patient)

    locs = encounter.get("location") or []
    if not locs or not isinstance(locs[0], dict):
        raise FhirPermanentError(f"Encounter/{enc_id} has no Location reference.")
    loc_ref = (locs[0].get("location") or {}).get("reference")
    loc_fhir_id = _extract_ref_id(loc_ref, "Location")
    fhir_location = client.read_resource("Location", loc_fhir_id)
    department, bed_number = resolve_location_to_bed(fhir_location)

    # Strict bed safety validation before calling admission_service
    validate_bed_for_fhir_admission(department, bed_number, actor_user=actor_user)

    adm_res = create_patient_admission(
        patient_id=local_patient_id,
        patient_name=patient_name,
        department=department,
        admission_type="Emergency",
        age=age,
        gender=gender,
        bed_number=bed_number,
        clinical_notes=f"Imported from HL7 FHIR Encounter/{enc_id}",
        actor_user=actor_user,
        data_source="FHIR",
        fhir_encounter_id=enc_id,
        fhir_sync_status="SYNCED",
        origin="FHIR",
    )
    admission_id = adm_res["admission_id"]
    _upsert_mapping(
        resource_type="Encounter",
        fhir_id=enc_id,
        local_id=admission_id,
        department=department,
        last_origin="FHIR",
        payload_hash=payload_hash,
        sync_status="SYNCED",
    )
    _update_admission_fhir_fields(admission_id, enc_id, "SYNCED", data_source="FHIR")
    return {
        "action": "admitted",
        "encounter_id": enc_id,
        "admission_id": admission_id,
        "patient_id": local_patient_id,
        "department": department,
        "bed_number": bed_number,
    }


def sync_incoming_encounters(
    client: Optional[FhirClient] = None,
    actor_user: Optional[Dict[str, Any]] = None,
    status_filter: Optional[str] = None,
    enqueue_on_error: bool = True,
) -> Dict[str, Any]:
    """
    Poll HAPI FHIR for inpatient Encounters and synchronize new admissions
    and completed discharges into VitalOptima idempotently.
    """
    fhir_client = client or FhirClient()
    params = {"_count": "50"}
    if status_filter:
        params["status"] = status_filter
    try:
        encounters = fhir_client.search_resources("Encounter", params=params)
    except FhirRecoverableError as exc:
        q_id = None
        if enqueue_on_error:
            q_id = enqueue_fhir_sync_operation(
                local_record_id="INBOUND_POLL",
                fhir_resource_id=None,
                resource_type="Encounter",
                operation_type="IMPORT",
                sync_direction="INBOUND",
                origin="FHIR",
                payload={"status_filter": status_filter},
                status="RETRYING",
                error_message=str(exc),
            )
        return {"success": False, "imported": 0, "discharged": 0, "unchanged": 0, "errors": [str(exc)], "queue_id": q_id}
    except FhirPermanentError as exc:
        return {"success": False, "imported": 0, "discharged": 0, "unchanged": 0, "errors": [str(exc)]}

    imported = 0
    discharged = 0
    unchanged = 0
    errors: List[str] = []
    details: List[Dict[str, Any]] = []

    for enc in encounters:
        enc_id = str(enc.get("id") or "unknown")
        try:
            res = sync_single_encounter(enc, client=fhir_client, actor_user=actor_user)
            details.append(res)
            if res["action"] == "admitted":
                imported += 1
            elif res["action"] == "discharged":
                discharged += 1
            elif res["action"] == "unchanged":
                unchanged += 1
        except FhirPermanentError as exc:
            err_msg = str(exc)
            errors.append(f"Encounter/{enc_id}: {err_msg}")
            _record_sync_failure(
                local_record_id=enc_id,
                fhir_resource_id=enc_id,
                resource_type="Encounter",
                operation_type="IMPORT",
                sync_direction="INBOUND",
                origin="FHIR",
                error_message=err_msg,
                payload=enc,
            )
        except Exception as exc:
            err_msg = str(exc)
            errors.append(f"Encounter/{enc_id}: {err_msg}")
            _record_sync_failure(
                local_record_id=enc_id,
                fhir_resource_id=enc_id,
                resource_type="Encounter",
                operation_type="IMPORT",
                sync_direction="INBOUND",
                origin="FHIR",
                error_message=err_msg,
                payload=enc,
            )

    if actor_user:
        log_audit_event(
            actor_username=actor_user.get("username", "system"),
            actor_role=actor_user.get("role", "SYSTEM"),
            action="fhir.sync_inbound",
            target_type="fhir_encounter",
            status="SUCCESS" if not errors else "PARTIAL",
            details=f"FHIR inbound sync: {imported} admitted, {discharged} discharged, {unchanged} unchanged, {len(errors)} error(s).",
        )

    return {
        "success": True,
        "imported": imported,
        "discharged": discharged,
        "unchanged": unchanged,
        "errors": errors,
        "details": details,
    }


def _update_admission_fhir_fields(
    admission_id: str,
    fhir_encounter_id: Optional[str],
    fhir_sync_status: str,
    data_source: Optional[str] = None,
) -> None:
    now_ts = _utc_str()
    conn = get_sqlite_connection()
    try:
        cur = conn.cursor()
        if data_source:
            cur.execute(
                """
                UPDATE patient_admissions
                SET fhir_encounter_id = COALESCE(?, fhir_encounter_id),
                    fhir_sync_status = ?,
                    fhir_last_synced_at = CASE WHEN ? = 'SYNCED' THEN ? ELSE fhir_last_synced_at END,
                    data_source = ?
                WHERE admission_id = ?
                """,
                (fhir_encounter_id, fhir_sync_status, fhir_sync_status, now_ts, data_source, admission_id),
            )
        else:
            cur.execute(
                """
                UPDATE patient_admissions
                SET fhir_encounter_id = COALESCE(?, fhir_encounter_id),
                    fhir_sync_status = ?,
                    fhir_last_synced_at = CASE WHEN ? = 'SYNCED' THEN ? ELSE fhir_last_synced_at END
                WHERE admission_id = ?
                """,
                (fhir_encounter_id, fhir_sync_status, fhir_sync_status, now_ts, admission_id),
            )
        conn.commit()
    finally:
        conn.close()


def enqueue_fhir_sync_operation(
    local_record_id: str,
    fhir_resource_id: Optional[str],
    resource_type: str,
    operation_type: str,
    sync_direction: str,
    origin: str,
    payload: Dict[str, Any],
    status: str = "PENDING",
    error_message: Optional[str] = None,
) -> Optional[str]:
    """
    Queue a FHIR synchronization event. Prevents infinite loops by refusing
    to queue outbound updates when origin == 'FHIR'.
    """
    if sync_direction == "OUTBOUND" and origin == "FHIR":
        return None

    queue_id = f"FHIR-{uuid.uuid4().hex[:10].upper()}"
    now_dt = _utc_now()
    now_ts = _utc_str(now_dt)
    next_retry = _utc_str(now_dt + timedelta(seconds=5)) if status == "RETRYING" else None
    attempt_count = 1 if status == "RETRYING" else 0

    conn = get_sqlite_connection()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO fhir_sync_queue (
                queue_id, local_record_id, fhir_resource_id, resource_type,
                operation_type, sync_direction, origin, status, attempt_count,
                max_retries, last_attempt_at, last_synced_at, next_retry_at,
                last_error, payload_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?)
            """,
            (
                queue_id,
                str(local_record_id),
                fhir_resource_id,
                resource_type,
                operation_type,
                sync_direction,
                origin,
                status,
                attempt_count,
                FHIR_MAX_RETRIES,
                now_ts if attempt_count else None,
                next_retry,
                error_message[:1000] if error_message else None,
                json.dumps(payload, default=str),
                now_ts,
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return queue_id


def _normalize_fhir_gender(raw_gender: Any) -> str:
    """Normalize local gender strings to valid HL7 FHIR R4 administrative gender codes."""
    val = str(raw_gender or "").strip().lower()
    if val in ("m", "male"):
        return "male"
    if val in ("f", "female"):
        return "female"
    if val in ("o", "other"):
        return "other"
    return "unknown"


def _ensure_outbound_patient_and_location(client: FhirClient, payload: Dict[str, Any]) -> Tuple[str, Optional[str]]:
    pat_id = str(payload.get("patient_id") or "").strip()
    pat_name = str(payload.get("patient_name") or "Unknown Patient").strip()
    pat_map = _get_mapping("Patient", local_id=pat_id)
    if pat_map:
        fhir_pat_id = pat_map["fhir_id"]
    else:
        name_parts = pat_name.split()
        family = name_parts[-1] if len(name_parts) > 1 else pat_name
        given = name_parts[:-1] if len(name_parts) > 1 else [pat_name]
        pat_body = {
            "resourceType": "Patient",
            "identifier": [{"system": "http://vitaloptima.local/patient-id", "value": pat_id}],
            "name": [{"text": pat_name, "family": family, "given": given}],
            "gender": _normalize_fhir_gender(payload.get("gender")),
        }
        created_pat = client.create_resource("Patient", pat_body)
        fhir_pat_id = str(created_pat["id"])
        _upsert_mapping("Patient", fhir_pat_id, pat_id, last_origin="LOCAL", sync_status="SYNCED")

    bed_num = str(payload.get("bed_number") or "").strip().upper()
    dept = str(payload.get("department") or "").strip()
    fhir_loc_id: Optional[str] = None
    if bed_num:
        loc_map = _get_mapping("Location", local_id=bed_num)
        if loc_map:
            fhir_loc_id = loc_map["fhir_id"]
        else:
            loc_body = {
                "resourceType": "Location",
                "status": "active",
                "name": f"{dept} - Bed {bed_num}",
                "identifier": [
                    {"system": "http://vitaloptima.local/bed", "value": bed_num},
                    {"system": "http://vitaloptima.local/department", "value": dept},
                ],
                "physicalType": {"text": "Bed"},
                "type": [{"text": dept}],
            }
            created_loc = client.create_resource("Location", loc_body)
            fhir_loc_id = str(created_loc["id"])
            _upsert_mapping("Location", fhir_loc_id, bed_num, department=dept, last_origin="LOCAL", sync_status="SYNCED")

    return fhir_pat_id, fhir_loc_id


def _execute_outbound_queue_item(client: FhirClient, item: Dict[str, Any]) -> str:
    payload = json.loads(item["payload_json"])
    op = item["operation_type"]
    admission_id = item["local_record_id"]

    if op == "CREATE":
        fhir_pat_id, fhir_loc_id = _ensure_outbound_patient_and_location(client, payload)
        enc_body: Dict[str, Any] = {
            "resourceType": "Encounter",
            "status": "in-progress",
            "class": {
                "system": "http://terminology.hl7.org/CodeSystem/v3-ActCode",
                "code": "IMP",
                "display": "inpatient encounter",
            },
            "identifier": [{"system": "http://vitaloptima.local/admission-id", "value": admission_id}],
            "subject": {"reference": f"Patient/{fhir_pat_id}"},
            "period": {"start": _iso_utc()},
        }
        if fhir_loc_id:
            enc_body["location"] = [{"location": {"reference": f"Location/{fhir_loc_id}"}, "status": "active"}]
        created_enc = client.create_resource("Encounter", enc_body)
        enc_id = str(created_enc["id"])
        _upsert_mapping(
            "Encounter",
            enc_id,
            admission_id,
            department=payload.get("department"),
            last_origin="LOCAL",
            payload_hash=_hash_payload(created_enc),
            sync_status="SYNCED",
        )
        _update_admission_fhir_fields(admission_id, enc_id, "SYNCED")
        return enc_id

    if op == "UPDATE":
        target_enc_id: Optional[str] = item.get("fhir_resource_id")
        if not target_enc_id:
            enc_map = _get_mapping("Encounter", local_id=admission_id)
            if enc_map:
                target_enc_id = enc_map["fhir_id"]
        if not target_enc_id:
            raise FhirPermanentError(f"No mapped FHIR Encounter ID found for local discharge {admission_id}.")

        existing_enc = client.read_resource("Encounter", target_enc_id)
        existing_enc["status"] = "finished"
        period = dict(existing_enc.get("period") or {})
        period.setdefault("start", _iso_utc())
        period["end"] = _iso_utc()
        existing_enc["period"] = period
        updated_enc = client.update_resource("Encounter", target_enc_id, existing_enc)

        _upsert_mapping(
            "Encounter",
            target_enc_id,
            admission_id,
            last_origin="LOCAL",
            payload_hash=_hash_payload(updated_enc),
            sync_status="SYNCED",
        )
        _update_admission_fhir_fields(admission_id, target_enc_id, "SYNCED")
        return target_enc_id

    raise FhirPermanentError(f"Unsupported outbound FHIR operation '{op}'.")


def enqueue_missing_outbound_admissions() -> int:
    """
    Ensure active local admissions that are still PENDING/RETRYING without an
    active outbound queue entry (such as seeded baseline admissions) are queued
    for outbound FHIR synchronization.
    """
    conn = get_sqlite_connection()
    rows = []
    try:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT admission_id, patient_id, patient_name, gender,
                   department, bed_number, admission_type
            FROM patient_admissions pa
            WHERE pa.status = 'Admitted'
              AND UPPER(COALESCE(pa.data_source, 'LOCAL')) = 'LOCAL'
              AND UPPER(COALESCE(pa.fhir_sync_status, 'PENDING')) IN ('PENDING', 'RETRYING')
              AND pa.fhir_encounter_id IS NULL
              AND NOT EXISTS (
                  SELECT 1 FROM fhir_sync_queue q
                  WHERE q.local_record_id = pa.admission_id
                    AND q.sync_direction = 'OUTBOUND'
                    AND q.operation_type = 'CREATE'
                    AND q.status IN ('PENDING', 'RETRYING', 'SYNCED')
              )
            ORDER BY pa.id ASC
            """
        )
        rows = [dict(r) for r in cur.fetchall()]
    except Exception:
        rows = []
    finally:
        conn.close()

    enqueued = 0
    for row in rows:
        q_id = enqueue_fhir_sync_operation(
            local_record_id=row["admission_id"],
            fhir_resource_id=None,
            resource_type="Encounter",
            operation_type="CREATE",
            sync_direction="OUTBOUND",
            origin="LOCAL",
            payload={
                "admission_id": row["admission_id"],
                "patient_id": row["patient_id"],
                "patient_name": row["patient_name"],
                "gender": row.get("gender"),
                "department": row["department"],
                "bed_number": row["bed_number"],
                "admission_type": row.get("admission_type") or "Emergency",
            },
        )
        if q_id:
            enqueued += 1
    return enqueued


def _claim_due_queue_items(
    now_dt: datetime,
    now_ts: str,
    ignore_backoff: bool = False,
    limit: int = 100,
) -> List[Dict[str, Any]]:
    """Atomically claim due PENDING/RETRYING queue items with PROCESSING status."""
    stale_cutoff = _utc_str(now_dt - timedelta(seconds=_STALE_PROCESSING_SECONDS))
    conn = get_sqlite_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.cursor()
        # Recover orphaned PROCESSING rows from crashed workers
        cur.execute(
            """
            UPDATE fhir_sync_queue
            SET status = 'RETRYING'
            WHERE status = 'PROCESSING'
              AND (last_attempt_at IS NULL OR last_attempt_at <= ?)
            """,
            (stale_cutoff,),
        )
        if ignore_backoff:
            cur.execute(
                "SELECT * FROM fhir_sync_queue WHERE status IN ('PENDING', 'RETRYING') ORDER BY id ASC LIMIT ?",
                (int(limit),),
            )
        else:
            cur.execute(
                """
                SELECT * FROM fhir_sync_queue
                WHERE status = 'PENDING'
                   OR (status = 'RETRYING' AND (next_retry_at IS NULL OR next_retry_at <= ?))
                ORDER BY id ASC LIMIT ?
                """,
                (now_ts, int(limit)),
            )
        candidates = [dict(r) for r in cur.fetchall()]
        claimed: List[Dict[str, Any]] = []
        for row in candidates:
            cur.execute(
                """
                UPDATE fhir_sync_queue
                SET status = 'PROCESSING',
                    last_attempt_at = ?
                WHERE queue_id = ?
                  AND status IN ('PENDING', 'RETRYING')
                """,
                (now_ts, row["queue_id"]),
            )
            if cur.rowcount == 1:
                claimed.append(row)
        conn.commit()
        return claimed
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        conn.close()


def process_fhir_sync_queue(
    client: Optional[FhirClient] = None,
    ignore_backoff: bool = False,
    include_untracked_local: bool = False,
) -> Dict[str, Any]:
    """
    Atomically claim and process PENDING and due RETRYING FHIR sync operations
    with exponential backoff up to 3 retries after the initial attempt (4 total attempts).
    """
    if include_untracked_local:
        enqueue_missing_outbound_admissions()
    fhir_client = client or FhirClient()
    now_dt = _utc_now()
    now_ts = _utc_str(now_dt)

    items = _claim_due_queue_items(now_dt, now_ts, ignore_backoff=ignore_backoff, limit=100)

    synced = 0
    retrying = 0
    failed = 0

    for item in items:
        q_id = item["queue_id"]
        attempt = int(item.get("attempt_count") or 0) + 1
        max_retries = int(item.get("max_retries") or FHIR_MAX_RETRIES)

        try:
            fhir_res_id: Optional[str] = None
            if item["sync_direction"] == "OUTBOUND":
                fhir_res_id = _execute_outbound_queue_item(fhir_client, item)
            else:
                res_poll = sync_incoming_encounters(client=fhir_client, enqueue_on_error=False)
                if not res_poll.get("success"):
                    raise FhirRecoverableError("; ".join(res_poll.get("errors") or ["Inbound poll failed"]))
                fhir_res_id = item.get("fhir_resource_id")

            conn_u = get_sqlite_connection()
            try:
                conn_u.execute(
                    """
                    UPDATE fhir_sync_queue
                    SET status = 'SYNCED',
                        fhir_resource_id = COALESCE(?, fhir_resource_id),
                        attempt_count = ?,
                        last_attempt_at = ?,
                        last_synced_at = ?,
                        next_retry_at = NULL,
                        last_error = NULL
                    WHERE queue_id = ?
                    """,
                    (fhir_res_id, attempt, now_ts, now_ts, q_id),
                )
                conn_u.commit()
            finally:
                conn_u.close()
            synced += 1

        except FhirRecoverableError as exc:
            err_msg = str(exc)
            # Initial attempt (attempt=1) + up to max_retries (3) => max total attempts = 1 + max_retries
            if attempt <= max_retries:
                backoff_sec = 5 * (3 ** (attempt - 1))  # 5s, 15s, 45s
                next_retry_ts = _utc_str(now_dt + timedelta(seconds=backoff_sec))
                new_status = "RETRYING"
                retrying += 1
            else:
                next_retry_ts = None
                new_status = "FAILED"
                failed += 1

            conn_u = get_sqlite_connection()
            try:
                conn_u.execute(
                    """
                    UPDATE fhir_sync_queue
                    SET status = ?,
                        attempt_count = ?,
                        last_attempt_at = ?,
                        next_retry_at = ?,
                        last_error = ?
                    WHERE queue_id = ?
                    """,
                    (new_status, attempt, now_ts, next_retry_ts, err_msg[:1000], q_id),
                )
                conn_u.commit()
            finally:
                conn_u.close()
            if item.get("local_record_id") and item["local_record_id"] != "INBOUND_POLL":
                _update_admission_fhir_fields(item["local_record_id"], item.get("fhir_resource_id"), new_status)

        except FhirPermanentError as exc:
            err_msg = str(exc)
            failed += 1
            conn_u = get_sqlite_connection()
            try:
                conn_u.execute(
                    """
                    UPDATE fhir_sync_queue
                    SET status = 'FAILED',
                        attempt_count = ?,
                        last_attempt_at = ?,
                        next_retry_at = NULL,
                        last_error = ?
                    WHERE queue_id = ?
                    """,
                    (attempt, now_ts, err_msg[:1000], q_id),
                )
                conn_u.commit()
            finally:
                conn_u.close()
            if item.get("local_record_id") and item["local_record_id"] != "INBOUND_POLL":
                _update_admission_fhir_fields(item["local_record_id"], item.get("fhir_resource_id"), "FAILED")

        except Exception as exc:
            err_msg = str(exc)
            new_status = "RETRYING" if attempt <= max_retries else "FAILED"
            next_retry_ts = _utc_str(now_dt + timedelta(seconds=5 * (3 ** (attempt - 1)))) if new_status == "RETRYING" else None
            if new_status == "RETRYING":
                retrying += 1
            else:
                failed += 1
            conn_u = get_sqlite_connection()
            try:
                conn_u.execute(
                    """
                    UPDATE fhir_sync_queue
                    SET status = ?,
                        attempt_count = ?,
                        last_attempt_at = ?,
                        next_retry_at = ?,
                        last_error = ?
                    WHERE queue_id = ?
                    """,
                    (new_status, attempt, now_ts, next_retry_ts, err_msg[:1000], q_id),
                )
                conn_u.commit()
            finally:
                conn_u.close()

    return {"processed": len(items), "synced": synced, "retrying": retrying, "failed": failed}


def _fhir_worker_loop(poll_interval_seconds: float) -> None:
    global _FHIR_WORKER_LAST_RUN, _FHIR_WORKER_LAST_RESULT
    while not _FHIR_WORKER_STOP.wait(timeout=max(1.0, poll_interval_seconds)):
        try:
            res = process_fhir_sync_queue(ignore_backoff=False, include_untracked_local=False)
            _FHIR_WORKER_LAST_RUN = _utc_str()
            _FHIR_WORKER_LAST_RESULT = res
        except Exception as exc:
            logger.debug("FHIR background retry worker tick skipped: %s", exc)


def start_fhir_sync_worker(poll_interval_seconds: Optional[float] = None) -> bool:
    """Start a singleton daemon worker that continuously retries due FHIR queue items."""
    global _FHIR_WORKER_THREAD
    if os.getenv("APP_ENV", "").strip().lower() == "testing":
        return False
    interval = float(
        poll_interval_seconds
        if poll_interval_seconds is not None
        else os.getenv("FHIR_WORKER_POLL_SECONDS", "5.0")
    )
    with _FHIR_WORKER_LOCK:
        if _FHIR_WORKER_THREAD is not None and _FHIR_WORKER_THREAD.is_alive():
            return False
        _FHIR_WORKER_STOP.clear()
        _FHIR_WORKER_THREAD = threading.Thread(
            target=_fhir_worker_loop,
            args=(interval,),
            name="vitaloptima-fhir-worker",
            daemon=True,
        )
        _FHIR_WORKER_THREAD.start()
        return True


def stop_fhir_sync_worker(timeout_seconds: float = 2.0) -> None:
    """Signal the background FHIR retry worker to stop."""
    global _FHIR_WORKER_THREAD
    with _FHIR_WORKER_LOCK:
        _FHIR_WORKER_STOP.set()
        if _FHIR_WORKER_THREAD is not None and _FHIR_WORKER_THREAD.is_alive():
            _FHIR_WORKER_THREAD.join(timeout=timeout_seconds)
        _FHIR_WORKER_THREAD = None


def get_fhir_worker_status() -> Dict[str, Any]:
    """Return status metadata for the continuous FHIR retry worker."""
    with _FHIR_WORKER_LOCK:
        alive = bool(_FHIR_WORKER_THREAD is not None and _FHIR_WORKER_THREAD.is_alive())
        return {
            "running": alive,
            "last_run_at": _FHIR_WORKER_LAST_RUN,
            "last_result": _FHIR_WORKER_LAST_RESULT,
        }


def manual_retry_fhir_event(
    queue_id: str,
    client: Optional[FhirClient] = None,
    actor_user: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Reset a FAILED/RETRYING FHIR queue event and process it immediately."""
    conn = get_sqlite_connection()
    try:
        conn.execute(
            "UPDATE fhir_sync_queue SET status = 'PENDING', attempt_count = 0, next_retry_at = NULL WHERE queue_id = ?",
            (queue_id,),
        )
        conn.commit()
    finally:
        conn.close()
    res = process_fhir_sync_queue(client=client, ignore_backoff=True)
    if actor_user:
        log_audit_event(
            actor_username=actor_user.get("username", "system"),
            actor_role=actor_user.get("role", "SYSTEM"),
            action="fhir.manual_retry",
            target_id=queue_id,
            target_type="fhir_sync_queue",
            status="SUCCESS" if res.get("failed", 0) == 0 else "FAILED",
            details=f"Manual retry executed for {queue_id}: {res}",
        )
    return res


def get_fhir_sync_queue(limit: int = 50) -> List[Dict[str, Any]]:
    """Return recent FHIR sync queue records for dashboard/admin visibility."""
    conn = get_sqlite_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT * FROM fhir_sync_queue ORDER BY id DESC LIMIT ?", (int(limit),))
        return [dict(r) for r in cur.fetchall()]
    except Exception:
        return []
    finally:
        conn.close()


def get_fhir_mappings(limit: int = 100) -> List[Dict[str, Any]]:
    """Return persisted FHIR resource mappings."""
    conn = get_sqlite_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT * FROM fhir_resource_mappings ORDER BY id DESC LIMIT ?", (int(limit),))
        return [dict(r) for r in cur.fetchall()]
    except Exception:
        return []
    finally:
        conn.close()
