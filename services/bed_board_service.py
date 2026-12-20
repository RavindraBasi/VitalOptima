
"""
Bed Board Data Service
Read-only view of individual hospital bed states.

Patient admissions remain authoritative for occupancy.
The existing department_resources table remains authoritative
for aggregate available and unavailable capacity.
The bed_status table provides individual bed status overrides.
"""

import sqlite3
import json
from datetime import datetime

from config import DB_PATH
from services.auth_service import require_permission


DEPARTMENT_PREFIXES = {
    "Medicine": "MED",
    "Surgery": "SUR",
    "Orthopedics": "ORT",
    "Pediatrics": "PED",
    "Obstetrics": "OBS",
    "Medical ICU": "MICU",
    "Surgical ICU": "SICU",
    "Main Theatre": "OR-M",
    "Day Surgery": "OR-D",
    "Emergency Theatre": "OR-E",
    "ED Adult": "EDA",
    "ED Pediatric": "EDP",
    "ED Resuscitation": "EDR",
    "Telemetry": "TEL",
    "Step-Down": "SD",
    "Intermediate Care": "IC",
    "CICU": "CICU",
}


VALID_BED_STATUSES = {
    "Available",
    "Occupied",
    "EVS Cleaning",
    "Maintenance",
    "Unavailable",
    "Blocked",
}


def _normalize_bed_number(bed_number):
    """Normalize a bed identifier for consistent matching."""
    if not bed_number:
        return None

    return str(bed_number).strip().upper()


def _normalize_department(department):
    """Normalize department names for consistent matching."""
    if not department:
        return ""

    return str(department).strip().lower()


def _get_bed_sort_key(bed_number):
    """
    Sort generated bed identifiers naturally.

    Example:
    MED-B01, MED-B02, MED-B10
    """
    bed_number = str(bed_number)

    prefix, separator, suffix = bed_number.rpartition("-B")

    if separator and suffix.isdigit():
        return prefix, 0, int(suffix)

    return bed_number, 1, 0


def get_bed_board_data(actor_user=None):
    """
    Build the individual bed board using existing hospital data.

    Data authority:
    - patient_admissions: occupied beds and patient details
    - department_resources: aggregate capacity and availability
    - bed_status: individual bed status overrides

    This function does not modify hospital data.
    """
    require_permission("beds.view", actor_user)

    conn = sqlite3.connect(str(DB_PATH), timeout=30)
    conn.row_factory = sqlite3.Row

    try:
        cursor = conn.cursor()

        # ---------------------------------------------------------
        # Department capacity
        # ---------------------------------------------------------
        cursor.execute("""
            SELECT department,
                   total_capacity,
                   unavailable_capacity,
                   occupied_capacity,
                   available_capacity
            FROM department_resources
            ORDER BY department
        """)

        departments = [
            dict(row)
            for row in cursor.fetchall()
        ]

        cursor.execute("""
            SELECT is_active, capacity_reductions_json
            FROM surge_current_state
            WHERE id = 1
        """)
        surge_row = cursor.fetchone()
        surge_reductions = {}
        if surge_row and surge_row["is_active"]:
            surge_reductions = json.loads(
                surge_row["capacity_reductions_json"] or "{}"
            )

        # ---------------------------------------------------------
        # Current admissions
        # Admissions are authoritative for occupied bed status.
        # ---------------------------------------------------------
        cursor.execute("""
            SELECT bed_number,
                   department,
                   patient_id,
                   patient_name,
                   admission_id,
                   admitted_at,
                   data_source,
                   fhir_encounter_id,
                   fhir_sync_status,
                   fhir_last_synced_at
            FROM patient_admissions
            WHERE status = 'Admitted'
              AND bed_number IS NOT NULL
        """)

        admissions = [
            dict(row)
            for row in cursor.fetchall()
        ]

        # ---------------------------------------------------------
        # Individual bed status registry
        # ---------------------------------------------------------
        cursor.execute("""
            SELECT bed_number,
                   department,
                   status,
                   updated_at,
                   updated_by
            FROM bed_status
            WHERE bed_number IS NOT NULL
        """)

        status_records = [
            dict(row)
            for row in cursor.fetchall()
        ]

        # ---------------------------------------------------------
        # Index admissions by normalized bed number
        # ---------------------------------------------------------
        occupied_map = {}

        for admission in admissions:
            bed_number = _normalize_bed_number(
                admission.get("bed_number")
            )

            if bed_number:
                occupied_map[bed_number] = admission

        # ---------------------------------------------------------
        # Index bed overrides by bed number and department
        # ---------------------------------------------------------
        status_map = {}

        for record in status_records:
            bed_number = _normalize_bed_number(
                record.get("bed_number")
            )

            department_key = _normalize_department(
                record.get("department")
            )

            if not bed_number:
                continue

            status_map[
                (department_key, bed_number)
            ] = record

        beds = []

        # ---------------------------------------------------------
        # Build the individual bed list for each department
        # ---------------------------------------------------------
        for dept in departments:

            department = dept["department"]
            department_key = _normalize_department(department)

            prefix = DEPARTMENT_PREFIXES.get(
                department,
                department[:4].upper()
            )

            total_capacity = max(
                0,
                int(dept["total_capacity"] or 0)
            )

            occupied_capacity = max(
                0,
                int(dept["occupied_capacity"] or 0)
            )

            available_capacity = max(
                0,
                int(dept["available_capacity"] or 0)
            )

            unavailable_capacity = max(
                0,
                int(dept["unavailable_capacity"] or 0)
            )

            # Generate the standard bed identifiers.
            generated_numbers = {
                f"{prefix}-B{i:02d}"
                for i in range(1, total_capacity + 1)
            }

            # Include actual occupied beds assigned to this department.
            for bed_number, admission in occupied_map.items():

                if (
                    _normalize_department(
                        admission.get("department")
                    ) == department_key
                ):
                    generated_numbers.add(bed_number)

            # Include actual registered beds assigned to this department.
            # This preserves nonstandard identifiers in the registry.
            for record in status_records:

                if (
                    _normalize_department(
                        record.get("department")
                    ) == department_key
                ):
                    bed_number = _normalize_bed_number(
                        record.get("bed_number")
                    )

                    if bed_number:
                        generated_numbers.add(bed_number)

            department_beds = []

            # -----------------------------------------------------
            # Determine each bed's individual status
            # -----------------------------------------------------
            for bed_number in sorted(
                generated_numbers,
                key=_get_bed_sort_key
            ):

                admission = occupied_map.get(bed_number)

                override = status_map.get(
                    (department_key, bed_number)
                )

                # Admissions always take priority over overrides.
                if admission:
                    status = "Occupied"

                elif override:
                    override_status = str(
                        override.get("status") or ""
                    ).strip()

                    if override_status in VALID_BED_STATUSES:
                        status = override_status
                    else:
                        status = "Available"

                else:
                    status = "Available"

                department_beds.append({
                    "bed_number": bed_number,
                    "department": department,
                    "status": status,
                    "patient_name": (
                        admission.get("patient_name")
                        if admission else None
                    ),
                    "patient_id": (
                        admission.get("patient_id")
                        if admission else None
                    ),
                    "admission_id": (
                        admission.get("admission_id")
                        if admission else None
                    ),
                    "admitted_at": (
                        admission.get("admitted_at")
                        if admission else None
                    ),
                    "data_source": (
                        admission.get("data_source") or "LOCAL"
                        if admission else "LOCAL"
                    ),
                    "fhir_encounter_id": (
                        admission.get("fhir_encounter_id")
                        if admission else None
                    ),
                    "fhir_sync_status": (
                        admission.get("fhir_sync_status") or "PENDING"
                        if admission else None
                    ),
                    "fhir_last_synced_at": (
                        admission.get("fhir_last_synced_at")
                        if admission else None
                    ),
                    "updated_at": (
                        override.get("updated_at")
                        if override else None
                    ),
                    "updated_by": (
                        override.get("updated_by")
                        if override else None
                    ),
                })

            # -----------------------------------------------------
            # Reconcile individual beds with authoritative capacity
            # -----------------------------------------------------
            occupied_beds = [
                bed for bed in department_beds
                if bed["status"] == "Occupied"
            ]

            operational_available_beds = [
                bed for bed in department_beds
                if bed["status"] == "Available"
            ]

            # Admissions determine named occupied beds; reconcile any remaining
            # baseline occupied_capacity from department_resources as Occupied.
            surge_red = next(
                (
                    int(value)
                    for name, value in surge_reductions.items()
                    if name.strip().lower() == department_key
                ),
                0,
            )
            allowed_available = min(
                max(0, available_capacity - surge_red),
                len(operational_available_beds)
            )
            surge_held_count = max(0, min(surge_red, len(operational_available_beds) - allowed_available))

            remaining_occupied_needed = max(0, occupied_capacity - len(occupied_beds))
            for idx_b, bed in enumerate(operational_available_beds[allowed_available:]):
                if idx_b < surge_held_count:
                    bed["status"] = "Unavailable"
                    bed["surge_restricted"] = True
                elif remaining_occupied_needed > 0:
                    bed["status"] = "Occupied"
                    remaining_occupied_needed -= 1
                else:
                    bed["status"] = "Unavailable"

            _ = unavailable_capacity

            beds.extend(department_beds)

        return beds

    finally:
        conn.close()


def get_bed_board_last_updated():
    """
    Return the current local time for the board refresh indicator.

    This is a display refresh timestamp, not a database update time.
    """
    return datetime.now().astimezone().strftime("%H:%M:%S")
