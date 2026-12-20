"""
VitalOptima Patient Admission, Resource Allocation & Discharge Service
Provides ACID-compliant patient registration, safe bed allocation with concurrent conflict protection,
idempotency checking, transactional resource recalculation, bed release upon discharge, and cross-user data synchronization telemetry.
"""
import re
import os
import secrets
import threading
import sqlite3
from datetime import date, datetime, timedelta
from typing import Optional, Dict, Any, List, Set
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent

from config import DB_PATH, get_logger, utc_now, utc_now_naive, utc_now_str
from services.auth_service import (
    require_permission,
    log_audit_event,
    check_and_consume_rate_limit,
    validate_safe_text,
)

logger = get_logger(__name__)

# Global re-entrant lock to prevent race conditions during concurrent bed allocations in multi-threaded runtime
_ALLOCATION_LOCK = threading.RLock()

_PATIENT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,49}$")
_ADMISSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{1,49}$")
_BED_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{1,49}$")
_PATIENT_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9\s.'(),-]{1,149}$")
_SCRIPT_XSS_RE = re.compile(r"<\s*/?\s*script\b|javascript\s*:|on(?:load|error|click|mouse\w+)\s*=", re.IGNORECASE)
_NOTES_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

VALID_ADMISSION_TYPES = {"Emergency", "Elective", "Urgent", "Transfer"}
VALID_ISOLATION_TYPES = {"contact", "airborne"}
ISOLATION_RESTRICTED_DEPTS = {"ED Adult", "Day Surgery", "Main Theatre"}
VALID_GENDERS = {
    "male": "Male",
    "female": "Female",
    "other": "Other",
    "unknown": "Unknown",
}
MIN_PATIENT_AGE = 0
MAX_PATIENT_AGE = 120
MAX_CLINICAL_NOTES_LEN = 2000


def _validate_identifier(
    value: Any,
    field_name: str,
    pattern: re.Pattern,
    *,
    required: bool = True,
    uppercase: bool = True,
) -> Optional[str]:
    cleaned = validate_safe_text(value, field_name, required=required, min_len=2, max_len=50)
    if cleaned is None:
        return None
    if not pattern.fullmatch(cleaned):
        raise ValueError(
            f"{field_name} must be 2-50 alphanumeric characters (letters, digits, '_', '-', or '.')."
        )
    return cleaned.upper() if uppercase else cleaned


def _validate_age(age: Any) -> Optional[int]:
    if age is None:
        return None
    if isinstance(age, bool) or not isinstance(age, int):
        raise ValueError("Patient age must be a whole integer between 0 and 120.")
    if age < MIN_PATIENT_AGE or age > MAX_PATIENT_AGE:
        raise ValueError(f"Patient age must be between {MIN_PATIENT_AGE} and {MAX_PATIENT_AGE}.")
    return age


def _validate_gender(gender: Any) -> Optional[str]:
    if gender is None:
        return None
    cleaned = validate_safe_text(gender, "Gender", required=False, min_len=1, max_len=20)
    if cleaned is None:
        return None
    canonical = VALID_GENDERS.get(cleaned.lower())
    if not canonical:
        raise ValueError("Invalid gender selection. Allowed values: Male, Female, Other, Unknown.")
    return canonical


def _validate_notes(notes: Any, field_name: str = "Clinical notes") -> str:
    if notes is None:
        return ""
    if not isinstance(notes, str):
        raise ValueError(f"{field_name} must be a text value.")
    if "\x00" in notes or _NOTES_CTRL_RE.search(notes):
        raise ValueError(f"{field_name} contains unsupported control characters.")
    cleaned = notes.strip()
    if len(cleaned) > MAX_CLINICAL_NOTES_LEN:
        raise ValueError(f"{field_name} cannot exceed {MAX_CLINICAL_NOTES_LEN} characters.")
    if _SCRIPT_XSS_RE.search(cleaned):
        raise ValueError(f"{field_name} contains unsafe markup.")
    return cleaned


def _validate_iso_datetime(
    value: Any,
    field_name: str,
    *,
    default_now: bool = True,
    min_dt_str: Optional[str] = None,
) -> Optional[str]:
    """Validate and normalize date/datetime strings or objects against hospital bounds."""
    if value is None or (isinstance(value, str) and not value.strip()):
        if not default_now:
            return None
        return utc_now_str()

    if isinstance(value, bool) or isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be a valid ISO date or datetime string.")

    parsed: Optional[datetime] = None
    if isinstance(value, datetime):
        parsed = value.replace(tzinfo=None)
    elif isinstance(value, date):
        parsed = datetime(value.year, value.month, value.day)
    elif isinstance(value, str):
        raw = value.strip()
        if "\x00" in raw or len(raw) > 40:
            raise ValueError(f"{field_name} has an invalid date format.")
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M", "%Y-%m-%d"):
            try:
                parsed = datetime.strptime(raw, fmt)
                break
            except ValueError:
                continue
        if parsed is None:
            raise ValueError(
                f"{field_name} must be a valid calendar date/time in YYYY-MM-DD or YYYY-MM-DD HH:MM:SS format."
            )
    else:
        raise ValueError(f"{field_name} must be a valid date or datetime.")

    if parsed.year < 1900 or parsed > utc_now_naive() + timedelta(days=1):
        raise ValueError(f"{field_name} must fall between 1900-01-01 and 1 day from current UTC time.")

    if min_dt_str:
        try:
            min_parsed = datetime.strptime(str(min_dt_str)[:19], "%Y-%m-%d %H:%M:%S")
            if parsed < min_parsed:
                raise ValueError(f"{field_name} cannot be earlier than the admission timestamp ({min_dt_str}).")
        except ValueError as err:
            if "cannot be earlier" in str(err):
                raise

    return parsed.strftime("%Y-%m-%d %H:%M:%S")


def validate_patient_admission_inputs(
    *,
    patient_id: Any,
    patient_name: Any,
    department: Any,
    admission_type: Any,
    age: Any = None,
    gender: Any = None,
    bed_number: Any = None,
    clinical_notes: Any = None,
    idempotency_key: Any = None,
    admitted_at: Any = None,
    isolation_required: Any = False,
    isolation_type: Any = None,
) -> Dict[str, Any]:
    """Validate and sanitize all patient admission inputs against the PatientAdmission schema."""
    cleaned_patient_id = _validate_identifier(
        patient_id, "Patient Identifier (MRN / Patient ID)", _PATIENT_ID_RE, required=True, uppercase=True
    )
    cleaned_name = validate_safe_text(
        patient_name, "Patient Full Name", required=True, min_len=2, max_len=150
    )
    if not _PATIENT_NAME_RE.fullmatch(cleaned_name or ""):
        raise ValueError(
            "Patient Full Name must start with a letter and use only alphabetic characters, "
            "digits, spaces, '.', \"'\", '(', ')', ',', or '-'."
        )
    cleaned_dept = validate_safe_text(
        department, "Clinical Department", required=True, min_len=2, max_len=100
    )
    if not isinstance(admission_type, str) or admission_type.strip() not in VALID_ADMISSION_TYPES:
        raise ValueError(
            f"Invalid admission type '{admission_type}'. Must be one of {sorted(VALID_ADMISSION_TYPES)}."
        )
    cleaned_type = admission_type.strip()
    cleaned_age = _validate_age(age)
    cleaned_gender = _validate_gender(gender)
    cleaned_bed = _validate_identifier(
        bed_number, "Bed Number", _BED_ID_RE, required=False, uppercase=True
    )
    cleaned_idem = _validate_identifier(
        idempotency_key, "Idempotency / Admission ID", _ADMISSION_ID_RE, required=False, uppercase=False
    )
    cleaned_notes = _validate_notes(clinical_notes, "Clinical notes")
    normalized_admitted_at = _validate_iso_datetime(admitted_at, "Admission date", default_now=True)

    iso_req = bool(isolation_required)
    norm_iso_type: Optional[str] = None
    if iso_req or (isolation_type is not None and str(isolation_type).strip()):
        raw_iso = str(isolation_type or "contact").strip().lower()
        if raw_iso not in VALID_ISOLATION_TYPES:
            raise ValueError(
                f"Invalid isolation_type '{isolation_type}'. Must be one of {sorted(VALID_ISOLATION_TYPES)}."
            )
        norm_iso_type = raw_iso
        iso_req = True

    return {
        "patient_id": cleaned_patient_id,
        "patient_name": cleaned_name,
        "department": cleaned_dept,
        "admission_type": cleaned_type,
        "age": cleaned_age,
        "gender": cleaned_gender,
        "bed_number": cleaned_bed,
        "idempotency_key": cleaned_idem,
        "clinical_notes": cleaned_notes,
        "admitted_at": normalized_admitted_at,
        "isolation_required": iso_req,
        "isolation_type": norm_iso_type,
    }

BED_PREFIXES = {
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


_OPERATIONAL_CACHE_LOCK = threading.Lock()
_OPERATIONAL_CACHE_VERSION = 1
_OPERATIONAL_CACHED_FNS: List[Any] = []


def register_operational_cache(cached_fn: Any) -> Any:
    """Register a targeted @st.cache_data function cleared on operational DB mutations."""
    with _OPERATIONAL_CACHE_LOCK:
        if cached_fn not in _OPERATIONAL_CACHED_FNS:
            _OPERATIONAL_CACHED_FNS.append(cached_fn)
    return cached_fn


def get_operational_cache_version() -> int:
    """Return monotonic process-local cache epoch incremented on operational writes."""
    with _OPERATIONAL_CACHE_LOCK:
        return _OPERATIONAL_CACHE_VERSION


def get_sqlite_conn():
    raw_timeout = os.getenv("SQLITE_INTERACTIVE_TIMEOUT_SECONDS", "5.0")
    try:
        timeout_sec = max(0.5, min(30.0, float(raw_timeout)))
    except (TypeError, ValueError):
        timeout_sec = 5.0
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False, timeout=timeout_sec)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute(f"PRAGMA busy_timeout = {int(timeout_sec * 1000)}")
        conn.execute("PRAGMA journal_mode = WAL")
    except Exception:
        pass
    return conn


def invalidate_caches():
    """Invalidate only registered operational caches without wiping unrelated static/solver caches."""
    global _OPERATIONAL_CACHE_VERSION
    with _OPERATIONAL_CACHE_LOCK:
        _OPERATIONAL_CACHE_VERSION += 1
        targets = list(_OPERATIONAL_CACHED_FNS)
    for fn in targets:
        try:
            clear_fn = getattr(fn, "clear", None)
            if callable(clear_fn):
                clear_fn()
        except Exception as exc:
            logger.debug("Targeted cache clear skipped: %s", exc)


def bump_sync_version(entity_type: str = "global", actor: str = "system") -> int:
    """Bumps version counter and timestamp in hospital_data_sync for cross-session polling."""
    now_str = utc_now_str()
    new_version = 1

    # SQLite
    try:
        conn = get_sqlite_conn()
        cursor = conn.cursor()
        cursor.execute("SELECT version FROM hospital_data_sync WHERE entity_type = ?", (entity_type,))
        row = cursor.fetchone()
        if row:
            new_version = row["version"] + 1
            cursor.execute(
                "UPDATE hospital_data_sync SET version = ?, last_updated_at = ?, updated_by = ? WHERE entity_type = ?",
                (new_version, now_str, actor, entity_type)
            )
        else:
            cursor.execute(
                "INSERT INTO hospital_data_sync (entity_type, version, last_updated_at, updated_by) VALUES (?, ?, ?, ?)",
                (entity_type, 1, now_str, actor)
            )
            new_version = 1

        # Also touch 'global'
        if entity_type != "global":
            cursor.execute("""
                UPDATE hospital_data_sync 
                SET version = version + 1, last_updated_at = ?, updated_by = ? 
                WHERE entity_type = 'global'
            """, (now_str, actor))

        conn.commit()
        conn.close()
    except Exception as e:
        logger.warning("Error bumping sync version in SQLite: %s", e)

    # PostgreSQL
    try:
        from db.postgres import get_engine
        from sqlalchemy import text
        engine = get_engine()
        if engine is not None:
            with engine.begin() as pg_conn:
                pg_conn.execute(text("""
                    INSERT INTO hospital_data_sync (entity_type, version, last_updated_at, updated_by)
                    VALUES (:ent, 1, :now_ts, :actor)
                    ON CONFLICT (entity_type) 
                    DO UPDATE SET version = hospital_data_sync.version + 1, last_updated_at = :now_ts, updated_by = :actor;
                """), {"ent": entity_type, "now_ts": utc_now_naive(), "actor": actor})
    except Exception:
        pass

    invalidate_caches()
    return new_version


def get_sync_status(entity_type: str = "global") -> Dict[str, Any]:
    """Retrieves current sync version and timestamp to allow UI fragments to monitor data freshness."""
    try:
        conn = get_sqlite_conn()
        cursor = conn.cursor()
        cursor.execute("SELECT version, last_updated_at, updated_by FROM hospital_data_sync WHERE entity_type = ?", (entity_type,))
        row = cursor.fetchone()
        conn.close()
        if row:
            return {
                "version": row["version"],
                "last_updated_at": row["last_updated_at"],
                "updated_by": row["updated_by"]
            }
    except Exception:
        pass
    return {"version": 1, "last_updated_at": utc_now_str(), "updated_by": "system"}


def get_all_departments() -> List[Dict[str, Any]]:
    """Returns list of hospital departments and their bed resource baselines."""
    try:
        conn = get_sqlite_conn()
        cursor = conn.cursor()
        cursor.execute("""
            SELECT resource_id, resource_type, department, total_capacity,
                   unavailable_capacity, occupied_capacity, available_capacity
            FROM department_resources
            ORDER BY department ASC
        """)
        rows = [dict(r) for r in cursor.fetchall()]
        conn.close()
        if rows:
            return rows
    except Exception:
        pass

    # Fallback to CSV
    csv_path = PROJECT_ROOT / "data" / "department_resources.csv"
    if csv_path.exists():
        import pandas as pd
        df = pd.read_csv(csv_path)
        return df.to_dict(orient="records")
    return []


def get_occupied_bed_numbers(department: Optional[str] = None) -> Set[str]:
    """Returns set of all bed numbers currently assigned to active admissions."""
    occupied = set()
    try:
        conn = get_sqlite_conn()
        cursor = conn.cursor()
        if department:
            cursor.execute(
                "SELECT bed_number FROM patient_admissions WHERE status = 'Admitted' AND department = ? AND bed_number IS NOT NULL",
                (department,)
            )
        else:
            cursor.execute(
                "SELECT bed_number FROM patient_admissions WHERE status = 'Admitted' AND bed_number IS NOT NULL"
            )
        for r in cursor.fetchall():
            if r["bed_number"]:
                occupied.add(r["bed_number"].strip().upper())
        conn.close()
    except Exception as e:
        logger.warning("Error fetching occupied beds: %s", e)
    return occupied


def get_available_beds_for_department(
    department: str,
    actor_user: Optional[Dict[str, Any]] = None,
) -> List[str]:
    """Generates and returns available bed identifiers for a given clinical department."""
    require_permission("beds.view", actor_user)
    cleaned_dept = validate_safe_text(department, "Department", required=True, min_len=2, max_len=100)
    occupied = get_occupied_bed_numbers(cleaned_dept)

    # Get department capacity
    total = None
    canonical_dept = cleaned_dept
    for d in get_all_departments():
        if d["department"].lower() == cleaned_dept.lower():
            total = int(d["total_capacity"])
            canonical_dept = d["department"]
            break
    if total is None:
        raise ValueError(f"Department '{cleaned_dept}' does not exist in hospital resources.")
    department = canonical_dept
    pfx = BED_PREFIXES.get(department, department[:4].upper())

    available_list = []
    conn = get_sqlite_conn()
    try:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT UPPER(bed_number) FROM bed_status "
            "WHERE LOWER(department) = LOWER(?) "
            "AND status IN (?, ?, ?, ?, ?)",
            (
                department,
                "Maintenance",
                "EVS Cleaning",
                "Unavailable",
                "Blocked",
                "Occupied",
            )
        )
        override_beds = {
            str(r[0]).strip().upper() for r in cursor.fetchall() if r[0]
        }
        cursor.execute(
            "SELECT UPPER(bed_number) FROM bed_status "
            "WHERE LOWER(department) = LOWER(?)",
            (department,)
        )
        registered_beds = {
            str(r[0]).strip().upper() for r in cursor.fetchall() if r[0]
        }
        cursor.execute("""
            SELECT available_capacity FROM department_resources
            WHERE LOWER(department) = LOWER(?)
        """, (department,))
        resource_row = cursor.fetchone()
        if resource_row is None:
            raise ValueError(f"Department '{department}' does not exist in hospital resources.")
        effective_capacity = _surge_adjusted_capacity(
            cursor, department, int(resource_row["available_capacity"] or 0)
        )
    finally:
        conn.close()

    for i in range(1, total + 1):
        bed_id = f"{pfx}-B{i:02d}"
        if bed_id.upper() not in occupied and bed_id.upper() not in override_beds:
            available_list.append(bed_id)
    eligible = sorted(
        set(available_list) | (registered_beds - occupied - override_beds),
        key=lambda bed_id: (
            bed_id.rpartition("-B")[0],
            int(bed_id.rpartition("-B")[2])
            if bed_id.rpartition("-B")[2].isdigit()
            else float("inf"),
            bed_id,
        ),
    )
    return eligible[:effective_capacity]


def _surge_adjusted_capacity(cursor, department, available_capacity):
    cursor.execute("""
        SELECT is_active, capacity_reductions_json
        FROM surge_current_state
        WHERE id = 1
    """)
    state = cursor.fetchone()
    if not state or not state["is_active"]:
        return max(0, available_capacity)
    import json
    reductions = json.loads(state["capacity_reductions_json"] or "{}")
    reduction = next(
        (
            int(value)
            for name, value in reductions.items()
            if name.strip().lower() == department.strip().lower()
        ),
        0,
    )
    return max(0, available_capacity - reduction)


def _validate_bed_for_department(cursor, bed_number, department, total_capacity):
    """Validate a bed ID against generated or explicitly registered inventory."""
    cursor.execute("""
        SELECT department, status
        FROM bed_status
        WHERE UPPER(bed_number) = ?
    """, (bed_number,))
    override = cursor.fetchone()
    if override and override["department"].strip().lower() != department.strip().lower():
        raise ValueError(
            f"Bed '{bed_number}' belongs to '{override['department']}', "
            f"not '{department}'."
        )

    prefix = BED_PREFIXES.get(department, department[:4].upper()).upper()
    generated_bed = False
    if bed_number.startswith(f"{prefix}-B"):
        suffix = bed_number[len(prefix) + 2:]
        generated_bed = suffix.isdigit() and 1 <= int(suffix) <= int(total_capacity)
    department_bed = bed_number.startswith(f"{prefix}-") and len(bed_number) > len(prefix) + 1
    if not generated_bed and not override:
        for other_department, other_prefix in BED_PREFIXES.items():
            other_prefix = other_prefix.upper()
            if other_department.lower() == department.lower() or not bed_number.startswith(
                f"{other_prefix}-"
            ):
                continue
            cursor.execute("""
                SELECT department
                FROM department_resources
                WHERE LOWER(department) = LOWER(?)
            """, (other_department,))
            other_resource = cursor.fetchone()
            if other_resource:
                raise ValueError(
                    f"Bed '{bed_number}' belongs to '{other_resource['department']}', "
                    f"not '{department}'."
                )
    if not department_bed and not override:
        raise ValueError(
            f"Bed '{bed_number}' is not in the inventory for '{department}'."
        )

    if override and str(override["status"]).strip() in {
        "Maintenance", "EVS Cleaning", "Unavailable", "Blocked", "Occupied"
    }:
        raise ValueError(
            f"Bed '{bed_number}' is unavailable because it is marked "
            f"{override['status']}."
        )


def create_patient_admission(
    patient_id: str,
    patient_name: str,
    department: str,
    admission_type: str,
    age: Optional[int] = None,
    gender: Optional[str] = None,
    bed_number: Optional[str] = None,
    clinical_notes: Optional[str] = None,
    actor_user: Optional[Dict[str, Any]] = None,
    idempotency_key: Optional[str] = None,
    data_source: str = "LOCAL",
    fhir_encounter_id: Optional[str] = None,
    fhir_sync_status: str = "PENDING",
    origin: str = "LOCAL",
    admitted_at: Optional[Any] = None,
    isolation_required: bool = False,
    isolation_type: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Transactionally registers a new patient admission, allocates an available bed,
    updates department resource occupancy, and audits the operation.
    
    Security & Validation:
    - Enforces 'admissions.create' permission on actor_user.
    - Enforces persistent operation rate limits before DB writes.
    - Validates all input fields server-side against PatientAdmission schema.
    - Enforces clinical isolation bed designation when isolation_required=True.
    - Prevents concurrent race condition bed assignment using _ALLOCATION_LOCK and SQL checks.
    - Uses ACID transactions; rolls back everything on error.
    - Idempotency check prevents duplicate submissions.
    """
    # 1. Authorization & Rate Limiting Check (Backend Enforcement)
    require_permission("admissions.create", actor_user)
    actor_username = (actor_user.get("username", "system") if actor_user else "system").strip().lower()
    actor_role = actor_user.get("role", "ADMISSION_OFFICER") if actor_user else "ADMISSION_OFFICER"
    check_and_consume_rate_limit("admission_ops", actor_username, actor_role=actor_role)

    # 2. Strict Server-Side Input Validation (never reaches SQLite if invalid)
    validated = validate_patient_admission_inputs(
        patient_id=patient_id,
        patient_name=patient_name,
        department=department,
        admission_type=admission_type,
        age=age,
        gender=gender,
        bed_number=bed_number,
        clinical_notes=clinical_notes,
        idempotency_key=idempotency_key,
        admitted_at=admitted_at,
        isolation_required=isolation_required,
        isolation_type=isolation_type,
    )
    cleaned_patient_id = validated["patient_id"]
    cleaned_name = validated["patient_name"]
    cleaned_dept = validated["department"]
    admission_type = validated["admission_type"]
    age = validated["age"]
    gender = validated["gender"]
    cleaned_bed = validated["bed_number"]
    idempotency_key = validated["idempotency_key"]
    clinical_notes = validated["clinical_notes"]
    admitted_ts = validated["admitted_at"]
    iso_required = validated["isolation_required"]
    norm_iso_type = validated["isolation_type"]

    if iso_required and cleaned_dept in ISOLATION_RESTRICTED_DEPTS:
        raise ValueError(
            f"Department '{cleaned_dept}' cannot admit isolation-required ({norm_iso_type}) patients."
        )

    if iso_required:
        designated_iso_beds = get_designated_isolation_beds(norm_iso_type or "contact")
        if cleaned_bed:
            if cleaned_bed.upper() not in designated_iso_beds:
                raise ValueError(
                    f"Bed '{cleaned_bed}' is not designated for {norm_iso_type} isolation."
                )
        elif not designated_iso_beds:
            raise ValueError(
                f"No designated {norm_iso_type} isolation beds are configured in hospital policy."
            )
        iso_tag = f"[Isolation: {norm_iso_type}]"
        if iso_tag.lower() not in (clinical_notes or "").lower():
            clinical_notes = f"{iso_tag} {clinical_notes}".strip()

    # Thread-safe lock protects against simultaneous requests grabbing the same bed
    with _ALLOCATION_LOCK:
        conn = get_sqlite_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            cursor = conn.cursor()

            # 3. Idempotency Check (Prevent duplicate submission)
            if idempotency_key:
                cursor.execute(
                    "SELECT admission_id FROM patient_admissions WHERE admission_id = ?",
                    (idempotency_key,)
                )
                if cursor.fetchone():
                    conn.rollback()
                    conn.close()
                    raise ValueError(f"Admission request '{idempotency_key}' was already processed.")

            # Check if patient already has an active admission in hospital
            cursor.execute(
                "SELECT admission_id, department, bed_number FROM patient_admissions WHERE patient_id = ? AND status = 'Admitted'",
                (cleaned_patient_id,)
            )
            active_existing = cursor.fetchone()
            if active_existing:
                conn.rollback()
                conn.close()
                raise ValueError(
                    f"Patient {cleaned_patient_id} already has an active admission ({active_existing['admission_id']}) in {active_existing['department']} (Bed: {active_existing['bed_number']})."
                )

            # 4. Department & Bed Verification
            cursor.execute(
                "SELECT * FROM department_resources WHERE LOWER(department) = LOWER(?)",
                (cleaned_dept,)
            )
            dept_row = cursor.fetchone()
            if not dept_row:
                conn.rollback()
                conn.close()
                raise ValueError(f"Department '{cleaned_dept}' does not exist in hospital resource registry.")
            cleaned_dept = dept_row["department"]

            avail_cap = dept_row["available_capacity"]
            occ_cap = dept_row["occupied_capacity"]
            tot_cap = dept_row["total_capacity"]
            unavail_cap = dept_row["unavailable_capacity"]

            if _surge_adjusted_capacity(cursor, cleaned_dept, int(avail_cap)) <= 0:
                conn.rollback()
                conn.close()
                raise ValueError(
                    f"Department '{cleaned_dept}' has no admission capacity "
                    "after active surge restrictions."
                )

            # If bed number specified, check availability
            if cleaned_bed:
                _validate_bed_for_department(
                    cursor, cleaned_bed, cleaned_dept, tot_cap
                )
                cursor.execute(
                    "SELECT admission_id, patient_name FROM patient_admissions WHERE UPPER(bed_number) = ? AND status = 'Admitted'",
                    (cleaned_bed,)
                )
                bed_conflict = cursor.fetchone()
                if bed_conflict:
                    conn.rollback()
                    conn.close()
                    raise ValueError(
                        f"Bed '{cleaned_bed}' is already occupied by active patient '{bed_conflict['patient_name']}' ({bed_conflict['admission_id']})."
                    )

            # 5. Generate Unique Admission ID
            today_str = utc_now().strftime("%Y%m%d%H%M%S")
            rand_suffix = secrets.token_hex(4).upper()
            admission_id = idempotency_key or f"ADM-{today_str}-{rand_suffix}"
            now_ts = utc_now_str()
            admitted_ts = admitted_ts or now_ts

            # 6. Insert Admission Record
            src_val = (data_source or "LOCAL").strip().upper()
            sync_val = (fhir_sync_status or "PENDING").strip().upper()
            cursor.execute("""
                INSERT INTO patient_admissions (
                    admission_id, patient_id, patient_name, age, gender, department,
                    admission_type, status, bed_number, admitted_at, discharged_at,
                    admitted_by, discharged_by, clinical_notes, data_source,
                    fhir_encounter_id, fhir_sync_status, fhir_last_synced_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                admission_id, cleaned_patient_id, cleaned_name, age, gender, cleaned_dept,
                admission_type, "Admitted", cleaned_bed, admitted_ts, None,
                actor_username, None, clinical_notes or "", src_val,
                fhir_encounter_id, sync_val, now_ts if sync_val == "SYNCED" else None, now_ts
            ))

            # 7. Update Department Resource Capacities (Authoritative recalculation)
            new_occupied = occ_cap + 1
            new_available = max(0, tot_cap - unavail_cap - new_occupied)
            cursor.execute("""
                UPDATE department_resources
                SET occupied_capacity = ?, available_capacity = ?, updated_at = ?
                WHERE resource_id = ?
            """, (new_occupied, new_available, now_ts, dept_row["resource_id"]))

            from services.surge_service import record_operational_capacity_change
            surge_updated = record_operational_capacity_change(
                cursor,
                "ADMISSION_DURING_SURGE",
                actor_user,
                {
                    cleaned_dept: {
                        "occupied_before": int(occ_cap),
                        "occupied_after": int(new_occupied),
                        "available_before": int(avail_cap),
                        "available_after": int(new_available),
                    }
                },
            )

            # Commit Transaction
            conn.commit()
            conn.close()

            # 8. Record Immutable Audit Event (use admission_id, never log raw patient PII/MRN)
            log_audit_event(
                actor_username=actor_username,
                actor_role=actor_role,
                action="admissions.create",
                target_id=admission_id,
                target_type="admission",
                status="SUCCESS",
                details=f"Admission recorded for {cleaned_dept}, Bed: {cleaned_bed or 'Unassigned'}"
            )

            # 9. Trigger Cross-User Data Sync & Outbox Journaling
            bump_sync_version("admissions", actor=actor_username)
            bump_sync_version("resources", actor=actor_username)
            if surge_updated:
                bump_sync_version("surge", actor=actor_username)
                try:
                    from db.database import sync_pending_outbox
                    sync_pending_outbox()
                except Exception as e_outbox:
                    logger.debug("Surge outbox sync notice: %s", e_outbox)
            try:
                from db.database import record_sync_outbox, sync_pending_outbox
                record_sync_outbox(
                    entity_type="admissions",
                    entity_id=admission_id,
                    operation="INSERT",
                    payload={
                        "admission_id": admission_id,
                        "patient_id": cleaned_patient_id,
                        "patient_name": cleaned_name,
                        "age": age,
                        "gender": gender,
                        "department": cleaned_dept,
                        "admission_type": admission_type,
                        "status": "Admitted",
                        "bed_number": cleaned_bed,
                        "admitted_at": admitted_ts,
                        "admitted_by": actor_username,
                        "clinical_notes": clinical_notes or ""
                    }
                )
                record_sync_outbox(
                    entity_type="resources",
                    entity_id=f"{admission_id}-RES",
                    operation="UPDATE",
                    payload={
                        "department": cleaned_dept,
                        "occupied_capacity": new_occupied,
                        "available_capacity": new_available,
                    }
                )
                sync_pending_outbox()
            except Exception as e_outbox:
                logger.debug("Outbox sync notice: %s", e_outbox)

            # 10. Queue Outbound HL7 FHIR Sync (only for local admissions; prevents FHIR loop)
            if origin != "FHIR":
                try:
                    from services.fhir_sync_service import enqueue_fhir_sync_operation
                    enqueue_fhir_sync_operation(
                        local_record_id=admission_id,
                        fhir_resource_id=fhir_encounter_id,
                        resource_type="Encounter",
                        operation_type="CREATE",
                        sync_direction="OUTBOUND",
                        origin=origin,
                        payload={
                            "admission_id": admission_id,
                            "patient_id": cleaned_patient_id,
                            "patient_name": cleaned_name,
                            "gender": gender,
                            "department": cleaned_dept,
                            "bed_number": cleaned_bed,
                            "admission_type": admission_type,
                        },
                    )
                except Exception as e_fhir:
                    logger.debug("FHIR queue notice: %s", e_fhir)

            return {
                "success": True,
                "admission_id": admission_id,
                "patient_id": cleaned_patient_id,
                "patient_name": cleaned_name,
                "department": cleaned_dept,
                "bed_number": cleaned_bed,
                "status": "Admitted",
                "data_source": src_val,
                "fhir_encounter_id": fhir_encounter_id,
                "fhir_sync_status": sync_val,
                "admitted_at": admitted_ts,
                "isolation_required": iso_required,
                "isolation_type": norm_iso_type,
                "updated_department_capacity": {
                    "total": tot_cap,
                    "occupied": new_occupied,
                    "available": new_available
                }
            }

        except sqlite3.IntegrityError as e:
            try:
                conn.rollback()
                conn.close()
            except Exception:
                pass
            err_msg = str(e)
            if "idx_active_bed_occupancy" in err_msg or "UNIQUE constraint failed" in err_msg:
                user_msg = f"Bed '{cleaned_bed}' was just claimed by a concurrent admission request. Please select another available bed."
            else:
                user_msg = f"Database integrity violation during admission: {err_msg}"
            log_audit_event(
                actor_username=actor_username,
                actor_role=actor_role,
                action="admissions.create",
                target_id=cleaned_dept,
                target_type="admission",
                status="CONFLICT",
                details=f"Admission conflict in {cleaned_dept} (Bed: {cleaned_bed or 'Unassigned'})"
            )
            raise ValueError(user_msg) from e
        except Exception as e:
            try:
                conn.rollback()
                conn.close()
            except Exception:
                pass
            log_audit_event(
                actor_username=actor_username,
                actor_role=actor_role,
                action="admissions.create",
                target_id=cleaned_dept,
                target_type="admission",
                status="FAILED",
                details=f"Admission rejected in {cleaned_dept} ({type(e).__name__})"
            )
            raise e


def discharge_patient(
    admission_id: str,
    discharge_notes: Optional[str] = None,
    actor_user: Optional[Dict[str, Any]] = None,
    origin: str = "LOCAL",
    discharged_at: Optional[Any] = None,
) -> Dict[str, Any]:
    """
    Transactionally discharges a patient, releases their allocated bed,
    recalculates department resource availability, and records the audit trail.
    
    Security & Validation:
    - Enforces 'admissions.discharge' permission on actor_user.
    - Enforces persistent operation rate limits before DB writes.
    - Validates admission_id, discharge_notes, and discharged_at date.
    - Prevents double-discharge of already discharged patients.
    - Preserves historical records (does not delete).
    """
    require_permission("admissions.discharge", actor_user)
    actor_username = (actor_user.get("username", "system") if actor_user else "system").strip().lower()
    actor_role = actor_user.get("role", "ADMISSION_OFFICER") if actor_user else "ADMISSION_OFFICER"
    check_and_consume_rate_limit("admission_ops", actor_username, actor_role=actor_role)

    clean_adm_id = _validate_identifier(
        admission_id, "Admission ID", _ADMISSION_ID_RE, required=True, uppercase=False
    )
    clean_notes = _validate_notes(discharge_notes, "Discharge notes")
    _validate_iso_datetime(discharged_at, "Discharge date", default_now=True)

    with _ALLOCATION_LOCK:
        conn = get_sqlite_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            cursor = conn.cursor()

            cursor.execute("SELECT * FROM patient_admissions WHERE admission_id = ?", (clean_adm_id,))
            admission = cursor.fetchone()
            if not admission:
                conn.rollback()
                conn.close()
                raise ValueError(f"Admission record '{clean_adm_id}' not found.")

            if admission["status"] == "Discharged":
                conn.rollback()
                conn.close()
                raise ValueError(f"Admission '{clean_adm_id}' is already discharged on {admission['discharged_at']}.")

            now_ts = utc_now_str()
            discharge_ts = (
                _validate_iso_datetime(
                    discharged_at,
                    "Discharge date",
                    default_now=False,
                    min_dt_str=admission["admitted_at"],
                )
                if discharged_at is not None and (not isinstance(discharged_at, str) or discharged_at.strip())
                else now_ts
            )
            dept_name = admission["department"]
            bed_num = admission["bed_number"]

            # Update admission record to Discharged
            cursor.execute("""
                UPDATE patient_admissions
                SET status = 'Discharged', discharged_at = ?, discharged_by = ?,
                    clinical_notes = clinical_notes || ?, updated_at = ?
                WHERE admission_id = ?
            """, (
                discharge_ts, actor_username,
                f"\n[Discharge Summary {discharge_ts}]: {clean_notes}" if clean_notes else "",
                now_ts, clean_adm_id
            ))

            # Update Department Resource Capacities (Release 1 occupied bed)
            cursor.execute(
                "SELECT * FROM department_resources WHERE LOWER(department) = LOWER(?)",
                (dept_name,)
            )
            dept_row = cursor.fetchone()
            if dept_row:
                occupied_before = int(dept_row["occupied_capacity"])
                available_before = int(dept_row["available_capacity"])
                new_occ = max(0, dept_row["occupied_capacity"] - 1)
                new_avail = max(0, dept_row["total_capacity"] - dept_row["unavailable_capacity"] - new_occ)
                cursor.execute("""
                    UPDATE department_resources
                    SET occupied_capacity = ?, available_capacity = ?, updated_at = ?
                    WHERE resource_id = ?
                """, (new_occ, new_avail, now_ts, dept_row["resource_id"]))
                capacity_changes = {
                    dept_name: {
                        "occupied_before": occupied_before,
                        "occupied_after": int(new_occ),
                        "available_before": available_before,
                        "available_after": int(new_avail),
                    }
                }
            else:
                capacity_changes = {}

            from services.surge_service import record_operational_capacity_change
            surge_updated = record_operational_capacity_change(
                cursor,
                "DISCHARGE_DURING_SURGE",
                actor_user,
                capacity_changes,
            )

            conn.commit()
            conn.close()

            # Record Audit Event
            log_audit_event(
                actor_username=actor_username,
                actor_role=actor_role,
                action="admissions.discharge",
                target_id=clean_adm_id,
                target_type="admission",
                status="SUCCESS",
                details=f"Discharge recorded from {dept_name}. Bed {bed_num} released."
            )

            # Trigger Data Sync & Outbox Journaling
            bump_sync_version("admissions", actor=actor_username)
            bump_sync_version("resources", actor=actor_username)
            if surge_updated:
                bump_sync_version("surge", actor=actor_username)
            try:
                from db.database import record_sync_outbox, sync_pending_outbox
                record_sync_outbox(
                    entity_type="admissions",
                    entity_id=clean_adm_id,
                    operation="UPDATE",
                    payload={
                        "admission_id": clean_adm_id,
                        "status": "Discharged",
                        "discharged_at": discharge_ts,
                        "discharged_by": actor_username,
                        "discharge_notes": clean_notes
                    }
                )
                if dept_row:
                    record_sync_outbox(
                        entity_type="resources",
                        entity_id=f"{clean_adm_id}-RES",
                        operation="UPDATE",
                        payload={
                            "department": dept_name,
                            "occupied_capacity": new_occ,
                            "available_capacity": new_avail,
                        }
                    )
                sync_pending_outbox()
            except Exception as e_outbox:
                logger.debug("Outbox sync notice: %s", e_outbox)

            # Queue Outbound HL7 FHIR Encounter=finished update (skip if originated from FHIR)
            if origin != "FHIR":
                try:
                    from services.fhir_sync_service import enqueue_fhir_sync_operation
                    enc_id = admission["fhir_encounter_id"] if "fhir_encounter_id" in admission.keys() else None
                    enqueue_fhir_sync_operation(
                        local_record_id=admission_id,
                        fhir_resource_id=enc_id,
                        resource_type="Encounter",
                        operation_type="UPDATE",
                        sync_direction="OUTBOUND",
                        origin=origin,
                        payload={
                            "admission_id": admission_id,
                            "status": "Discharged",
                            "discharged_at": now_ts,
                        },
                    )
                except Exception as e_fhir:
                    logger.debug("FHIR discharge queue notice: %s", e_fhir)

            return {
                "success": True,
                "admission_id": clean_adm_id,
                "patient_name": admission["patient_name"],
                "department": dept_name,
                "released_bed": bed_num,
                "discharged_at": discharge_ts
            }

        except Exception as e:
            try:
                conn.rollback()
                conn.close()
            except Exception:
                pass
            log_audit_event(
                actor_username=actor_username,
                actor_role=actor_role,
                action="admissions.discharge",
                target_id=clean_adm_id,
                target_type="admission",
                status="FAILED",
                details=f"Discharge failed: {str(e)}"
            )
            raise e


def transfer_patient(
    admission_id: str,
    target_department: str,
    target_bed_number: str,
    transfer_notes: Optional[str] = None,
    actor_user: Optional[Dict[str, Any]] = None
) -> Dict[str, Any]:
    """Transfer an active patient to a department and bed within one atomic transaction."""
    require_permission("admissions.update", actor_user)
    actor_username = (actor_user.get("username", "system") if actor_user else "system").strip().lower()
    actor_role = actor_user.get("role", "ADMISSION_OFFICER") if actor_user else "ADMISSION_OFFICER"
    check_and_consume_rate_limit("admission_ops", actor_username, actor_role=actor_role)

    admission_id = _validate_identifier(
        admission_id, "Admission ID", _ADMISSION_ID_RE, required=True, uppercase=False
    )
    target_department = validate_safe_text(
        target_department, "Target department", required=True, min_len=2, max_len=100
    )
    target_bed_number = _validate_identifier(
        target_bed_number, "Target bed", _BED_ID_RE, required=True, uppercase=True
    )
    transfer_notes = _validate_notes(transfer_notes, "Transfer notes")

    with _ALLOCATION_LOCK:
        conn = get_sqlite_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            cursor = conn.cursor()

            cursor.execute(
                "SELECT * FROM patient_admissions WHERE admission_id = ?",
                (admission_id,)
            )
            admission = cursor.fetchone()
            if not admission:
                raise ValueError(f"Admission record '{admission_id}' not found.")
            if admission["status"] != "Admitted":
                raise ValueError("Only active admitted patients can be transferred.")

            cursor.execute(
                "SELECT * FROM department_resources WHERE LOWER(department) = LOWER(?)",
                (target_department,)
            )
            target_resource = cursor.fetchone()
            if not target_resource:
                raise ValueError(
                    f"Department '{target_department}' does not exist in the resource registry."
                )
            target_department = target_resource["department"]

            _validate_bed_for_department(
                cursor,
                target_bed_number,
                target_department,
                target_resource["total_capacity"],
            )

            cursor.execute(
                "SELECT admission_id, patient_name FROM patient_admissions "
                "WHERE UPPER(bed_number) = ? AND status = 'Admitted'",
                (target_bed_number,)
            )
            conflict = cursor.fetchone()
            if conflict and conflict["admission_id"] != admission_id:
                raise ValueError(
                    f"Bed '{target_bed_number}' is already occupied by "
                    f"'{conflict['patient_name']}' ({conflict['admission_id']})."
                )

            if _surge_adjusted_capacity(
                cursor,
                target_department,
                int(target_resource["available_capacity"]),
            ) <= 0:
                raise ValueError(
                    f"Department '{target_department}' has no transfer capacity "
                    "after active surge restrictions."
                )

            now_ts = utc_now_str()
            previous_department = admission["department"]
            previous_bed = admission["bed_number"]

            cursor.execute("""
                UPDATE patient_admissions
                SET department = ?, bed_number = ?, admission_type = ?,
                    clinical_notes = clinical_notes || ?, updated_at = ?
                WHERE admission_id = ?
            """, (
                target_department,
                target_bed_number,
                "Transfer",
                f"\n[Transfer {now_ts}] {previous_department}/{previous_bed} -> "
                f"{target_department}/{target_bed_number}: {transfer_notes or ''}",
                now_ts,
                admission_id
            ))

            capacity_changes = {}
            for department in {previous_department, target_department}:
                cursor.execute(
                    "SELECT * FROM department_resources WHERE LOWER(department) = LOWER(?)",
                    (department,)
                )
                resource = cursor.fetchone()
                if not resource:
                    continue
                cursor.execute(
                    "SELECT COUNT(*) AS occupied FROM patient_admissions "
                    "WHERE status = 'Admitted' AND LOWER(department) = LOWER(?)",
                    (department,)
                )
                occupied = int(cursor.fetchone()["occupied"])
                available_before = int(resource["available_capacity"])
                available = max(
                    0,
                    int(resource["total_capacity"])
                    - int(resource["unavailable_capacity"])
                    - occupied
                )
                cursor.execute("""
                    UPDATE department_resources
                    SET occupied_capacity = ?, available_capacity = ?
                    WHERE LOWER(department) = LOWER(?)
                """, (occupied, available, department))
                capacity_changes[department] = {
                    "occupied_before": int(resource["occupied_capacity"]),
                    "occupied_after": occupied,
                    "available_before": available_before,
                    "available_after": available,
                }

            from services.surge_service import record_operational_capacity_change
            surge_updated = record_operational_capacity_change(
                cursor,
                "TRANSFER_DURING_SURGE",
                actor_user,
                capacity_changes,
            )

            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

        log_audit_event(
            actor_username=actor_username,
            actor_role=actor_role,
            action="admissions.update",
            target_id=admission_id,
            target_type="transfer",
            status="SUCCESS",
            details=(
                f"Patient transfer recorded from {previous_department}/{previous_bed} "
                f"to {target_department}/{target_bed_number}"
            )
        )
        bump_sync_version("admissions", actor=actor_username)
        bump_sync_version("resources", actor=actor_username)
        if surge_updated:
            bump_sync_version("surge", actor=actor_username)
            try:
                from db.database import sync_pending_outbox
                sync_pending_outbox()
            except Exception as e_outbox:
                logger.debug("Surge outbox sync notice: %s", e_outbox)

        return {
            "success": True,
            "admission_id": admission_id,
            "patient_name": admission["patient_name"],
            "previous_department": previous_department,
            "previous_bed": previous_bed,
            "department": target_department,
            "bed_number": target_bed_number,
            "status": "Admitted",
            "transferred_at": now_ts
        }


def _validate_read_limit(limit: Any) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 or limit > 1000:
        raise ValueError("Query limit must be an integer between 1 and 1000.")
    return limit


_ADMISSION_PROJECTION_COLS = """
    id, admission_id, patient_id, patient_name, age, gender, department,
    admission_type, status, bed_number, admitted_at, discharged_at,
    admitted_by, discharged_by, clinical_notes, data_source,
    fhir_encounter_id, fhir_sync_status, fhir_last_synced_at, updated_at
"""

_NURSE_UNIT_SCOPE_MAP: Dict[str, Set[str]] = {
    "icu": {"Medical ICU", "Surgical ICU", "CICU", "Step-Down", "Intermediate Care"},
    "critical care / icu": {"Medical ICU", "Surgical ICU", "CICU", "Step-Down", "Intermediate Care"},
    "emergency": {"ED Adult", "ED Pediatric", "ED Resuscitation", "Medicine"},
    "emergency medicine": {"ED Adult", "ED Pediatric", "ED Resuscitation", "Medicine"},
    "general ward": {"Medicine", "Surgery", "Orthopedics", "Pediatrics", "Obstetrics"},
    "internal medicine": {"Medicine"},
    "surgical services": {"Surgery", "Day Surgery", "Main Theatre", "Orthopedics"},
}


def _mask_patient_id(patient_id: Any) -> str:
    raw = str(patient_id or "").strip()
    if len(raw) <= 3:
        return "***"
    return f"***-{raw[-3:]}"


def _mask_patient_name_initials(name: Any) -> str:
    parts = [p for p in str(name or "").strip().split() if p]
    if not parts:
        return "Protected Patient"
    if len(parts) == 1:
        return f"{parts[0][0].upper()}."
    return f"{parts[0][0].upper()}. {parts[-1]}"


def _resolve_nurse_departments(actor_dept: str) -> Set[str]:
    norm = str(actor_dept or "").strip().lower()
    if not norm or norm in {"hospital", "nursing", "all"}:
        return set()
    if norm in _NURSE_UNIT_SCOPE_MAP:
        return _NURSE_UNIT_SCOPE_MAP[norm]
    return {str(actor_dept).strip()}


def _scope_admission_records(
    rows: List[Dict[str, Any]],
    actor_user: Optional[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """
    Apply least-privilege role-based field projection and ward scoping on admission records.
    Preserves full workflow fields for ADMIN and ADMISSION_OFFICER, while redacting
    unrestricted identifiers and clinical notes for DOCTOR and NURSE roles.
    """
    role = str((actor_user or {}).get("role") or "").strip().upper()
    actor_dept = str((actor_user or {}).get("department") or "").strip()

    if role in {"ADMIN", "ADMISSION_OFFICER"}:
        return rows

    scoped: List[Dict[str, Any]] = []
    if role == "DOCTOR":
        for row in rows:
            item = {
                "admission_id": row.get("admission_id"),
                "patient_id": _mask_patient_id(row.get("patient_id")),
                "patient_name": row.get("patient_name"),
                "age": row.get("age"),
                "gender": row.get("gender"),
                "department": row.get("department"),
                "admission_type": row.get("admission_type"),
                "status": row.get("status"),
                "bed_number": row.get("bed_number"),
                "admitted_at": row.get("admitted_at"),
                "discharged_at": row.get("discharged_at"),
                "clinical_notes": (
                    row.get("clinical_notes")
                    if actor_dept and actor_dept.lower() in str(row.get("department", "")).lower()
                    else "[Restricted to Attending Unit]"
                ),
                "data_source": row.get("data_source"),
                "fhir_sync_status": row.get("fhir_sync_status"),
                "updated_at": row.get("updated_at"),
            }
            scoped.append(item)
        return scoped

    if role == "NURSE":
        allowed_depts = {d.lower() for d in _resolve_nurse_departments(actor_dept)}
        for row in rows:
            rec_dept = str(row.get("department") or "").strip()
            if allowed_depts and rec_dept.lower() not in allowed_depts:
                continue
            scoped.append({
                "admission_id": row.get("admission_id"),
                "patient_id": _mask_patient_id(row.get("patient_id")),
                "patient_name": _mask_patient_name_initials(row.get("patient_name")),
                "age": row.get("age"),
                "gender": row.get("gender"),
                "department": rec_dept,
                "admission_type": row.get("admission_type"),
                "status": row.get("status"),
                "bed_number": row.get("bed_number"),
                "admitted_at": row.get("admitted_at"),
                "discharged_at": row.get("discharged_at"),
                "clinical_notes": "[Protected — Nursing Care Scope]",
            })
        return scoped

    return []


def get_active_admissions(
    department_filter: Optional[str] = None,
    limit: int = 200,
    actor_user: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Retrieves permitted active patient admissions with role-based scoping."""
    require_permission("admissions.view", actor_user)
    safe_limit = _validate_read_limit(limit)
    safe_dept = (
        validate_safe_text(department_filter, "Department filter", required=False, min_len=2, max_len=100)
        if department_filter is not None
        else None
    )
    try:
        conn = get_sqlite_conn()
        cursor = conn.cursor()
        if safe_dept and safe_dept != "All Departments":
            cursor.execute(f"""
                SELECT {_ADMISSION_PROJECTION_COLS} FROM patient_admissions
                WHERE status = 'Admitted' AND department = ?
                ORDER BY admitted_at DESC LIMIT ?
            """, (safe_dept, safe_limit))
        else:
            cursor.execute(f"""
                SELECT {_ADMISSION_PROJECTION_COLS} FROM patient_admissions
                WHERE status = 'Admitted'
                ORDER BY admitted_at DESC LIMIT ?
            """, (safe_limit,))
        rows = [dict(r) for r in cursor.fetchall()]
        conn.close()
        return _scope_admission_records(rows, actor_user)
    except Exception as e:
        logger.warning("Error fetching active admissions: %s", e)
        return []


def get_all_admission_history(
    limit: int = 200,
    actor_user: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Retrieves permitted historical admission and discharge records with role scoping."""
    require_permission("admissions.view", actor_user)
    safe_limit = _validate_read_limit(limit)
    try:
        conn = get_sqlite_conn()
        cursor = conn.cursor()
        cursor.execute(
            f"SELECT {_ADMISSION_PROJECTION_COLS} FROM patient_admissions ORDER BY admitted_at DESC LIMIT ?",
            (safe_limit,),
        )
        rows = [dict(r) for r in cursor.fetchall()]
        conn.close()
        return _scope_admission_records(rows, actor_user)
    except Exception as e:
        logger.warning("Error fetching admission history: %s", e)
        return []


def get_operational_admission_summary(
    actor_user: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Return aggregated departmental admission counts without any individual patient identifiers
    or clinical notes. Used by HOSPITAL_OPERATIONS_MANAGER, DOCTOR, and ADMIN.
    """
    try:
        require_permission("admissions.view_summary", actor_user)
    except Exception:
        require_permission("admissions.view", actor_user)

    conn = get_sqlite_conn()
    try:
        cur = conn.cursor()
        cur.execute("""
            SELECT department,
                   COUNT(*) AS active_patients,
                   SUM(CASE WHEN admission_type = 'Emergency' THEN 1 ELSE 0 END) AS emergency_cases,
                   SUM(CASE WHEN admission_type = 'Urgent' THEN 1 ELSE 0 END) AS urgent_cases,
                   SUM(CASE WHEN admission_type = 'Elective' THEN 1 ELSE 0 END) AS elective_cases
            FROM patient_admissions
            WHERE status = 'Admitted'
            GROUP BY department
            ORDER BY active_patients DESC, department ASC
        """)
        by_dept = [dict(r) for r in cur.fetchall()]
        total_active = sum(int(r.get("active_patients") or 0) for r in by_dept)
        return {
            "total_active_admissions": total_active,
            "by_department": by_dept,
            "privacy_mode": "aggregated_only",
        }
    finally:
        conn.close()


_DEFAULT_DEPT_LOS_HOURS: Dict[str, float] = {
    "Day Surgery": 8.0,
    "ED Adult": 6.0,
    "ED Pediatric": 6.0,
    "ED Resuscitation": 10.0,
    "Observation": 18.0,
    "Step-Down": 48.0,
    "Intermediate Care": 48.0,
    "Telemetry": 60.0,
    "Medicine": 72.0,
    "Surgery": 72.0,
    "Orthopedics": 72.0,
    "Pediatrics": 60.0,
    "Obstetrics": 60.0,
    "Medical ICU": 120.0,
    "Surgical ICU": 120.0,
    "CICU": 120.0,
}

_ADMISSION_TYPE_LOS_MULT: Dict[str, float] = {
    "Elective": 0.85,
    "Urgent": 1.0,
    "Emergency": 1.05,
    "Transfer": 1.15,
}

_POSITIVE_DISCHARGE_CUES = (
    "discharge",
    "step-down",
    "stable",
    "afebrile",
    "ambulat",
    "ready",
    "routine",
    "observation",
    "clearing",
    "home",
)

_NEGATIVE_DISCHARGE_CUES = (
    "critical",
    "ventilator",
    "intubat",
    "sepsis",
    "unstable",
    "isolation",
    "icu",
    "pending surgery",
    "shock",
)


def _parse_ts_naive(ts_val: Any) -> Optional[datetime]:
    if not ts_val:
        return None
    raw = str(ts_val).strip()[:19]
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw, fmt)
        except ValueError:
            continue
    return None


def get_six_hour_discharge_predictions() -> Dict[str, Any]:
    """
    Return a planning-only six-hour discharge forecast combining historical census
    discharge velocity with patient-specific readiness evidence (cohort LOS progress,
    department acuity profile, and clinical notes signals). Never mutates occupancy.
    """
    conn = get_sqlite_conn()
    try:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT discharges
            FROM hospital_census_daily
            WHERE discharges IS NOT NULL
            ORDER BY date DESC
            LIMIT 7
        """)
        values = [int(r["discharges"] or 0) for r in cursor.fetchall()]

        cursor.execute("""
            SELECT department, admission_type, admitted_at, discharged_at
            FROM patient_admissions
            WHERE status = 'Discharged' AND admitted_at IS NOT NULL AND discharged_at IS NOT NULL
            ORDER BY discharged_at DESC
            LIMIT 500
        """)
        discharged_rows = [dict(r) for r in cursor.fetchall()]

        cursor.execute(
            "SELECT admission_id, patient_id, patient_name, department, admission_type, "
            "age, bed_number, admitted_at, clinical_notes "
            "FROM patient_admissions "
            "WHERE status = 'Admitted' AND bed_number IS NOT NULL "
            "ORDER BY admitted_at ASC"
        )
        admitted_rows = [dict(r) for r in cursor.fetchall()]
        active_count = len(admitted_rows)
    finally:
        conn.close()

    # Build empirical cohort LOS benchmarks from completed discharges
    cohort_los: Dict[tuple[str, str], List[float]] = {}
    dept_los: Dict[str, List[float]] = {}
    for row in discharged_rows:
        t_adm = _parse_ts_naive(row.get("admitted_at"))
        t_dis = _parse_ts_naive(row.get("discharged_at"))
        if t_adm and t_dis and t_dis >= t_adm:
            los_h = (t_dis - t_adm).total_seconds() / 3600.0
            if 0.5 <= los_h <= 2400.0:
                dept_k = str(row.get("department") or "").strip()
                type_k = str(row.get("admission_type") or "").strip()
                cohort_los.setdefault((dept_k, type_k), []).append(los_h)
                dept_los.setdefault(dept_k, []).append(los_h)

    now_dt = utc_now_naive()
    scored_candidates: List[Dict[str, Any]] = []
    for row in admitted_rows:
        dept = str(row.get("department") or "Medicine").strip()
        adm_type = str(row.get("admission_type") or "Emergency").strip()
        notes = str(row.get("clinical_notes") or "").lower()

        t_adm = _parse_ts_naive(row.get("admitted_at"))
        elapsed_h = max(0.0, (now_dt - t_adm).total_seconds() / 3600.0) if t_adm else 0.0

        cohort_samples = cohort_los.get((dept, adm_type), [])
        dept_samples = dept_los.get(dept, [])
        if len(cohort_samples) >= 3:
            expected_los_h = sum(cohort_samples) / len(cohort_samples)
            los_source = f"{dept} ({adm_type}) empirical LOS ({len(cohort_samples)} cases)"
        elif len(dept_samples) >= 3:
            expected_los_h = sum(dept_samples) / len(dept_samples)
            los_source = f"{dept} empirical LOS ({len(dept_samples)} cases)"
        else:
            base_h = _DEFAULT_DEPT_LOS_HOURS.get(dept, 72.0)
            expected_los_h = base_h * _ADMISSION_TYPE_LOS_MULT.get(adm_type, 1.0)
            los_source = f"{dept}/{adm_type} clinical LOS baseline"

        expected_los_h = max(4.0, round(expected_los_h, 1))
        los_ratio = elapsed_h / expected_los_h

        # Patient-specific readiness evidence score
        score = min(1.5, los_ratio) * 60.0
        reasons: List[str] = [f"Elapsed {elapsed_h:.1f}h / {expected_los_h:.1f}h ({los_source})"]

        if "icu" in dept.lower() or "cicu" in dept.lower():
            score -= 18.0
            reasons.append("Critical care unit acuity hold")
        elif "day surgery" in dept.lower() or dept.lower().startswith("ed "):
            score += 14.0
            reasons.append("Short-stay / rapid-turnover unit")

        if adm_type == "Elective":
            score += 8.0
        elif adm_type == "Transfer":
            score -= 5.0

        pos_hits = [kw for kw in _POSITIVE_DISCHARGE_CUES if kw in notes]
        neg_hits = [kw for kw in _NEGATIVE_DISCHARGE_CUES if kw in notes]
        if pos_hits:
            score += min(25.0, 12.0 * len(pos_hits))
            reasons.append(f"Clinical notes readiness cue ({', '.join(pos_hits[:2])})")
        if neg_hits:
            score -= min(30.0, 15.0 * len(neg_hits))
            reasons.append(f"Clinical acuity/isolation hold ({', '.join(neg_hits[:2])})")

        scored_candidates.append({
            "bed_number": str(row["bed_number"]).upper(),
            "department": dept,
            "admission_type": adm_type,
            "patient_name": row["patient_name"],
            "admitted_at": row["admitted_at"],
            "elapsed_hours": round(elapsed_h, 1),
            "expected_los_hours": expected_los_h,
            "los_progress_pct": round(min(200.0, los_ratio * 100.0), 1),
            "readiness_score": round(score, 2),
            "evidence_source": los_source,
            "evidence_summary": "; ".join(reasons),
            "estimated_window": "≤ 6h",
        })

    scored_candidates.sort(
        key=lambda item: (-item["readiness_score"], -item["los_progress_pct"], item["admitted_at"] or "")
    )

    average_daily_discharges = sum(values) / len(values) if values else 0.0
    predicted_count = max(
        0,
        min(active_count, int(round(average_daily_discharges / 4.0))),
    )
    predicted_freeing_beds = scored_candidates[:predicted_count]
    return {
        "horizon": "6 hours",
        "predicted_discharges": predicted_count,
        "predicted_freeing_beds": predicted_freeing_beds,
        "average_daily_discharges": round(average_daily_discharges, 1),
        "confirmed_discharges_changed": 0,
        "source": "Patient-specific LOS/acuity evidence + hospital census discharge history",
        "scoring_method": "patient_evidence_readiness_v1",
        "predictive_only": True,
    }


def get_designated_isolation_beds(isolation_type: str = "contact") -> Set[str]:
    """Return bed IDs explicitly designated by the hospital for isolation."""
    variable = {
        "contact": "ISOLATION_CAPABLE_BEDS",
        "airborne": "NEGATIVE_PRESSURE_BEDS",
    }.get(isolation_type)
    if variable is None:
        return set()
    return {
        bed.strip().upper()
        for bed in os.getenv(variable, "").split(",")
        if bed.strip()
    }


def recommend_bed_assignment(
    department: str,
    admission_type: str = "Emergency",
    isolation_required: bool = False,
    isolation_type: str = "contact",
) -> Dict[str, Any]:
    """
    Recommend an optimal bed assignment respecting department compatibility,
    active surge restrictions, and clinical isolation rules.
    """
    cleaned_dept = (department or "Medicine").strip()
    overflow_map = {
        "Medicine": ["Medicine", "Surgery", "Orthopedics"],
        "Surgery": ["Surgery", "Medicine", "Orthopedics"],
        "Orthopedics": ["Orthopedics", "Surgery", "Medicine"],
        "Pediatrics": ["Pediatrics"],
        "Obstetrics": ["Obstetrics"],
        "Medical ICU": ["Medical ICU", "Surgical ICU"],
        "Surgical ICU": ["Surgical ICU", "Medical ICU"],
        "ED Adult": ["ED Adult", "Medicine", "Surgery"],
        "ED Pediatric": ["ED Pediatric", "Pediatrics"],
        "ED Resuscitation": ["ED Resuscitation", "Medical ICU", "Surgical ICU"],
    }
    isolation_restricted_depts = {"ED Adult", "Day Surgery", "Main Theatre"}
    candidates = overflow_map.get(cleaned_dept, [cleaned_dept])
    if isolation_required:
        candidates = [d for d in candidates if d not in isolation_restricted_depts]

    # Isolation suitability must be explicitly designated by hospital staff.
    # A bed identifier or its position in a ward cannot establish suitability.
    isolation_beds = get_designated_isolation_beds(isolation_type) if isolation_required else set()

    for idx, cand_dept in enumerate(candidates):
        avail_beds = get_available_beds_for_department(cand_dept)
        if avail_beds:
            if isolation_required:
                avail_beds = [bed for bed in avail_beds if bed.upper() in isolation_beds]
                if not avail_beds:
                    continue
            chosen_bed = avail_beds[0]
            return {
                "recommended": True,
                "department": cand_dept,
                "bed_number": chosen_bed,
                "is_overflow": idx > 0 or cand_dept.lower() != cleaned_dept.lower(),
                "isolation_compliant": True,
                "admission_type": admission_type,
                "reason": (
                    f"Isolation-compliant bed {chosen_bed} in {cand_dept}"
                    if isolation_required
                    else f"Optimal available bed {chosen_bed} in {cand_dept}"
                ),
            }

    return {
        "recommended": False,
        "department": cleaned_dept,
        "bed_number": None,
        "is_overflow": False,
        "isolation_compliant": not isolation_required,
        "admission_type": admission_type,
        "reason": (
            "No designated isolation bed is available in compatible units."
            if isolation_required
            else f"No available beds in {cleaned_dept} or compatible overflow units."
        ),
    }


def get_live_bed_metrics() -> Dict[str, Any]:
    """
    Computes live, authoritative hospital-wide bed occupancy and capacity metrics
    directly from database department_resources table.
    Ensures that whenever admissions or discharges occur, metrics immediately reflect actual counts.
    """
    try:
        conn = get_sqlite_conn()
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM department_resources")
        dept_rows = [dict(r) for r in cursor.fetchall()]
        conn.close()
    except Exception:
        dept_rows = []

    if not dept_rows:
        # Fallback to config baseline
        from config import (
            GENERAL_BEDS_TOTAL, GENERAL_BEDS_OCCUPIED, GENERAL_BEDS_AVAILABLE, GENERAL_BEDS_RATE,
            ICU_BEDS_TOTAL, ICU_BEDS_OCCUPIED, ICU_BEDS_AVAILABLE, ICU_BEDS_RATE,
            OR_TOTAL, OR_OPERATIONAL, OR_AVAILABLE_SLOTS, OR_RATE,
        )
        return {
            "general_total": GENERAL_BEDS_TOTAL,
            "general_occupied": GENERAL_BEDS_OCCUPIED,
            "general_available": GENERAL_BEDS_AVAILABLE,
            "general_rate": GENERAL_BEDS_RATE,
            "icu_total": ICU_BEDS_TOTAL,
            "icu_occupied": ICU_BEDS_OCCUPIED,
            "icu_available": ICU_BEDS_AVAILABLE,
            "icu_rate": ICU_BEDS_RATE,
            "or_total": OR_TOTAL,
            "or_occupied": OR_OPERATIONAL,
            "or_available": OR_AVAILABLE_SLOTS,
            "or_rate": OR_RATE,
            "sync_version": 1,
            "last_updated": utc_now().strftime("%H:%M:%S")
        }

    gen_total = 0
    gen_occ = 0
    gen_avail = 0
    icu_total = 0
    icu_occ = 0
    icu_avail = 0
    or_total = 0
    or_occ = 0
    or_avail = 0

    for d in dept_rows:
        rtype = d.get("resource_type", "")
        tot = int(d.get("total_capacity", 0))
        occ = int(d.get("occupied_capacity", 0))
        avail = int(d.get("available_capacity", 0))

        if "General Bed" in rtype:
            gen_total += tot
            gen_occ += occ
            gen_avail += avail
        elif "ICU Bed" in rtype:
            icu_total += tot
            icu_occ += occ
            icu_avail += avail
        elif "Operating Room" in rtype:
            or_total += tot
            or_occ += occ
            or_avail += avail

    gen_rate = round((gen_occ / gen_total * 100), 1) if gen_total > 0 else 0.0
    icu_rate = round((icu_occ / icu_total * 100), 1) if icu_total > 0 else 0.0
    or_rate = round((or_occ / or_total * 100), 1) if or_total > 0 else 0.0

    sync = get_sync_status("global")

    return {
        "general_total": gen_total,
        "general_occupied": gen_occ,
        "general_available": gen_avail,
        "general_rate": gen_rate,
        "icu_total": icu_total,
        "icu_occupied": icu_occ,
        "icu_available": icu_avail,
        "icu_rate": icu_rate,
        "or_total": or_total,
        "or_occupied": or_occ,
        "or_available": or_avail,
        "or_rate": or_rate,
        "sync_version": sync.get("version", 1),
        "last_updated": sync.get("last_updated_at", "")
    }
