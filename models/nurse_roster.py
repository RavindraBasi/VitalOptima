"""
VitalOptima 7-Day Nurse Roster Optimizer — Google OR-Tools CP-SAT Engine
Solves multi-department, 3-shift, 7-day nurse scheduling with strict clinical
nurse-to-patient acuity ratios and labor rest/hours rules, paired with an
independent rule auditor and What-If staff count sensitivity analysis.

Hard Labor & Safety Constraints (never violated, even under staff shortages):
  1. At most 1 shift per nurse per day.
  2. Minimum 11-hour rest between consecutive shifts:
       - Morning (07:00-15:00) -> any shift next day (>= 16h rest) : ALLOWED
       - Evening (15:00-23:00) -> Morning next day (8h rest)       : FORBIDDEN
       - Night   (23:00-07:00) -> Morning next day (0h rest)       : FORBIDDEN
       - Night   (23:00-07:00) -> Evening next day (8h rest)       : FORBIDDEN
  3. Maximum 40 working hours per nurse per 7-day week (<= 5 x 8h shifts).
  4. Minimum 2 days off per nurse per 7-day week.
  5. Maximum 3 consecutive night shifts per nurse (fatigue safeguard).
  6. Department / skill certification matching (nurses only work certified units).

Coverage Objective:
  - Target nurses required per (day, shift, department) = ceil(patients * ratio[dept]),
    aligned with VitalOptima acuity ratios (ICU 1:1, Emergency 1:3, General Ward 1:5).
  - Slack variables shortfall[d, s, dept] >= 0 allow honest feasibility reporting
    during What-If staff reductions while keeping ALL labor/safety rules at zero violations.
  - Heavily penalizes shortfall (10,000 per missing nurse-shift), with secondary terms
    for fair workload balance and night-shift equity.
"""
from __future__ import annotations

import math
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent

try:
    from models.forecaster import DIURNAL_WEIGHTS_24H
except Exception:
    DIURNAL_WEIGHTS_24H = None

try:
    from ortools.sat.python import cp_model
    CPSAT_AVAILABLE = True
except Exception:
    cp_model = None
    CPSAT_AVAILABLE = False


# =========================================================================
# Constants & Clinical Rules
# =========================================================================

SHIFT_NAMES: Tuple[str, ...] = ("Morning", "Evening", "Night")
SHIFT_HOURS: Dict[str, int] = {"Morning": 8, "Evening": 8, "Night": 8}
SHIFT_TIMES: Dict[str, str] = {
    "Morning": "06:00–14:00",
    "Evening": "14:00–22:00",
    "Night": "22:00–06:00",
}
SHIFT_START_HOUR: Dict[str, int] = {"Morning": 6, "Evening": 14, "Night": 22}
SHIFT_END_HOUR: Dict[str, int] = {"Morning": 14, "Evening": 22, "Night": 30}  # +24 for next day 06:00

DAY_NAMES: Tuple[str, ...] = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")

# Nurse-to-patient acuity ratios (aligned with models/optimizer.py)
DEPT_NURSE_RATIOS: Dict[str, float] = {
    "ICU": 1.0,            # 1:1 critical care
    "Emergency": 1.0 / 3,  # 1:3 rapid triage / acute ED
    "General Ward": 0.20,  # 1:5 general inpatient ward
}

DEPT_RATIO_LABELS: Dict[str, str] = {
    "ICU": "1:1",
    "Emergency": "1:3",
    "General Ward": "1:5",
}

# Baseline expected patient census per shift (scaled automatically when forecasts provided)
DEFAULT_SHIFT_CENSUS: Dict[str, Dict[str, int]] = {
    "ICU": {"Morning": 6, "Evening": 6, "Night": 6},
    "Emergency": {"Morning": 15, "Evening": 18, "Night": 12},
    "General Ward": {"Morning": 35, "Evening": 30, "Night": 25},
}

# Baseline certified nurse headcounts (sufficient for 100% coverage with 0 violations)
DEFAULT_STAFF_COUNTS: Dict[str, int] = {
    "ICU": 30,
    "Emergency": 24,
    "General Ward": 28,
}

# Day-of-week demand profile multipliers (Mon=0 ... Sun=6)
DEFAULT_DOW_MULTIPLIERS: Tuple[float, ...] = (1.05, 1.02, 1.00, 1.02, 1.04, 0.94, 0.92)


def get_shift_demand_shares() -> Dict[str, float]:
    """
    Derives 3-shift patient demand shares from DemandForecaster.DIURNAL_WEIGHTS_24H
    (Morning: 07h-14h, Evening: 15h-22h, Night: 23h, 00h-06h).
    """
    if DIURNAL_WEIGHTS_24H is not None and len(DIURNAL_WEIGHTS_24H) == 24:
        w = [float(x) for x in DIURNAL_WEIGHTS_24H]
        morning = sum(w[7:15])
        evening = sum(w[15:23])
        night = w[23] + sum(w[0:7])
        tot = morning + evening + night
        return {
            "Morning": round(morning / tot, 4),
            "Evening": round(evening / tot, 4),
            "Night": round(night / tot, 4),
        }
    return {"Morning": 0.453, "Evening": 0.351, "Night": 0.196}


def load_7day_forecast_demand(
    forecast_csv: Optional[Union[Path, str]] = None,
    strict: bool = True,
) -> Dict[str, Any]:
    """
    Consumes the 7-day forecasted patient demand from ml_outputs/forecast_next_days.csv
    (produced by VitalOptima's forecasting pipeline) and returns dates, daily ED arrivals,
    daily inpatient admissions, and ICU admissions.
    Handles external file paths outside PROJECT_ROOT and rejects incomplete forecast CSVs
    rather than silently substituting baseline averages.
    """
    explicit_path = forecast_csv is not None
    raw_path = Path(forecast_csv) if explicit_path else (PROJECT_ROOT / "ml_outputs" / "forecast_next_days.csv")
    path = raw_path.resolve()
    try:
        source_label = str(path.relative_to(PROJECT_ROOT.resolve()))
    except ValueError:
        source_label = str(path)

    if not path.exists():
        if explicit_path:
            raise FileNotFoundError(f"Forecast CSV not found: {path}")
        return {
            "source": "default_baseline",
            "is_fallback": True,
            "fallback_reason": f"Forecast file not found at {source_label}",
            "start_date": None,
            "dates": [],
            "daily_ed_arrivals": [178.0] * 7,
            "daily_admissions": [48.0] * 7,
            "daily_icu_admissions": [4.5] * 7,
            "shift_shares": get_shift_demand_shares(),
        }

    df = pd.read_csv(path).head(7)
    required_cols = ("forecast_emergency_arrivals", "forecast_admissions", "forecast_icu_admissions")
    missing_cols = [col for col in required_cols if col not in df.columns]
    null_cols = [col for col in required_cols if col in df.columns and df[col].isna().any()]
    if df.empty or missing_cols or null_cols:
        detail = []
        if df.empty:
            detail.append("file has 0 data rows")
        if missing_cols:
            detail.append(f"missing required column(s): {', '.join(missing_cols)}")
        if null_cols:
            detail.append(f"null values in column(s): {', '.join(null_cols)}")
        err_msg = f"Incomplete forecast CSV '{source_label}': {'; '.join(detail)}."
        if strict:
            raise ValueError(err_msg)
        return {
            "source": "default_baseline",
            "is_fallback": True,
            "fallback_reason": err_msg,
            "missing_columns": missing_cols,
            "start_date": None,
            "dates": [],
            "daily_ed_arrivals": [178.0] * 7,
            "daily_admissions": [48.0] * 7,
            "daily_icu_admissions": [4.5] * 7,
            "shift_shares": get_shift_demand_shares(),
        }

    return {
        "source": source_label,
        "is_fallback": False,
        "start_date": str(df["date"].iloc[0]) if "date" in df.columns else None,
        "dates": df["date"].astype(str).tolist() if "date" in df.columns else [],
        "daily_ed_arrivals": [float(x) for x in df["forecast_emergency_arrivals"]],
        "daily_admissions": [float(x) for x in df["forecast_admissions"]],
        "daily_icu_admissions": [float(x) for x in df["forecast_icu_admissions"]],
        "shift_shares": get_shift_demand_shares(),
    }

MAX_SHIFTS_PER_WEEK = 5        # 5 * 8h = 40h
MAX_HOURS_PER_WEEK = 40
MIN_REST_HOURS = 11
MIN_DAYS_OFF = 2
MAX_CONSECUTIVE_NIGHTS = 3
MAX_CONSECUTIVE_WORKING_DAYS = 5
DEFAULT_SHIFT_DURATION_HOURS = 8


def compute_forbidden_transitions(
    min_rest_hours: int = MIN_REST_HOURS,
    shift_duration_hours: int = DEFAULT_SHIFT_DURATION_HOURS,
) -> Tuple[Tuple[str, str], ...]:
    """Computes consecutive-day (shift_d, shift_d+1) transitions violating min_rest_hours."""
    return tuple(
        (s1, s2)
        for s1 in SHIFT_NAMES
        for s2 in SHIFT_NAMES
        if (24 + SHIFT_START_HOUR[s2] - (SHIFT_START_HOUR[s1] + shift_duration_hours)) < min_rest_hours
    )


# Precomputed default forbidden transitions for 8h shifts / 11h rest
FORBIDDEN_TRANSITIONS: Tuple[Tuple[str, str], ...] = compute_forbidden_transitions()


@dataclass
class EmploymentCategoryPolicy:
    contracted_weekly_hours: int = 40
    max_weekly_hours: int = 40
    min_weekly_off_days: int = 2
    priority: int = 1
    is_reserve: bool = False


def default_category_policies() -> Dict[str, EmploymentCategoryPolicy]:
    return {
        "Full-Time": EmploymentCategoryPolicy(
            contracted_weekly_hours=40, max_weekly_hours=40, min_weekly_off_days=2, priority=1, is_reserve=False
        ),
        "Part-Time": EmploymentCategoryPolicy(
            contracted_weekly_hours=24, max_weekly_hours=24, min_weekly_off_days=3, priority=2, is_reserve=False
        ),
        "Contract": EmploymentCategoryPolicy(
            contracted_weekly_hours=32, max_weekly_hours=40, min_weekly_off_days=2, priority=3, is_reserve=False
        ),
        "Reserve": EmploymentCategoryPolicy(
            contracted_weekly_hours=0, max_weekly_hours=40, min_weekly_off_days=2, priority=4, is_reserve=True
        ),
    }


@dataclass
class WorkforcePolicy:
    target_weekly_hours: int = 40
    max_weekly_hours: int = 40
    min_weekly_off_days: int = 2
    max_consecutive_working_days: int = 5
    min_rest_hours: int = 11
    max_consecutive_nights: int = 3
    shift_duration_hours: int = 8
    workload_balancing_weight: int = 40
    reserve_workforce_pct: float = 10.0
    category_policies: Dict[str, EmploymentCategoryPolicy] = field(default_factory=default_category_policies)
    version: int = 0
    updated_at: Optional[str] = None
    updated_by: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "target_weekly_hours": int(self.target_weekly_hours),
            "max_weekly_hours": int(self.max_weekly_hours),
            "min_weekly_off_days": int(self.min_weekly_off_days),
            "max_consecutive_working_days": int(self.max_consecutive_working_days),
            "min_rest_hours": int(self.min_rest_hours),
            "max_consecutive_nights": int(self.max_consecutive_nights),
            "shift_duration_hours": int(self.shift_duration_hours),
            "workload_balancing_weight": int(self.workload_balancing_weight),
            "reserve_workforce_pct": float(self.reserve_workforce_pct),
            "category_policies": {k: asdict(v) for k, v in self.category_policies.items()},
        }

    @classmethod
    def from_dict(cls, raw: Optional[Dict[str, Any]]) -> "WorkforcePolicy":
        if not raw:
            return cls()
        cats = default_category_policies()
        raw_cats = raw.get("category_policies") or {}
        for k, v in raw_cats.items():
            if isinstance(v, EmploymentCategoryPolicy):
                cats[k] = v
            elif isinstance(v, dict):
                cats[k] = EmploymentCategoryPolicy(
                    contracted_weekly_hours=int(v.get("contracted_weekly_hours", cats.get(k, EmploymentCategoryPolicy()).contracted_weekly_hours)),
                    max_weekly_hours=int(v.get("max_weekly_hours", cats.get(k, EmploymentCategoryPolicy()).max_weekly_hours)),
                    min_weekly_off_days=int(v.get("min_weekly_off_days", cats.get(k, EmploymentCategoryPolicy()).min_weekly_off_days)),
                    priority=int(v.get("priority", cats.get(k, EmploymentCategoryPolicy()).priority)),
                    is_reserve=bool(v.get("is_reserve", cats.get(k, EmploymentCategoryPolicy()).is_reserve)),
                )
        meta = raw.get("_meta") or {}
        return cls(
            target_weekly_hours=int(raw.get("target_weekly_hours", 40)),
            max_weekly_hours=int(raw.get("max_weekly_hours", 40)),
            min_weekly_off_days=int(raw.get("min_weekly_off_days", 2)),
            max_consecutive_working_days=int(raw.get("max_consecutive_working_days", 5)),
            min_rest_hours=int(raw.get("min_rest_hours", 11)),
            max_consecutive_nights=int(raw.get("max_consecutive_nights", 3)),
            shift_duration_hours=int(raw.get("shift_duration_hours", 8)),
            workload_balancing_weight=int(raw.get("workload_balancing_weight", 40)),
            reserve_workforce_pct=float(raw.get("reserve_workforce_pct", 10.0)),
            category_policies=cats,
            version=int(meta.get("version", raw.get("version", 0)) or 0),
            updated_at=meta.get("updated_at"),
            updated_by=meta.get("updated_by"),
        )


def validate_workforce_policy(policy: WorkforcePolicy) -> List[str]:
    """Validates policy parameters and returns human-readable error messages (empty = valid)."""
    errs: List[str] = []
    if not (4 <= policy.shift_duration_hours <= 12):
        errs.append("Shift duration must be between 4 and 12 hours.")
    if policy.target_weekly_hours < 0:
        errs.append("Target weekly hours cannot be negative.")
    if policy.max_weekly_hours <= 0:
        errs.append("Maximum weekly hours must be greater than 0.")
    if policy.target_weekly_hours > policy.max_weekly_hours:
        errs.append(
            f"Target weekly hours ({policy.target_weekly_hours}h) cannot exceed maximum weekly hours ({policy.max_weekly_hours}h)."
        )
    if not (0 <= policy.min_weekly_off_days <= 6):
        errs.append("Minimum weekly OFF days must be between 0 and 6.")
    if not (1 <= policy.max_consecutive_working_days <= 7):
        errs.append("Maximum consecutive working days must be between 1 and 7.")
    if not (0 <= policy.min_rest_hours <= 24):
        errs.append("Minimum rest hours between shifts must be between 0 and 24.")
    if not (0 <= policy.max_consecutive_nights <= 7):
        errs.append("Maximum consecutive night shifts must be between 0 and 7.")
    if not (0.0 <= policy.reserve_workforce_pct <= 80.0):
        errs.append("Reserve workforce percentage must be between 0% and 80%.")
    max_possible_hrs = (7 - policy.min_weekly_off_days) * policy.shift_duration_hours
    if policy.target_weekly_hours > max_possible_hrs:
        errs.append(
            f"Target weekly hours ({policy.target_weekly_hours}h) exceeds maximum achievable hours "
            f"({max_possible_hrs}h) given {policy.min_weekly_off_days} OFF days and {policy.shift_duration_hours}h shifts."
        )
    for cat_name, cp in policy.category_policies.items():
        if cp.contracted_weekly_hours < 0 or cp.max_weekly_hours <= 0:
            errs.append(f"Category '{cat_name}' must have non-negative contracted hours and positive max hours.")
        if cp.contracted_weekly_hours > cp.max_weekly_hours:
            errs.append(
                f"Category '{cat_name}': contracted hours ({cp.contracted_weekly_hours}h) exceed max ({cp.max_weekly_hours}h)."
            )
        if not (0 <= cp.min_weekly_off_days <= 6):
            errs.append(f"Category '{cat_name}': min weekly OFF days must be between 0 and 6.")
    return errs


def load_active_policy(db_path: Optional[Path] = None) -> WorkforcePolicy:
    """Loads the active persisted WorkforcePolicy from the database, or defaults if none exists."""
    try:
        from db.database import get_active_workforce_policy
        raw = get_active_workforce_policy(db_path=db_path)
        if raw:
            return WorkforcePolicy.from_dict(raw)
    except Exception:
        pass
    return WorkforcePolicy()


def save_active_policy(
    policy: WorkforcePolicy,
    updated_by: str = "Admin",
    db_path: Optional[Path] = None,
) -> int:
    """Validates and persists a WorkforcePolicy version to the database."""
    errs = validate_workforce_policy(policy)
    if errs:
        raise ValueError("Invalid workforce policy: " + " ".join(errs))
    from db.database import save_workforce_policy
    return save_workforce_policy(policy.to_dict(), updated_by=updated_by, db_path=db_path)


def reset_active_policy(
    updated_by: str = "Admin",
    db_path: Optional[Path] = None,
) -> WorkforcePolicy:
    """Resets persisted policy to system defaults and returns the default WorkforcePolicy."""
    default_pol = WorkforcePolicy()
    try:
        ver = save_active_policy(default_pol, updated_by=updated_by, db_path=db_path)
        default_pol.version = ver
    except Exception:
        pass
    return default_pol


@dataclass(frozen=True)
class Nurse:
    nurse_id: str
    name: str
    home_department: str
    certified_departments: Tuple[str, ...]
    role: str = "Registered Nurse"
    employment_type: str = "Full-Time"  # Full-Time, Part-Time, Reserve
    contracted_hours: int = 40
    max_weekly_hours: int = 40
    is_available: bool = True
    is_float: bool = False
    source_table: str = "staffing_roster"


# Eligible nursing/ward-staff roles in VitalOptima's existing `staffing_roster` table.
# Explicitly excludes `Doctor` (physician, 48h cap) and `Operating Room Staff` (surgical suites).
ELIGIBLE_ROSTER_ROLE_MAP: Dict[Tuple[str, str], str] = {
    ("ICU", "ICU Nurse"): "ICU",
    ("Emergency Department", "Emergency Department Staff"): "Emergency",
    ("General Ward", "General Ward Nurse"): "General Ward",
}

DEPT_DEFAULT_ROLE: Dict[str, str] = {
    "ICU": "ICU Nurse",
    "Emergency": "Emergency Department Staff",
    "General Ward": "General Ward Nurse",
}


def load_staff_pool_from_db(
    float_nurses: int = 0,
    max_shifts_per_week: int = MAX_SHIFTS_PER_WEEK,
) -> Tuple[List[Nurse], Dict[str, Any]]:
    """
    Retrieves available clinical nursing/ward staff from VitalOptima's existing
    `staffing_roster` database table via `db.postgres.load_staffing_roster_dataset()`.

    Note on existing schema:
      `staffing_roster` stores shift-level aggregate headcounts
      (`date, shift, department, staff_role, available_count, required_count,
        maximum_permitted_working_hours, minimum_rest_hours_between_shifts`)
      and does not contain individual employee rows (`staff_id`, `staff_name`,
      `individual_availability`). Rather than creating a duplicate table or
      fabricating personal names, eligible FTE slots are derived directly from
      the table's nursing/ward-staff rows and documented in `metadata`.
    """
    try:
        from db.postgres import load_staffing_roster_dataset
        df_roster = load_staffing_roster_dataset()
    except Exception:
        df_roster = pd.DataFrame()

    if df_roster.empty:
        nurses = build_nurse_pool(staff_counts=DEFAULT_STAFF_COUNTS, float_nurses=float_nurses)
        return nurses, {
            "table_used": "default_fallback",
            "records_loaded": 0,
            "eligible_roles": list(DEPT_DEFAULT_ROLE.values()),
            "excluded_roles": ["Doctor", "Operating Room Staff"],
            "missing_fields": ["staff_id", "staff_name", "individual_availability"],
            "max_working_hours": MAX_HOURS_PER_WEEK,
            "min_rest_hours": MIN_REST_HOURS,
            "department_counts": dict(DEFAULT_STAFF_COUNTS),
        }

    # Filter strictly to eligible nursing / ward-staff roles (exclude Doctor & OR Staff)
    all_roles = sorted(df_roster["staff_role"].dropna().unique().tolist())
    excluded_roles = [r for r in all_roles if r not in {k[1] for k in ELIGIBLE_ROSTER_ROLE_MAP}]

    dept_counts: Dict[str, int] = {}
    max_hours_seen: List[int] = []
    min_rest_seen: List[int] = []

    for (raw_dept, raw_role), target_dept in ELIGIBLE_ROSTER_ROLE_MAP.items():
        sub = df_roster[(df_roster["department"] == raw_dept) & (df_roster["staff_role"] == raw_role)]
        if sub.empty:
            dept_counts[target_dept] = 0
            continue
        # Use up to 7-day window from staffing_roster to derive FTE pool size:
        # ceil(total_available_shift_slots_over_7d / max_shifts_per_week)
        dates_sorted = sorted(sub["date"].astype(str).unique())[:7]
        sub_7d = sub[sub["date"].astype(str).isin(dates_sorted)]
        total_avail_slots = int(sub_7d["available_count"].sum())
        fte_count = max(1, int(math.ceil(total_avail_slots / max(1, max_shifts_per_week))))
        dept_counts[target_dept] = fte_count

        if "maximum_permitted_working_hours" in sub.columns:
            max_hours_seen.append(int(sub["maximum_permitted_working_hours"].min()))
        if "minimum_rest_hours_between_shifts" in sub.columns:
            min_rest_seen.append(int(sub["minimum_rest_hours_between_shifts"].max()))

    # Treat all eligible staff from `staffing_roster` as Full-Time (no separate Reserve pool).
    # Surplus scheduled nurses on any shift are marked Available / Standby in Patient-Care Allocation.
    nurses: List[Nurse] = []
    prefix_map = {"ICU": "SR-ICU", "Emergency": "SR-ED", "General Ward": "SR-GW"}
    for dept in DEPT_NURSE_RATIOS:
        total_cnt = dept_counts.get(dept, 0)
        pref = prefix_map[dept]
        role = DEPT_DEFAULT_ROLE[dept]
        for i in range(1, total_cnt + 1):
            nurses.append(
                Nurse(
                    nurse_id=f"{pref}-{i:03d}",
                    name=f"{role} #{i:03d} (Derived Pool)",
                    home_department=dept,
                    certified_departments=(dept,),
                    role=role,
                    employment_type="Full-Time",
                    contracted_hours=40,
                    max_weekly_hours=40,
                    is_available=True,
                    is_float=False,
                    source_table="staffing_roster",
                )
            )
    for i in range(1, max(0, int(float_nurses)) + 1):
        nurses.append(
            Nurse(
                nurse_id=f"SR-FLT-{i:03d}",
                name=f"Float Nurse #{i:03d} (Derived Pool)",
                home_department="Float Pool",
                certified_departments=tuple(DEPT_NURSE_RATIOS.keys()),
                role="Float Nurse",
                employment_type="Full-Time",
                contracted_hours=40,
                max_weekly_hours=40,
                is_available=True,
                is_float=True,
                source_table="staffing_roster",
            )
        )
    metadata = {
        "table_used": "staffing_roster",
        "records_loaded": int(len(df_roster)),
        "eligible_roles": [k[1] for k in ELIGIBLE_ROSTER_ROLE_MAP],
        "excluded_roles": excluded_roles,
        "missing_fields": [
            "staff_id",
            "staff_name",
            "individual_availability",
            "employment_type",
            "contracted_hours",
        ],
        "max_working_hours": min(max_hours_seen) if max_hours_seen else MAX_HOURS_PER_WEEK,
        "min_rest_hours": max(min_rest_seen) if min_rest_seen else MIN_REST_HOURS,
        "department_counts": dept_counts,
        "total_eligible_staff": len(nurses),
    }
    return nurses, metadata


def build_nurse_pool_from_records(staff_df: pd.DataFrame) -> List[Nurse]:
    """
    Builds a Nurse pool directly from individual staff records
    (`staff_id`, `staff_name`, `department`, `role`/`designation`, `is_available`).
    Filters out unavailable staff, duplicate IDs, and non-nursing/non-eligible roles.
    """
    seen_ids: set[str] = set()
    nurses: List[Nurse] = []
    dept_alias = {
        "ICU": "ICU",
        "Emergency": "Emergency",
        "Emergency Department": "Emergency",
        "General Ward": "General Ward",
        "Internal Medicine": "General Ward",
    }

    for _, row in staff_df.iterrows():
        sid = str(row.get("staff_id", "")).strip()
        if not sid or sid in seen_ids:
            continue
        avail = row.get("is_available", True)
        if isinstance(avail, str):
            avail = avail.strip().lower() in ("true", "1", "yes", "available")
        if not bool(avail):
            continue

        raw_dept = str(row.get("department", "")).strip()
        dept = dept_alias.get(raw_dept)
        if dept is None or dept not in DEPT_NURSE_RATIOS:
            continue

        role = str(row.get("role") or row.get("designation") or "").strip()
        role_lower = role.lower()
        # Exclude physicians / non-ward-nursing roles unless explicitly nursing/ED staff
        if "doctor" in role_lower or "physician" in role_lower or "surgeon" in role_lower:
            continue
        if not role:
            role = DEPT_DEFAULT_ROLE[dept]

        emp_type = str(row.get("employment_type") or "Full-Time").strip()
        if emp_type.lower() in ("part-time", "part time", "pt"):
            emp_type = "Part-Time"
            default_contract, default_max = 24, 24
        elif emp_type.lower() in ("reserve", "float", "prn"):
            emp_type = "Reserve"
            default_contract, default_max = 0, 40
        else:
            emp_type = "Full-Time"
            default_contract, default_max = 40, 40

        contracted_hrs = int(row.get("contracted_hours", default_contract) or default_contract)
        max_hrs = int(row.get("max_weekly_hours", max(default_max, contracted_hrs)) or default_max)

        seen_ids.add(sid)
        nurses.append(
            Nurse(
                nurse_id=sid,
                name=str(row.get("staff_name") or sid).strip(),
                home_department=dept,
                certified_departments=(dept,),
                role=role,
                employment_type=emp_type,
                contracted_hours=contracted_hrs,
                max_weekly_hours=max_hrs,
                is_available=True,
                is_float=False,
                source_table="staff_records",
            )
        )
    return nurses


def build_nurse_pool(
    staff_counts: Optional[Dict[str, int]] = None,
    float_nurses: int = 0,
    source_table: str = "staffing_roster",
) -> List[Nurse]:
    """Creates a deterministic, uniquely identified pool of eligible nurses."""
    counts = dict(DEFAULT_STAFF_COUNTS)
    if staff_counts:
        for dept, val in staff_counts.items():
            counts[dept] = max(0, int(val))

    prefix_map = {"ICU": "SR-ICU", "Emergency": "SR-ED", "General Ward": "SR-GW"}
    all_depts = tuple(DEPT_NURSE_RATIOS.keys())
    nurses: List[Nurse] = []

    for dept in all_depts:
        cnt = counts.get(dept, 0)
        pref = prefix_map[dept]
        role = DEPT_DEFAULT_ROLE[dept]
        for i in range(1, cnt + 1):
            nurses.append(
                Nurse(
                    nurse_id=f"{pref}-{i:03d}",
                    name=f"{role} #{i:03d}",
                    home_department=dept,
                    certified_departments=(dept,),
                    role=role,
                    is_available=True,
                    is_float=False,
                    source_table=source_table,
                )
            )

    for i in range(1, max(0, int(float_nurses)) + 1):
        nurses.append(
            Nurse(
                nurse_id=f"SR-FLT-{i:03d}",
                name=f"Float Nurse #{i:03d}",
                home_department="Float Pool",
                certified_departments=all_depts,
                role="Float Nurse",
                is_available=True,
                is_float=True,
                source_table=source_table,
            )
        )

    return nurses


def build_shift_requirements(
    num_days: int = 7,
    start_date: Optional[str] = None,
    surge_multiplier: float = 1.0,
    forecast_daily_arrivals: Optional[Sequence[float]] = None,
    baseline_daily_arrivals: float = 175.0,
    nurse_ratios: Optional[Dict[str, float]] = None,
    shift_census: Optional[Dict[str, Dict[str, int]]] = None,
) -> Tuple[List[str], Dict[Tuple[int, str, str], Dict[str, int]]]:
    """
    Computes required nurse counts per (day_idx, shift, department) from acuity ratios
    and forecasted patient census.

    Returns:
        (day_labels, requirements) where requirements[(d, shift, dept)] = {
            "patients": int,
            "required_nurses": int,
        }
    """
    ratios = dict(DEPT_NURSE_RATIOS)
    if nurse_ratios:
        ratios.update(nurse_ratios)

    base_census = shift_census or DEFAULT_SHIFT_CENSUS
    if start_date:
        dates = pd.date_range(start=pd.Timestamp(start_date), periods=num_days, freq="D")
        day_labels = [d.strftime("%b %d").replace(" 0", " ") for d in dates]
        dow_indices = [int(d.dayofweek) for d in dates]
    else:
        day_labels = [f"{DAY_NAMES[i % 7]} (D{i + 1})" for i in range(num_days)]
        dow_indices = [i % 7 for i in range(num_days)]

    requirements: Dict[Tuple[int, str, str], Dict[str, int]] = {}
    for d in range(num_days):
        if forecast_daily_arrivals is not None and d < len(forecast_daily_arrivals):
            scale = max(0.5, float(forecast_daily_arrivals[d]) / max(1.0, baseline_daily_arrivals))
        else:
            scale = DEFAULT_DOW_MULTIPLIERS[dow_indices[d]]
        effective_scale = scale * max(0.5, float(surge_multiplier))

        for dept, ratio in ratios.items():
            for shift in SHIFT_NAMES:
                base_pts = base_census[dept][shift]
                patients = max(1, int(round(base_pts * effective_scale)))
                required_nurses = max(1, int(math.ceil(patients * ratio - 1e-9)))
                requirements[(d, shift, dept)] = {
                    "patients": patients,
                    "required_nurses": required_nurses,
                }

    return day_labels, requirements


# =========================================================================
# Independent Rule Auditor (Zero Solver Trust)
# =========================================================================

def verify_roster(
    assignments: List[Dict[str, Any]],
    nurses: List[Nurse],
    requirements: Dict[Tuple[int, str, str], Dict[str, int]],
    num_days: int = 7,
    max_hours_per_week: Optional[int] = None,
    min_rest_hours: Optional[int] = None,
    max_consecutive_nights: Optional[int] = None,
    min_days_off: Optional[int] = None,
    policy: Optional[Union[WorkforcePolicy, Dict[str, Any]]] = None,
    unavailable_nurse_days: Optional[Dict[str, Sequence[int]]] = None,
) -> Dict[str, Any]:
    """
    Independently verifies every labor, safety, certification, contractual, and ratio rule
    directly from the generated assignment rows against the active WorkforcePolicy.
    """
    pol = WorkforcePolicy.from_dict(policy) if isinstance(policy, dict) else (policy or WorkforcePolicy())
    eff_max_hours = pol.max_weekly_hours if max_hours_per_week is None else max_hours_per_week
    eff_min_rest = pol.min_rest_hours if min_rest_hours is None else min_rest_hours
    eff_max_nights = pol.max_consecutive_nights if max_consecutive_nights is None else max_consecutive_nights
    eff_min_off = pol.min_weekly_off_days if min_days_off is None else min_days_off
    eff_shift_dur = pol.shift_duration_hours
    eff_max_consec_days = pol.max_consecutive_working_days
    nurse_map = {n.nurse_id: n for n in nurses}
    by_nurse_day: Dict[Tuple[str, int], List[Dict[str, Any]]] = {}
    assigned_per_slot: Dict[Tuple[int, str, str], int] = {}

    for row in assignments:
        nid = row["nurse_id"]
        d = int(row["day_idx"])
        shift = row["shift"]
        dept = row["department"]
        by_nurse_day.setdefault((nid, d), []).append(row)
        assigned_per_slot[(d, shift, dept)] = assigned_per_slot.get((d, shift, dept), 0) + 1

    rule_checks: List[Dict[str, Any]] = []
    violations: List[str] = []

    # Rule 1: At most 1 shift per nurse per day
    r1_count = 0
    for (nid, d), rows in by_nurse_day.items():
        if len(rows) > 1:
            r1_count += 1
            violations.append(f"Rule 1 violation: {nid} assigned {len(rows)} shifts on day {d + 1}.")
    rule_checks.append({
        "rule": "Max 1 shift per nurse per day",
        "category": "Safety",
        "limit": "<= 1 shift/day",
        "violations": r1_count,
        "status": "PASS" if r1_count == 0 else "FAIL",
    })

    # Rule 2: Minimum rest hours between consecutive shifts
    r2_count = 0
    for nurse in nurses:
        for d in range(num_days - 1):
            today = by_nurse_day.get((nurse.nurse_id, d), [])
            tomorrow = by_nurse_day.get((nurse.nurse_id, d + 1), [])
            for a1 in today:
                for a2 in tomorrow:
                    rest = 24 + SHIFT_START_HOUR[a2["shift"]] - (SHIFT_START_HOUR[a1["shift"]] + eff_shift_dur)
                    if rest < eff_min_rest:
                        r2_count += 1
                        violations.append(
                            f"Rule 2 violation: {nurse.nurse_id} worked {a1['shift']} (day {d + 1}) "
                            f"then {a2['shift']} (day {d + 2}) with only {rest}h rest (< {eff_min_rest}h)."
                        )
    rule_checks.append({
        "rule": f"Minimum {eff_min_rest}h rest between consecutive shifts",
        "category": "Safety / Labor",
        "limit": f">= {eff_min_rest}h rest",
        "violations": r2_count,
        "status": "PASS" if r2_count == 0 else "FAIL",
    })

    # Rule 3: Maximum weekly working hours (policy cap & category/contractual cap)
    r3_count = 0
    nurse_hours: Dict[str, int] = {}
    for nurse in nurses:
        hrs = sum(
            eff_shift_dur
            for d in range(num_days)
            for r in by_nurse_day.get((nurse.nurse_id, d), [])
        )
        nurse_hours[nurse.nurse_id] = hrs
        cat_pol = pol.category_policies.get(nurse.employment_type)
        cat_max = cat_pol.max_weekly_hours if cat_pol else eff_max_hours
        eff_nurse_max = min(eff_max_hours, nurse.max_weekly_hours, cat_max)
        if hrs > eff_nurse_max:
            r3_count += 1
            violations.append(
                f"Rule 3 violation: {nurse.nurse_id} scheduled {hrs}h (> {eff_nurse_max}h policy/contract max)."
            )
    rule_checks.append({
        "rule": f"Maximum {eff_max_hours}h/week & contractual hour limits",
        "category": "Labor / Contract",
        "limit": f"<= min({eff_max_hours}h, contract_max)",
        "violations": r3_count,
        "status": "PASS" if r3_count == 0 else "FAIL",
    })

    # Rule 4: Minimum weekly OFF days & max consecutive working days
    r4_count = 0
    for nurse in nurses:
        cat_pol = pol.category_policies.get(nurse.employment_type)
        req_off = max(eff_min_off, cat_pol.min_weekly_off_days) if cat_pol else eff_min_off
        days_worked = sum(1 for d in range(num_days) if by_nurse_day.get((nurse.nurse_id, d)))
        days_off = num_days - days_worked
        if days_off < req_off:
            r4_count += 1
            violations.append(
                f"Rule 4 violation: {nurse.nurse_id} has only {days_off} days off (< {req_off})."
            )
        # Max consecutive working days
        work_streak = 0
        for d in range(num_days):
            if by_nurse_day.get((nurse.nurse_id, d)):
                work_streak += 1
                if work_streak > eff_max_consec_days:
                    r4_count += 1
                    violations.append(
                        f"Rule 4b violation: {nurse.nurse_id} worked {work_streak} consecutive days (> {eff_max_consec_days})."
                    )
                    break
            else:
                work_streak = 0
    rule_checks.append({
        "rule": f"Minimum {eff_min_off} OFF days & <= {eff_max_consec_days} consecutive work days",
        "category": "Labor",
        "limit": f">= {eff_min_off} OFF, <= {eff_max_consec_days} consec",
        "violations": r4_count,
        "status": "PASS" if r4_count == 0 else "FAIL",
    })

    # Rule 5: Maximum consecutive night shifts
    r5_count = 0
    for nurse in nurses:
        streak = 0
        max_streak = 0
        for d in range(num_days):
            rows = by_nurse_day.get((nurse.nurse_id, d), [])
            if any(r["shift"] == "Night" for r in rows):
                streak += 1
                max_streak = max(max_streak, streak)
            else:
                streak = 0
        if max_streak > eff_max_nights:
            r5_count += 1
            violations.append(
                f"Rule 5 violation: {nurse.nurse_id} worked {max_streak} consecutive nights "
                f"(> {eff_max_nights})."
            )
    rule_checks.append({
        "rule": f"Maximum {eff_max_nights} consecutive night shifts",
        "category": "Fatigue Safety",
        "limit": f"<= {eff_max_nights} nights",
        "violations": r5_count,
        "status": "PASS" if r5_count == 0 else "FAIL",
    })

    # Rule 6: Skill / department certification & duplicate-assignment guard
    r6_count = 0
    seen_assign_keys: set[Tuple[str, int, str]] = set()
    for row in assignments:
        nurse = nurse_map.get(row["nurse_id"])
        if nurse is None or row["department"] not in nurse.certified_departments or not nurse.is_available:
            r6_count += 1
            violations.append(
                f"Rule 6 violation: {row['nurse_id']} is not eligible/available for {row['department']}."
            )
        ak = (row["nurse_id"], int(row["day_idx"]), row["shift"])
        if ak in seen_assign_keys:
            r6_count += 1
            violations.append(f"Rule 6 violation: duplicate assignment for {ak}.")
        seen_assign_keys.add(ak)
    rule_checks.append({
        "rule": "Skill, department & availability match (no duplicates)",
        "category": "Clinical Governance",
        "limit": "100% eligible",
        "violations": r6_count,
        "status": "PASS" if r6_count == 0 else "FAIL",
    })

    # Rule 7: Requested nurse leave / unavailability respected
    r7_leave_count = 0
    leave_map = unavailable_nurse_days or {}
    for nid, leave_days in leave_map.items():
        for d_val in leave_days:
            if by_nurse_day.get((nid, int(d_val)), []):
                r7_leave_count += 1
                violations.append(
                    f"Rule 7 violation: {nid} assigned shift on approved leave day {int(d_val) + 1}."
                )
    if leave_map:
        rule_checks.append({
            "rule": "Nurse leave & unavailability respected",
            "category": "Availability / Leave",
            "limit": "0 shifts on leave days",
            "violations": r7_leave_count,
            "status": "PASS" if r7_leave_count == 0 else "FAIL",
        })

    # Rule 8: Nurse-to-patient acuity ratio per (day, shift, department)
    ratio_shortfall_slots = 0
    total_nurse_shortfall = 0
    total_required_nurse_shifts = 0
    total_filled_nurse_shifts = 0
    total_patients_uncovered = 0.0

    for (d, shift, dept), req in requirements.items():
        needed = req["required_nurses"]
        pts = req["patients"]
        assigned = assigned_per_slot.get((d, shift, dept), 0)
        total_required_nurse_shifts += needed
        total_filled_nurse_shifts += min(assigned, needed)
        if assigned < needed:
            ratio_shortfall_slots += 1
            deficit = needed - assigned
            total_nurse_shortfall += deficit
            ratio = DEPT_NURSE_RATIOS.get(dept, 0.25)
            max_safe_pts = assigned / max(1e-6, ratio)
            total_patients_uncovered += max(0.0, pts - max_safe_pts)

    total_slots = len(requirements)
    slots_compliant = total_slots - ratio_shortfall_slots
    slot_compliance_pct = 100.0 * slots_compliant / max(1, total_slots)
    nurse_shift_coverage_pct = 100.0 * total_filled_nurse_shifts / max(1, total_required_nurse_shifts)

    rule_checks.append({
        "rule": "Nurse-to-patient acuity ratio (ICU 1:1, ED 1:3, GW 1:5)",
        "category": "Acuity Ratio",
        "limit": f"{total_slots}/{total_slots} slots",
        "violations": ratio_shortfall_slots,
        "status": "PASS" if ratio_shortfall_slots == 0 else "SHORTFALL",
    })

    labor_violations = r1_count + r2_count + r3_count + r4_count + r5_count + r6_count + r7_leave_count
    total_violations = labor_violations + ratio_shortfall_slots

    hours_list = list(nurse_hours.values())
    avg_hours = sum(hours_list) / max(1, len(hours_list))
    max_hours_actual = max(hours_list) if hours_list else 0
    utilization_pct = 100.0 * avg_hours / max(1, eff_max_hours)

    active_nurses = [n for n in nurses if nurse_hours[n.nurse_id] > 0]
    active_hours = [nurse_hours[n.nurse_id] for n in active_nurses]
    reserve_count = len(nurses) - len(active_nurses)
    avg_hours_active = sum(active_hours) / max(1, len(active_hours))
    active_cap_hours = sum(
        min(
            eff_max_hours,
            n.max_weekly_hours,
            pol.category_policies[n.employment_type].max_weekly_hours if n.employment_type in pol.category_policies else eff_max_hours,
        )
        for n in active_nurses
    )
    active_utilization_pct = 100.0 * sum(active_hours) / max(1, active_cap_hours) if active_nurses else 0.0

    underutilized_staff = 0
    staff_meeting_target = 0
    for n in active_nurses:
        hrs = nurse_hours[n.nurse_id]
        cat_pol = pol.category_policies.get(n.employment_type)
        if n.source_table.startswith("staffing_roster"):
            target = pol.target_weekly_hours
        elif n.contracted_hours > 0:
            target = n.contracted_hours
        elif cat_pol and cat_pol.contracted_weekly_hours > 0:
            target = cat_pol.contracted_weekly_hours
        else:
            target = pol.target_weekly_hours
        if hrs >= max(eff_shift_dur, target - eff_shift_dur):
            staff_meeting_target += 1
        else:
            underutilized_staff += 1

    overstaffed_shifts = sum(
        max(0, assigned_per_slot.get(k, 0) - req["required_nurses"])
        for k, req in requirements.items()
    )
    if len(active_hours) > 1:
        mean_ah = avg_hours_active
        hours_std_active = math.sqrt(sum((h - mean_ah) ** 2 for h in active_hours) / len(active_hours))
        max_min_gap_active = max(active_hours) - min(active_hours)
    else:
        hours_std_active = 0.0
        max_min_gap_active = 0

    return {
        "rule_checks": rule_checks,
        "total_available_nurses": len(nurses),
        "active_workforce": len(active_nurses),
        "reserve_capacity": reserve_count,
        "total_assigned_shifts": len(assignments),
        "labor_rule_violations": labor_violations,
        "ratio_shortfall_slots": ratio_shortfall_slots,
        "total_violations": total_violations,
        "zero_violations": total_violations == 0,
        "is_valid": total_violations == 0,
        "violation_details": violations,
        "total_slots": total_slots,
        "slots_compliant": slots_compliant,
        "slot_compliance_pct": round(slot_compliance_pct, 1),
        "total_required_nurse_shifts": total_required_nurse_shifts,
        "total_filled_nurse_shifts": total_filled_nurse_shifts,
        "total_nurse_shortfall": total_nurse_shortfall,
        "overstaffed_shifts": overstaffed_shifts,
        "nurse_shift_coverage_pct": round(nurse_shift_coverage_pct, 1),
        "estimated_uncovered_patient_shifts": round(total_patients_uncovered, 1),
        "avg_weekly_hours": round(avg_hours, 1),
        "avg_weekly_hours_active": round(avg_hours_active, 1),
        "max_weekly_hours": max_hours_actual,
        "utilization_pct": round(utilization_pct, 1),
        "active_utilization_pct": round(active_utilization_pct, 1),
        "staff_meeting_target": staff_meeting_target,
        "underutilized_staff": underutilized_staff,
        "hours_std_active": round(hours_std_active, 2),
        "max_min_hours_gap_active": max_min_gap_active,
    }


# =========================================================================
# CP-SAT 7-Day Nurse Roster Optimizer
# =========================================================================

class NurseRosterOptimizer:
    """
    Google OR-Tools CP-SAT solver for 7-day, 3-shift, multi-department nurse rostering.
    """

    def __init__(self, time_limit_seconds: float = 10.0, num_workers: int = 4):
        self.time_limit_seconds = time_limit_seconds
        self.num_workers = num_workers

    def solve(
        self,
        staff_counts: Optional[Dict[str, int]] = None,
        float_nurses: int = 0,
        num_days: int = 7,
        start_date: Optional[str] = None,
        surge_multiplier: float = 1.0,
        forecast_daily_arrivals: Optional[Sequence[float]] = None,
        require_full_coverage: bool = False,
        max_shifts_per_week: int = MAX_SHIFTS_PER_WEEK,
        max_consecutive_nights: int = MAX_CONSECUTIVE_NIGHTS,
        nurses: Optional[List[Nurse]] = None,
        staff_df: Optional[pd.DataFrame] = None,
        use_db_staff: bool = True,
        policy: Optional[Union[WorkforcePolicy, Dict[str, Any]]] = None,
        unavailable_nurse_days: Optional[Dict[str, Sequence[int]]] = None,
    ) -> Dict[str, Any]:
        """
        Builds and solves the CP-SAT nurse rostering problem using the active
        WorkforcePolicy (loaded from DB if `policy` is None).
        """
        if not CPSAT_AVAILABLE or cp_model is None:
            raise RuntimeError("OR-Tools CP-SAT is required for nurse roster optimization.")

        t0 = time.perf_counter()
        solve_deadline = t0 + max(0.15, float(self.time_limit_seconds))
        active_pol = (
            WorkforcePolicy.from_dict(policy)
            if isinstance(policy, dict)
            else (policy if policy is not None else load_active_policy())
        )
        eff_max_shifts_global = min(
            max_shifts_per_week,
            max(1, active_pol.max_weekly_hours // max(1, active_pol.shift_duration_hours)),
            max(1, num_days - active_pol.min_weekly_off_days),
        )
        eff_max_nights = min(max_consecutive_nights, active_pol.max_consecutive_nights)

        data_source_info: Dict[str, Any] = {}
        if nurses is not None:
            data_source_info = {"table_used": "explicit_nurse_pool", "total_eligible_staff": len(nurses)}
        elif staff_df is not None:
            nurses = build_nurse_pool_from_records(staff_df)
            data_source_info = {"table_used": "staff_records", "total_eligible_staff": len(nurses)}
        elif staff_counts is None and use_db_staff:
            nurses, data_source_info = load_staff_pool_from_db(
                float_nurses=float_nurses,
                max_shifts_per_week=eff_max_shifts_global,
            )
        else:
            nurses = build_nurse_pool(staff_counts=staff_counts, float_nurses=float_nurses)
            data_source_info = {
                "table_used": "staffing_roster_what_if" if staff_counts is not None else "default",
                "total_eligible_staff": len(nurses),
            }

        has_float = any(n.is_float for n in nurses) or float_nurses > 0
        day_labels, requirements = build_shift_requirements(
            num_days=num_days,
            start_date=start_date,
            surge_multiplier=surge_multiplier,
            forecast_daily_arrivals=forecast_daily_arrivals,
        )
        departments = list(DEPT_NURSE_RATIOS.keys())

        if not has_float:
            # Exact department decomposition: solve each department within the shared deadline
            assignments: List[Dict[str, Any]] = []
            roster_grid: Dict[str, Dict[str, str]] = {n.nurse_id: {dl: "OFF" for dl in day_labels} for n in nurses}
            nurse_shift_counts: Dict[str, int] = {n.nurse_id: 0 for n in nurses}
            nurse_night_counts: Dict[str, int] = {n.nurse_id: 0 for n in nurses}
            assigned_per_slot: Dict[Tuple[int, str, str], int] = {}
            sub_statuses: List[str] = []
            phase_statuses_by_dept: Dict[str, Dict[str, str]] = {}
            all_optimal = True
            total_obj = 0.0

            for dept_idx, dept in enumerate(departments):
                depts_remaining = max(1, len(departments) - dept_idx)
                rem_total = max(0.05, solve_deadline - time.perf_counter())
                dept_deadline = time.perf_counter() + (rem_total / depts_remaining)

                dept_nurses = [n for n in nurses if n.home_department == dept]
                dept_reqs = {k: v for k, v in requirements.items() if k[2] == dept}
                sub = self._solve_subproblem(
                    nurses=dept_nurses,
                    departments=[dept],
                    requirements=dept_reqs,
                    day_labels=day_labels,
                    num_days=num_days,
                    require_full_coverage=require_full_coverage,
                    max_shifts_per_week=eff_max_shifts_global,
                    max_consecutive_nights=eff_max_nights,
                    policy=active_pol,
                    unavailable_nurse_days=unavailable_nurse_days,
                    deadline=dept_deadline,
                )
                sub_statuses.append(sub["status"])
                phase_statuses_by_dept[dept] = dict(sub.get("phase_statuses", {}))
                all_optimal = all_optimal and bool(sub["is_optimal"])
                total_obj += sub["objective_value"]
                if sub["status"] not in ("OPTIMAL", "FEASIBLE"):
                    return self._build_infeasible_result(
                        status_name=sub["status"],
                        solve_ms=round((time.perf_counter() - t0) * 1000, 1),
                        nurses=nurses,
                        departments=departments,
                        float_nurses=float_nurses,
                        requirements=requirements,
                        day_labels=day_labels,
                    )
                assignments.extend(sub["assignments"])
                roster_grid.update(sub["roster_grid"])
                nurse_shift_counts.update(sub["nurse_shift_counts"])
                nurse_night_counts.update(sub["nurse_night_counts"])
                for k, v in sub["assigned_per_slot"].items():
                    assigned_per_slot[k] = assigned_per_slot.get(k, 0) + v

            status_name = "OPTIMAL" if all_optimal else "FEASIBLE"
            is_optimal = all_optimal
            phase_statuses_summary: Dict[str, Any] = {
                "decomposed_by_department": phase_statuses_by_dept,
                "shortfall": "OPTIMAL" if all(
                    ps.get("shortfall") in ("OPTIMAL", "FIXED_ZERO", "NOT_APPLICABLE")
                    for ps in phase_statuses_by_dept.values()
                ) else "FEASIBLE",
                "workforce_activation": "OPTIMAL" if all(
                    ps.get("workforce_activation") == "OPTIMAL"
                    for ps in phase_statuses_by_dept.values()
                ) else "FEASIBLE",
                "fairness": "OPTIMAL" if all(
                    ps.get("fairness") == "OPTIMAL"
                    for ps in phase_statuses_by_dept.values()
                ) else "FEASIBLE",
            }
        else:
            sub = self._solve_subproblem(
                nurses=nurses,
                departments=departments,
                requirements=requirements,
                day_labels=day_labels,
                num_days=num_days,
                require_full_coverage=require_full_coverage,
                max_shifts_per_week=eff_max_shifts_global,
                max_consecutive_nights=eff_max_nights,
                policy=active_pol,
                unavailable_nurse_days=unavailable_nurse_days,
                deadline=solve_deadline,
            )
            if sub["status"] not in ("OPTIMAL", "FEASIBLE"):
                return self._build_infeasible_result(
                    status_name=sub["status"],
                    solve_ms=round((time.perf_counter() - t0) * 1000, 1),
                    nurses=nurses,
                    departments=departments,
                    float_nurses=float_nurses,
                    requirements=requirements,
                    day_labels=day_labels,
                )
            assignments = sub["assignments"]
            roster_grid = sub["roster_grid"]
            nurse_shift_counts = sub["nurse_shift_counts"]
            nurse_night_counts = sub["nurse_night_counts"]
            assigned_per_slot = sub["assigned_per_slot"]
            status_name = sub["status"]
            is_optimal = sub["is_optimal"]
            total_obj = sub["objective_value"]
            phase_statuses_summary = dict(sub.get("phase_statuses", {}))

        solve_ms = round((time.perf_counter() - t0) * 1000, 1)

        # Separate Attendance vs Patient-Care Allocation per (d, shift, dept)
        # First `req_nurses` attending on slot are Patient Care Assigned; surplus are Available / Standby.
        slot_counters: Dict[Tuple[int, str, str], int] = {}
        nurse_care_counts: Dict[str, int] = {n.nurse_id: 0 for n in nurses}
        nurse_standby_counts: Dict[str, int] = {n.nurse_id: 0 for n in nurses}
        for a in assignments:
            slot_key = (int(a["day_idx"]), a["shift"], a["department"])
            req_n = requirements[slot_key]["required_nurses"]
            idx_in_slot = slot_counters.get(slot_key, 0)
            slot_counters[slot_key] = idx_in_slot + 1
            if idx_in_slot < req_n:
                a["duty_status"] = "Patient Care Assigned"
                nurse_care_counts[a["nurse_id"]] += 1
                cell_lbl = f"{a['shift']} (Care)"
            else:
                a["duty_status"] = "Available / Standby"
                nurse_standby_counts[a["nurse_id"]] += 1
                cell_lbl = f"{a['shift']} (Standby)"
            if a.get("is_float"):
                cell_lbl = f"{cell_lbl} [{a['department'][:2]}]"
            roster_grid[a["nurse_id"]][a["day_label"]] = cell_lbl

        # Mark explicit leave cells clearly before materializing attendance table
        if unavailable_nurse_days:
            for nid, leave_days in unavailable_nurse_days.items():
                if nid in roster_grid:
                    for d_val in leave_days:
                        idx_d = int(d_val)
                        if 0 <= idx_d < len(day_labels):
                            roster_grid[nid][day_labels[idx_d]] = "LEAVE"

        # Build TABLE A: Workforce Attendance Roster (one row per nurse)
        shift_dur = active_pol.shift_duration_hours
        roster_rows = []
        for nurse in nurses:
            shifts_cnt = nurse_shift_counts[nurse.nurse_id]
            hrs = shifts_cnt * shift_dur
            off_days = num_days - shifts_cnt
            care_cnt = nurse_care_counts[nurse.nurse_id]
            sb_cnt = nurse_standby_counts[nurse.nurse_id]
            is_res_nurse = nurse.employment_type == "Reserve"
            if shifts_cnt == 0 and is_res_nurse:
                for dl in day_labels:
                    roster_grid[nurse.nurse_id][dl] = "Emergency Reserve"
                util_str = "0.0% (Emergency Reserve)"
            else:
                util_str = f"{round(100.0 * care_cnt / max(1, shifts_cnt), 1)}% care" if shifts_cnt > 0 else "0.0%"

            row = {
                "Staff ID": nurse.nurse_id,
                "Staff Name": nurse.name,
                "Department": nurse.home_department,
                "Employment Type": nurse.employment_type,
                "Role": nurse.role,
                **roster_grid[nurse.nurse_id],
                "Shifts": shifts_cnt,
                "Nights": nurse_night_counts[nurse.nurse_id],
                "Scheduled Hours": hrs,
                "Hours": hrs,
                "OFF Days": off_days,
                "Care Shifts": care_cnt,
                "Standby Shifts": sb_cnt,
                "Utilization": util_str,
            }
            roster_rows.append(row)
        roster_df = pd.DataFrame(roster_rows)

        # Build TABLE B: Patient-Care Allocation (one row per day x shift x department)
        cov_rows = []
        for d in range(num_days):
            for shift in SHIFT_NAMES:
                for dept in departments:
                    req = requirements[(d, shift, dept)]
                    scheduled_on_slot = assigned_per_slot.get((d, shift, dept), 0)
                    needed = req["required_nurses"]
                    care_assigned = min(scheduled_on_slot, needed)
                    standby_cnt = max(0, scheduled_on_slot - needed)
                    shortfall = max(0, needed - scheduled_on_slot)
                    cov_pct = round(100.0 * care_assigned / max(1, needed), 1)
                    cov_rows.append({
                        "Department": dept,
                        "Date": day_labels[d],
                        "Day": day_labels[d],
                        "Shift": shift,
                        "Time": SHIFT_TIMES[shift],
                        "Patients": req["patients"],
                        "Ratio": DEPT_RATIO_LABELS[dept],
                        "Required Staff": needed,
                        "Required": needed,
                        "Scheduled Staff": scheduled_on_slot,
                        "Assigned Staff": care_assigned,
                        "Assigned": care_assigned,
                        "Standby Staff": standby_cnt,
                        "Shortage": shortfall,
                        "Shortfall": shortfall,
                        "Coverage (%)": cov_pct,
                        "Status": "OK" if shortfall == 0 else f"Short -{shortfall}",
                    })
        coverage_df = pd.DataFrame(cov_rows)

        # Independent audit (zero solver trust)
        audit = verify_roster(
            assignments=assignments,
            nurses=nurses,
            requirements=requirements,
            num_days=num_days,
            policy=active_pol,
            unavailable_nurse_days=unavailable_nurse_days,
        )

        actual_staff_counts = {
            dept: sum(1 for n in nurses if n.home_department == dept) for dept in departments
        }
        allocated_ids = sorted({a["nurse_id"] for a in assignments})
        unassigned_ids = [n.nurse_id for n in nurses if nurse_shift_counts[n.nurse_id] == 0]

        total_care_shifts = int(coverage_df["Assigned Staff"].sum()) if not coverage_df.empty else 0
        total_standby_shifts = int(coverage_df["Standby Staff"].sum()) if not coverage_df.empty else 0
        total_sched_shifts = int(roster_df["Shifts"].sum()) if not roster_df.empty else 0
        scheduled_mask = roster_df["Shifts"] > 0 if not roster_df.empty else pd.Series(dtype=bool)
        avg_off_scheduled = float(roster_df.loc[scheduled_mask, "OFF Days"].mean()) if scheduled_mask.any() else 0.0

        workforce_summary = {
            "total_available_workforce": len(nurses),
            "active_workforce": audit["active_workforce"],
            "total_scheduled_workforce": audit["active_workforce"],
            "reserve_capacity": audit["reserve_capacity"],
            "required_staffing_hours": audit["total_required_nurse_shifts"] * shift_dur,
            "allocated_staffing_hours": total_sched_shifts * shift_dur,
            "total_scheduled_working_hours": total_sched_shifts * shift_dur,
            "total_patient_care_assigned_hours": total_care_shifts * shift_dur,
            "total_standby_hours": total_standby_shifts * shift_dur,
            "total_standby_shifts": total_standby_shifts,
            "total_care_shifts": total_care_shifts,
            "avg_off_days_scheduled": round(avg_off_scheduled, 2),
            "avg_working_hours_active": audit["avg_weekly_hours_active"],
            "avg_working_hours_all": audit["avg_weekly_hours"],
            "staff_meeting_target": audit["staff_meeting_target"],
            "underutilized_staff": audit["underutilized_staff"],
            "overstaffed_shifts": audit["overstaffed_shifts"],
            "unfilled_shifts": audit["total_nurse_shortfall"],
            "active_utilization_pct": audit["active_utilization_pct"],
            "patient_care_utilization_pct": round(100.0 * total_care_shifts / max(1, total_sched_shifts), 1),
            "total_pool_utilization_pct": audit["utilization_pct"],
            "hours_std_active": audit["hours_std_active"],
            "max_min_hours_gap_active": audit["max_min_hours_gap_active"],
        }

        return {
            "status": status_name,
            "is_optimal": is_optimal,
            "phase_statuses": phase_statuses_summary,
            "objective_value": round(float(total_obj), 1),
            "solver": "Google OR-Tools CP-SAT",
            "solve_time_ms": solve_ms,
            "total_nurses": len(nurses),
            "allocated_staff_count": len(allocated_ids),
            "unassigned_staff_count": len(unassigned_ids),
            "unassigned_staff_ids": unassigned_ids,
            "staff_counts": actual_staff_counts,
            "float_nurses": float_nurses,
            "surge_multiplier": surge_multiplier,
            "day_labels": day_labels,
            "assignments": assignments,
            "roster_df": roster_df,
            "attendance_df": roster_df,
            "coverage_df": coverage_df,
            "patient_care_df": coverage_df,
            "audit": audit,
            "workforce_summary": workforce_summary,
            "policy": active_pol.to_dict(),
            "requirements": requirements,
            "data_source_info": data_source_info,
        }

    def _build_infeasible_result(
        self,
        status_name: str,
        solve_ms: float,
        nurses: List[Nurse],
        departments: List[str],
        float_nurses: int,
        requirements: Dict[Tuple[int, str, str], Dict[str, int]],
        day_labels: List[str],
    ) -> Dict[str, Any]:
        return {
            "status": status_name,
            "is_optimal": False,
            "solver": "Google OR-Tools CP-SAT",
            "solve_time_ms": solve_ms,
            "total_nurses": len(nurses),
            "staff_counts": {d: sum(1 for n in nurses if n.home_department == d) for d in departments},
            "float_nurses": float_nurses,
            "assignments": [],
            "roster_df": pd.DataFrame(),
            "coverage_df": pd.DataFrame(),
            "audit": {
                "rule_checks": [],
                "labor_rule_violations": 0,
                "ratio_shortfall_slots": len(requirements),
                "total_violations": len(requirements),
                "zero_violations": False,
                "violation_details": [f"Solver returned {status_name}: insufficient staff for hard full coverage."],
                "slot_compliance_pct": 0.0,
                "nurse_shift_coverage_pct": 0.0,
                "total_nurse_shortfall": sum(r["required_nurses"] for r in requirements.values()),
                "estimated_uncovered_patient_shifts": float(sum(r["patients"] for r in requirements.values())),
                "avg_weekly_hours": 0.0,
                "max_weekly_hours": 0,
                "utilization_pct": 0.0,
            },
            "day_labels": day_labels,
        }

    def _solve_subproblem(
        self,
        nurses: List[Nurse],
        departments: List[str],
        requirements: Dict[Tuple[int, str, str], Dict[str, int]],
        day_labels: List[str],
        num_days: int,
        require_full_coverage: bool,
        max_shifts_per_week: int,
        max_consecutive_nights: int,
        policy: Optional[WorkforcePolicy] = None,
        unavailable_nurse_days: Optional[Dict[str, Sequence[int]]] = None,
        deadline: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Three-phase lexicographic CP-SAT solve enforcing WorkforcePolicy and nurse leave within one shared deadline."""
        sub_start = time.perf_counter()
        sub_deadline = deadline if deadline is not None else (sub_start + max(0.15, float(self.time_limit_seconds)))
        total_sub_budget = max(0.15, sub_deadline - sub_start)
        pol = policy or WorkforcePolicy()
        shift_dur = max(1, pol.shift_duration_hours)
        forbidden = compute_forbidden_transitions(pol.min_rest_hours, shift_dur)
        bal_w = max(0, int(pol.workload_balancing_weight))
        leave_lookup = {
            nid: {int(d) for d in ds if 0 <= int(d) < num_days}
            for nid, ds in (unavailable_nurse_days or {}).items()
        }

        model = cp_model.CpModel()

        # Decision variables: x[(n_idx, d, shift, dept)] in {0, 1}
        x: Dict[Tuple[int, int, str, str], Any] = {}
        for n_idx, nurse in enumerate(nurses):
            n_leave = leave_lookup.get(nurse.nurse_id, set())
            for d in range(num_days):
                for shift in SHIFT_NAMES:
                    for dept in nurse.certified_departments:
                        if dept in departments:
                            var = model.NewBoolVar(f"x_{n_idx}_{d}_{shift[0]}_{dept[:2]}")
                            if not nurse.is_available or d in n_leave:
                                model.Add(var == 0)
                            x[(n_idx, d, shift, dept)] = var

        # Helper: works_shift[(n_idx, d, shift)]
        works_shift: Dict[Tuple[int, int, str], Any] = {}
        for n_idx, nurse in enumerate(nurses):
            valid_depts = [dp for dp in nurse.certified_departments if dp in departments]
            for d in range(num_days):
                for shift in SHIFT_NAMES:
                    vars_here = [x[(n_idx, d, shift, dp)] for dp in valid_depts]
                    if len(vars_here) == 1:
                        works_shift[(n_idx, d, shift)] = vars_here[0]
                    else:
                        v = model.NewBoolVar(f"w_{n_idx}_{d}_{shift[0]}")
                        model.Add(v == sum(vars_here))
                        works_shift[(n_idx, d, shift)] = v

        # Constraint 1: At most 1 shift per nurse per day + daily working flag
        works_any_day: Dict[Tuple[int, int], Any] = {}
        for n_idx in range(len(nurses)):
            for d in range(num_days):
                day_sum = sum(works_shift[(n_idx, d, s)] for s in SHIFT_NAMES)
                model.Add(day_sum <= 1)
                d_var = model.NewBoolVar(f"wd_{n_idx}_{d}")
                model.Add(d_var == day_sum)
                works_any_day[(n_idx, d)] = d_var

        # Constraint 2: Minimum rest hours between consecutive shifts (policy-driven)
        for n_idx in range(len(nurses)):
            for d in range(num_days - 1):
                for s1, s2 in forbidden:
                    model.Add(
                        works_shift[(n_idx, d, s1)] + works_shift[(n_idx, d + 1, s2)] <= 1
                    )

        # Constraint 3 & 4: Max shifts/week (policy & category cap), min OFF days, max consec work days
        nurse_total_shifts: List[Any] = []
        nurse_night_shifts: List[Any] = []
        is_active_vars: List[Any] = []
        under_target_vars: List[Any] = []
        over_target_vars: List[Any] = []
        night_excess_vars: List[Any] = []
        activation_penalties: List[Any] = []
        nurse_max_shifts_list: List[int] = []

        for n_idx, nurse in enumerate(nurses):
            n_leave = leave_lookup.get(nurse.nurse_id, set())
            avail_days = num_days - len(n_leave) if nurse.is_available else 0
            cat_pol = pol.category_policies.get(nurse.employment_type)
            cat_max_hrs = cat_pol.max_weekly_hours if cat_pol else pol.max_weekly_hours
            cat_min_off = max(pol.min_weekly_off_days, cat_pol.min_weekly_off_days) if cat_pol else pol.min_weekly_off_days
            eff_max_hrs = min(pol.max_weekly_hours, nurse.max_weekly_hours, cat_max_hrs)
            nurse_max_s = min(
                max_shifts_per_week,
                max(0, eff_max_hrs // shift_dur),
                max(0, num_days - cat_min_off),
                max(0, avail_days),
            )
            nurse_max_shifts_list.append(nurse_max_s)

            if nurse.source_table.startswith("staffing_roster"):
                eff_target_hrs = pol.target_weekly_hours
            elif nurse.contracted_hours > 0:
                eff_target_hrs = nurse.contracted_hours
            elif cat_pol:
                eff_target_hrs = cat_pol.contracted_weekly_hours
            else:
                eff_target_hrs = pol.target_weekly_hours
            nurse_target_s = min(nurse_max_s, max(0, round(eff_target_hrs / shift_dur)))

            total_s = sum(works_any_day[(n_idx, d)] for d in range(num_days))
            model.Add(total_s <= nurse_max_s)

            is_res = (cat_pol.is_reserve if cat_pol else False) or nurse.employment_type == "Reserve"
            # Contracted attendance policy: non-reserve available staff (Full-Time / Part-Time / Contract)
            # receive their exact available contracted shifts/week regardless of low demand!
            if not is_res and not n_leave and nurse.is_available and nurse_target_s > 0 and nurse_target_s <= nurse_max_s:
                model.Add(total_s == nurse_target_s)

            # Max consecutive working days
            consec_win = pol.max_consecutive_working_days + 1
            if num_days >= consec_win:
                for d in range(num_days - consec_win + 1):
                    model.Add(
                        sum(works_any_day[(n_idx, d + k)] for k in range(consec_win))
                        <= pol.max_consecutive_working_days
                    )

            t_var = model.NewIntVar(0, max(0, nurse_max_s), f"tot_{n_idx}")
            model.Add(t_var == total_s)
            nurse_total_shifts.append(t_var)

            act = model.NewBoolVar(f"act_{n_idx}")
            model.Add(t_var >= act)
            model.Add(t_var <= nurse_max_s * act)
            is_active_vars.append(act)

            pri_mult = cat_pol.priority if cat_pol else 1
            act_cost = (1500 if is_res else 450 + 50 * pri_mult)
            activation_penalties.append(act_cost * act)

            under = model.NewIntVar(0, max(0, nurse_max_s), f"und_{n_idx}")
            over = model.NewIntVar(0, max(0, nurse_max_s), f"ovr_{n_idx}")
            model.Add(t_var + under - over == nurse_target_s * act)
            under_target_vars.append(under)
            over_target_vars.append(over)

            n_var = model.NewIntVar(0, num_days, f"night_{n_idx}")
            model.Add(n_var == sum(works_shift[(n_idx, d, "Night")] for d in range(num_days)))
            nurse_night_shifts.append(n_var)

            n_exc = model.NewIntVar(0, num_days, f"nexc_{n_idx}")
            model.Add(n_exc >= n_var - max(0, min(2, max_consecutive_nights)))
            night_excess_vars.append(n_exc)

        # Symmetry breaking among identical nurses (same pool, employment type, leave & contract)
        for i in range(len(nurses) - 1):
            if (
                nurses[i].certified_departments == nurses[i + 1].certified_departments
                and nurses[i].employment_type == nurses[i + 1].employment_type
                and nurses[i].contracted_hours == nurses[i + 1].contracted_hours
                and nurses[i].max_weekly_hours == nurses[i + 1].max_weekly_hours
                and leave_lookup.get(nurses[i].nurse_id, set()) == leave_lookup.get(nurses[i + 1].nurse_id, set())
                and nurses[i].is_available == nurses[i + 1].is_available
            ):
                model.Add(is_active_vars[i] >= is_active_vars[i + 1])
                model.Add(nurse_total_shifts[i] >= nurse_total_shifts[i + 1])

        # Constraint 5: Max consecutive night shifts
        window = max_consecutive_nights + 1
        if num_days >= window:
            for n_idx in range(len(nurses)):
                for d in range(num_days - window + 1):
                    model.Add(
                        sum(works_shift[(n_idx, d + k, "Night")] for k in range(window))
                        <= max_consecutive_nights
                    )

        # Constraint 6: Coverage requirements per (day, shift, department)
        shortfall_vars: List[Any] = []
        overstaff_vars: List[Any] = []
        for d in range(num_days):
            for shift in SHIFT_NAMES:
                for dept in departments:
                    req_nurses = requirements[(d, shift, dept)]["required_nurses"]
                    assigned_vars = [
                        x[(n_idx, d, shift, dept)]
                        for n_idx, nurse in enumerate(nurses)
                        if (n_idx, d, shift, dept) in x
                    ]
                    if require_full_coverage:
                        model.Add(sum(assigned_vars) >= req_nurses)
                    else:
                        sf = model.NewIntVar(0, req_nurses, f"sf_{d}_{shift[0]}_{dept[:2]}")
                        model.Add(sum(assigned_vars) + sf >= req_nurses)
                        shortfall_vars.append(sf)

                    ov = model.NewIntVar(0, max(1, len(assigned_vars)), f"ov_{d}_{shift[0]}_{dept[:2]}")
                    model.Add(sum(assigned_vars) - req_nurses <= ov)
                    overstaff_vars.append(ov)

        # Fairness bounds
        max_s = model.NewIntVar(0, max_shifts_per_week, "max_shifts")
        min_s = model.NewIntVar(0, max_shifts_per_week, "min_shifts")
        max_n = model.NewIntVar(0, num_days, "max_nights")
        min_n = model.NewIntVar(0, num_days, "min_nights")
        if nurse_total_shifts:
            model.AddMaxEquality(max_s, nurse_total_shifts)
            model.AddMinEquality(min_s, nurse_total_shifts)
            model.AddMaxEquality(max_n, nurse_night_shifts)
            model.AddMinEquality(min_n, nurse_night_shifts)
        else:
            model.Add(max_s == 0)
            model.Add(min_s == 0)
            model.Add(max_n == 0)
            model.Add(min_n == 0)

        # Phase 1: Minimize total shortfall (solves to proven optimal almost instantly)
        solver = cp_model.CpSolver()
        solver.parameters.num_search_workers = self.num_workers
        solver.parameters.random_seed = 42

        phase_statuses: Dict[str, str] = {}
        fallback_solver: Optional[Any] = None
        fallback_obj_val = 0.0

        total_sf_expr = sum(shortfall_vars) if shortfall_vars else 0
        if not require_full_coverage and shortfall_vars:
            model.Minimize(total_sf_expr)
            rem_1 = max(0.02, sub_deadline - time.perf_counter())
            solver.parameters.max_time_in_seconds = min(rem_1, max(0.02, total_sub_budget * 0.45))
            status_1 = solver.Solve(model)
            phase_statuses["shortfall"] = solver.StatusName(status_1)
            if status_1 not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
                return {
                    "status": solver.StatusName(status_1),
                    "is_optimal": False,
                    "phase_statuses": phase_statuses,
                    "objective_value": float("inf"),
                }
            opt_shortfall = int(round(solver.ObjectiveValue()))
            is_sf_optimal = status_1 == cp_model.OPTIMAL
            fallback_solver = solver
            fallback_obj_val = float(10000 * opt_shortfall)

            # Lock shortfall at solved bound for Phase 1b and Phase 2
            model.Add(total_sf_expr == opt_shortfall)
        else:
            opt_shortfall = 0
            is_sf_optimal = True
            phase_statuses["shortfall"] = "FIXED_ZERO" if require_full_coverage else "NOT_APPLICABLE"

        # Lower bound on active nurses when full coverage is achieved
        total_req_here = sum(requirements[(d, s, dp)]["required_nurses"] for d in range(num_days) for s in SHIFT_NAMES for dp in departments)
        if (require_full_coverage or opt_shortfall == 0) and max_shifts_per_week > 0 and is_active_vars:
            lb_active = min(len(is_active_vars), int(math.ceil(total_req_here / max_shifts_per_week)))
            model.Add(sum(is_active_vars) >= lb_active)

        # Phase 1b: Minimize active workforce only (pure prefix-packing -> solves quickly)
        solver1b = cp_model.CpSolver()
        solver1b.parameters.num_search_workers = self.num_workers
        solver1b.parameters.random_seed = 42
        rem_1b = sub_deadline - time.perf_counter()
        is_act_optimal = False
        status_1b = cp_model.UNKNOWN
        if rem_1b > 0.015 or fallback_solver is None:
            model.Minimize(sum(activation_penalties))
            solver1b.parameters.max_time_in_seconds = max(0.02, rem_1b * 0.55)
            status_1b = solver1b.Solve(model)
            phase_statuses["workforce_activation"] = solver1b.StatusName(status_1b)
            if status_1b in (cp_model.OPTIMAL, cp_model.FEASIBLE):
                opt_act_cost = int(round(solver1b.ObjectiveValue()))
                model.Add(sum(activation_penalties) <= opt_act_cost)
                is_act_optimal = status_1b == cp_model.OPTIMAL
                fallback_solver = solver1b
                fallback_obj_val = float(10000 * opt_shortfall + opt_act_cost)
        else:
            phase_statuses["workforce_activation"] = "SKIPPED_TIMEOUT"

        # Comparable-group active workload spread (Department + Employment Type + Contracted Hours)
        group_spread_vars: List[Any] = []
        groups: Dict[Tuple[str, str, int], List[int]] = {}
        for n_idx, nurse in enumerate(nurses):
            gk = (nurse.home_department, nurse.employment_type, nurse.contracted_hours)
            groups.setdefault(gk, []).append(n_idx)
        for gk_idx, (_gk, idxs) in enumerate(groups.items()):
            if len(idxs) > 1 and max(nurse_max_shifts_list[i] for i in idxs) > 0:
                ub_g = max(nurse_max_shifts_list[i] for i in idxs)
                g_max = model.NewIntVar(0, ub_g, f"gmax_{gk_idx}")
                g_min = model.NewIntVar(0, ub_g, f"gmin_{gk_idx}")
                act_for_min = []
                for i in idxs:
                    v_min = model.NewIntVar(0, ub_g, f"gmnv_{gk_idx}_{i}")
                    model.Add(v_min == nurse_total_shifts[i] + ub_g * (1 - is_active_vars[i]))
                    act_for_min.append(v_min)
                model.AddMaxEquality(g_max, [nurse_total_shifts[i] for i in idxs])
                model.AddMinEquality(g_min, act_for_min)
                spread = model.NewIntVar(0, ub_g, f"gspr_{gk_idx}")
                model.Add(spread >= g_max - g_min)
                group_spread_vars.append(spread)

        # Phase 2: Multi-objective (Priorities 4-6) with active cohort locked
        # P6: Minimize unnecessary overstaffing (200)
        # P4: Contracted target deviations (bal_w)
        # P5: Comparable-group workload spread (bal_w) + fair night distribution
        model.Minimize(
            200 * sum(overstaff_vars)
            + bal_w * (sum(under_target_vars) + sum(over_target_vars))
            + bal_w * sum(group_spread_vars)
            + 25 * sum(night_excess_vars)
            + 15 * (max_n - min_n)
        )
        solver2 = cp_model.CpSolver()
        solver2.parameters.num_search_workers = self.num_workers
        solver2.parameters.random_seed = 42
        rem_2 = sub_deadline - time.perf_counter()
        if rem_2 > 0.015 or fallback_solver is None:
            fairness_cap = max(0.25, min(1.5, total_sub_budget * 0.35))
            solver2.parameters.max_time_in_seconds = max(0.02, min(rem_2, fairness_cap))
            status_2 = solver2.Solve(model)
            phase_statuses["fairness"] = solver2.StatusName(status_2)
        else:
            status_2 = cp_model.UNKNOWN
            phase_statuses["fairness"] = "SKIPPED_TIMEOUT"

        is_fair_optimal = status_2 == cp_model.OPTIMAL
        if status_2 in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            active_solver = solver2
            all_phases_optimal = bool(is_sf_optimal and is_act_optimal and is_fair_optimal)
            status_name = "OPTIMAL" if all_phases_optimal else "FEASIBLE"
            is_optimal = all_phases_optimal
            obj_val = float(10000 * opt_shortfall + solver2.ObjectiveValue())
        elif fallback_solver is not None:
            active_solver = fallback_solver
            status_name = "FEASIBLE"
            is_optimal = False
            obj_val = fallback_obj_val
        else:
            return {
                "status": solver2.StatusName(status_2),
                "is_optimal": False,
                "phase_statuses": phase_statuses,
                "objective_value": float("inf"),
            }

        assignments: List[Dict[str, Any]] = []
        roster_grid: Dict[str, Dict[str, str]] = {n.nurse_id: {dl: "OFF" for dl in day_labels} for n in nurses}
        nurse_shift_counts: Dict[str, int] = {n.nurse_id: 0 for n in nurses}
        nurse_night_counts: Dict[str, int] = {n.nurse_id: 0 for n in nurses}
        assigned_per_slot: Dict[Tuple[int, str, str], int] = {}

        for (n_idx, d, shift, dept), var in x.items():
            if active_solver.Value(var) == 1:
                nurse = nurses[n_idx]
                assignments.append({
                    "nurse_id": nurse.nurse_id,
                    "nurse_name": nurse.name,
                    "home_department": nurse.home_department,
                    "day_idx": d,
                    "day_label": day_labels[d],
                    "shift": shift,
                    "shift_time": SHIFT_TIMES[shift],
                    "department": dept,
                    "hours": shift_dur,
                    "is_float": nurse.is_float,
                })
                label = shift if not nurse.is_float else f"{shift} ({dept[:2]})"
                roster_grid[nurse.nurse_id][day_labels[d]] = label
                nurse_shift_counts[nurse.nurse_id] += 1
                if shift == "Night":
                    nurse_night_counts[nurse.nurse_id] += 1
                assigned_per_slot[(d, shift, dept)] = assigned_per_slot.get((d, shift, dept), 0) + 1

        return {
            "status": status_name,
            "is_optimal": is_optimal,
            "phase_statuses": phase_statuses,
            "objective_value": obj_val,
            "assignments": assignments,
            "roster_grid": roster_grid,
            "nurse_shift_counts": nurse_shift_counts,
            "nurse_night_counts": nurse_night_counts,
            "assigned_per_slot": assigned_per_slot,
        }


def run_staff_what_if(
    base_staff_counts: Optional[Dict[str, int]] = None,
    staff_delta: int = 0,
    staff_multiplier: Optional[float] = None,
    float_nurses: int = 0,
    surge_multiplier: float = 1.0,
    forecast_daily_arrivals: Optional[Sequence[float]] = None,
    time_limit_seconds: float = 6.0,
    policy: Optional[Union[WorkforcePolicy, Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Compares baseline roster against an adjusted staffing level using CP-SAT.
    Proportionally scales department counts when staff_multiplier or staff_delta is supplied.
    """
    if base_staff_counts is not None:
        base = dict(base_staff_counts)
    else:
        _, db_meta = load_staff_pool_from_db()
        base = dict(db_meta.get("department_counts", DEFAULT_STAFF_COUNTS))
    total_base = sum(base.values())

    if staff_multiplier is not None:
        adjusted = {d: max(1, int(round(c * staff_multiplier))) for d, c in base.items()}
    else:
        target_total = max(len(base), total_base + int(staff_delta))
        ratio = target_total / max(1, total_base)
        adjusted = {d: max(1, int(round(c * ratio))) for d, c in base.items()}
        # Fine-tune rounding difference against largest department
        diff = target_total - sum(adjusted.values())
        if diff != 0:
            depts_sorted = sorted(adjusted.keys(), key=lambda d: adjusted[d], reverse=True)
            for i in range(abs(diff)):
                d = depts_sorted[i % len(depts_sorted)]
                if diff > 0:
                    adjusted[d] += 1
                elif adjusted[d] > 1:
                    adjusted[d] -= 1

    opt = NurseRosterOptimizer(time_limit_seconds=time_limit_seconds)
    res_base = opt.solve(
        staff_counts=base,
        float_nurses=float_nurses,
        surge_multiplier=surge_multiplier,
        forecast_daily_arrivals=forecast_daily_arrivals,
        policy=policy,
    )
    res_adj = opt.solve(
        staff_counts=adjusted,
        float_nurses=float_nurses,
        surge_multiplier=surge_multiplier,
        forecast_daily_arrivals=forecast_daily_arrivals,
        policy=policy,
    )

    ab = res_base["audit"]
    aa = res_adj["audit"]

    # Department-level coverage comparison
    dept_impact = []
    for dept in DEPT_NURSE_RATIOS:
        sub_b = res_base["coverage_df"][res_base["coverage_df"]["Department"] == dept]
        sub_a = res_adj["coverage_df"][res_adj["coverage_df"]["Department"] == dept]
        req_sum = int(sub_a["Required"].sum())
        sf_b = int(sub_b["Shortfall"].sum())
        sf_a = int(sub_a["Shortfall"].sum())
        cov_b = 100.0 * (req_sum - sf_b) / max(1, req_sum)
        cov_a = 100.0 * (req_sum - sf_a) / max(1, req_sum)
        dept_impact.append({
            "Department": dept,
            "Ratio": DEPT_RATIO_LABELS[dept],
            "Baseline Nurses": base[dept],
            "Adjusted Nurses": adjusted[dept],
            "Delta Nurses": adjusted[dept] - base[dept],
            "Baseline Coverage (%)": round(cov_b, 1),
            "Adjusted Coverage (%)": round(cov_a, 1),
            "Coverage Change (pp)": round(cov_a - cov_b, 1),
            "Adjusted Shortfall (Nurse-Shifts)": sf_a,
        })

    return {
        "baseline": res_base,
        "adjusted": res_adj,
        "delta_nurses": sum(adjusted.values()) - sum(base.values()),
        "delta_coverage_pp": round(aa["nurse_shift_coverage_pct"] - ab["nurse_shift_coverage_pct"], 1),
        "delta_slot_compliance_pp": round(aa["slot_compliance_pct"] - ab["slot_compliance_pct"], 1),
        "delta_shortfall": aa["total_nurse_shortfall"] - ab["total_nurse_shortfall"],
        "delta_utilization_pp": round(aa["utilization_pct"] - ab["utilization_pct"], 1),
        "department_impact": pd.DataFrame(dept_impact),
    }


def sweep_staff_counts(
    base_staff_counts: Optional[Dict[str, int]] = None,
    deltas: Sequence[int] = (-24, -18, -12, -6, 0, 6, 12),
    float_nurses: int = 0,
    surge_multiplier: float = 1.0,
    time_limit_seconds: float = 5.0,
    policy: Optional[Union[WorkforcePolicy, Dict[str, Any]]] = None,
) -> pd.DataFrame:
    """
    Runs a CP-SAT sweep across multiple staff count deltas to quantify the curve
    of staff count -> coverage %, slot compliance %, shortfall, and utilization.
    """
    if base_staff_counts is not None:
        base = dict(base_staff_counts)
    else:
        _, db_meta = load_staff_pool_from_db()
        base = dict(db_meta.get("department_counts", DEFAULT_STAFF_COUNTS))
    total_base = sum(base.values())
    opt = NurseRosterOptimizer(time_limit_seconds=time_limit_seconds)
    rows = []

    for delta in deltas:
        target_total = max(len(base), total_base + int(delta))
        ratio = target_total / max(1, total_base)
        counts = {d: max(1, int(round(c * ratio))) for d, c in base.items()}
        diff = target_total - sum(counts.values())
        if diff != 0:
            depts_sorted = sorted(counts.keys(), key=lambda d: counts[d], reverse=True)
            for i in range(abs(diff)):
                d = depts_sorted[i % len(depts_sorted)]
                if diff > 0:
                    counts[d] += 1
                elif counts[d] > 1:
                    counts[d] -= 1

        res = opt.solve(
            staff_counts=counts, float_nurses=float_nurses, surge_multiplier=surge_multiplier, policy=policy
        )
        aud = res["audit"]
        rows.append({
            "Delta Staff": int(delta),
            "Total Nurses": sum(counts.values()),
            "Coverage (%)": aud["nurse_shift_coverage_pct"],
            "Slot Compliance (%)": aud["slot_compliance_pct"],
            "Nurse-Shift Shortfall": aud["total_nurse_shortfall"],
            "Uncovered Patient-Shifts": aud["estimated_uncovered_patient_shifts"],
            "Avg Hours/Nurse": aud["avg_weekly_hours"],
            "Utilization (%)": aud["utilization_pct"],
            "Labor Violations": aud["labor_rule_violations"],
            "Solver Status": res["status"],
            "Solve (ms)": res["solve_time_ms"],
        })

    return pd.DataFrame(rows)


# =========================================================================
# RBAC-Enforced Roster Persistence, Approval, Personal View & What-If Audit
# =========================================================================

def record_roster_generation_audit(
    roster_result: Dict[str, Any],
    actor_user: Optional[Dict[str, Any]] = None,
) -> None:
    """Persist an audit event whenever an authorized user generates a 7-day nurse roster."""
    from services.auth_service import log_audit_event, require_permission

    try:
        require_permission("optimization.view", actor_user)
    except Exception:
        return
    aud = roster_result.get("audit") or {}
    actor_uname = str((actor_user or {}).get("username") or "system").strip().lower()
    actor_role = str((actor_user or {}).get("role") or "ADMIN").strip().upper()
    log_audit_event(
        actor_username=actor_uname,
        actor_role=actor_role,
        action="roster.generate",
        target_id="7day_nurse_roster",
        target_type="nurse_roster",
        status="SUCCESS",
        details=(
            f"Generated 7-day CP-SAT nurse roster ({roster_result.get('total_nurses', 0)} staff, "
            f"coverage={aud.get('nurse_shift_coverage_pct', 0.0)}%, "
            f"labor_violations={aud.get('labor_rule_violations', 0)})"
        ),
    )


def approve_nurse_roster(
    roster_result: Dict[str, Any],
    roster_title: str = "Weekly 7-Day Nurse Roster",
    actor_user: Optional[Dict[str, Any]] = None,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Validate, persist, and approve a generated 7-day nurse roster in SQLite `approved_nurse_rosters`.
    Enforces 'roster.approve' permission (ADMIN only) and refuses invalid rosters with labor violations.
    """
    import json
    import sqlite3
    from config import DB_PATH, utc_now_str
    from services.auth_service import log_audit_event, require_permission

    require_permission("roster.approve", actor_user)
    actor_uname = str((actor_user or {}).get("username") or "admin").strip().lower()
    actor_role = str((actor_user or {}).get("role") or "ADMIN").strip().upper()

    if not roster_result or roster_result.get("status") not in ("OPTIMAL", "FEASIBLE"):
        raise ValueError("Cannot approve an infeasible or ungenerated nurse roster.")

    aud = roster_result.get("audit") or {}
    labor_viol = int(aud.get("labor_rule_violations", 0))
    if labor_viol > 0:
        raise ValueError(f"Cannot approve roster with {labor_viol} hard labor/safety constraint violations.")

    clean_title = str(roster_title or "Weekly 7-Day Nurse Roster").strip()[:120]
    day_labels = roster_result.get("day_labels") or []
    start_date = str(day_labels[0]) if day_labels else "Day 1"
    cov_pct = float(aud.get("nurse_shift_coverage_pct", 0.0))
    pol_ver = int((roster_result.get("policy") or {}).get("version", 1) or 1)
    total_nurses = int(roster_result.get("total_nurses", 0))
    now_ts = utc_now_str()

    att_df = roster_result.get("attendance_df")
    cov_df = roster_result.get("patient_care_df")
    roster_payload = {
        "day_labels": day_labels,
        "attendance_rows": att_df.to_dict(orient="records") if isinstance(att_df, pd.DataFrame) else [],
        "coverage_rows": cov_df.to_dict(orient="records") if isinstance(cov_df, pd.DataFrame) else [],
    }
    summary_payload = {
        "status": roster_result.get("status"),
        "solver": roster_result.get("solver"),
        "solve_time_ms": roster_result.get("solve_time_ms"),
        "audit": {k: v for k, v in aud.items() if k != "violation_details"},
        "workforce_summary": roster_result.get("workforce_summary", {}),
    }

    target_db = Path(db_path or DB_PATH)
    target_db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target_db))
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS approved_nurse_rosters (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                roster_title TEXT NOT NULL,
                start_date TEXT NOT NULL,
                generated_at TEXT NOT NULL,
                generated_by TEXT NOT NULL,
                approved_at TEXT,
                approved_by TEXT,
                status TEXT NOT NULL DEFAULT 'DRAFT',
                total_nurses INTEGER NOT NULL DEFAULT 0,
                coverage_pct REAL NOT NULL DEFAULT 0.0,
                hard_violations INTEGER NOT NULL DEFAULT 0,
                policy_version INTEGER NOT NULL DEFAULT 1,
                roster_json TEXT NOT NULL,
                summary_json TEXT NOT NULL
            )
        """)
        cur = conn.cursor()
        cur.execute(
            """
            INSERT INTO approved_nurse_rosters (
                roster_title, start_date, generated_at, generated_by,
                approved_at, approved_by, status, total_nurses,
                coverage_pct, hard_violations, policy_version,
                roster_json, summary_json
            ) VALUES (?, ?, ?, ?, ?, ?, 'APPROVED', ?, ?, ?, ?, ?, ?)
            """,
            (
                clean_title,
                start_date,
                now_ts,
                actor_uname,
                now_ts,
                actor_uname,
                total_nurses,
                cov_pct,
                labor_viol,
                pol_ver,
                json.dumps(roster_payload),
                json.dumps(summary_payload),
            ),
        )
        roster_id = int(cur.lastrowid)
        conn.commit()
    finally:
        conn.close()

    log_audit_event(
        actor_username=actor_uname,
        actor_role=actor_role,
        action="roster.approve",
        target_id=f"ROSTER-{roster_id}",
        target_type="nurse_roster",
        status="SUCCESS",
        details=(
            f"Approved 7-day nurse roster '{clean_title}' "
            f"(nurses={total_nurses}, coverage={cov_pct:.1f}%, hard_violations={labor_viol})"
        ),
    )

    return {
        "roster_id": roster_id,
        "roster_title": clean_title,
        "start_date": start_date,
        "approved_at": now_ts,
        "approved_by": actor_uname,
        "status": "APPROVED",
        "total_nurses": total_nurses,
        "coverage_pct": cov_pct,
        "hard_violations": labor_viol,
    }


def get_approved_roster_history(
    limit: int = 10,
    actor_user: Optional[Dict[str, Any]] = None,
    db_path: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """Retrieve approved roster metadata snapshots for authorized viewers."""
    import sqlite3
    from config import DB_PATH
    from services.auth_service import has_permission, require_permission

    if not actor_user or not any(
        has_permission(actor_user, p)
        for p in ("roster.view", "roster.view_own", "roster.view_summary", "optimization.view")
    ):
        require_permission("roster.view", actor_user)

    safe_limit = max(1, min(int(limit), 100))
    target_db = Path(db_path or DB_PATH)
    if not target_db.exists():
        return []
    conn = sqlite3.connect(str(target_db))
    conn.row_factory = sqlite3.Row
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='approved_nurse_rosters'"
        )
        if cur.fetchone()[0] == 0:
            return []
        cur.execute(
            """
            SELECT id, roster_title, start_date, generated_at, generated_by,
                   approved_at, approved_by, status, total_nurses,
                   coverage_pct, hard_violations, policy_version
            FROM approved_nurse_rosters
            ORDER BY id DESC
            LIMIT ?
            """,
            (safe_limit,),
        )
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def get_latest_approved_roster(
    actor_user: Optional[Dict[str, Any]] = None,
    db_path: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    """Load the latest persisted approved 7-day nurse roster for authorized roles."""
    import json
    import sqlite3
    from config import DB_PATH
    from services.auth_service import has_permission, require_permission

    if not actor_user or not any(
        has_permission(actor_user, p)
        for p in ("roster.view", "roster.view_own", "roster.view_summary", "optimization.view")
    ):
        require_permission("roster.view", actor_user)

    target_db = Path(db_path or DB_PATH)
    if not target_db.exists():
        return None
    conn = sqlite3.connect(str(target_db))
    conn.row_factory = sqlite3.Row
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='approved_nurse_rosters'"
        )
        if cur.fetchone()[0] == 0:
            return None
        cur.execute(
            "SELECT * FROM approved_nurse_rosters ORDER BY id DESC LIMIT 1"
        )
        row = cur.fetchone()
        if not row:
            return None
        out = dict(row)
        out["roster_data"] = json.loads(out.pop("roster_json", "{}"))
        out["summary_data"] = json.loads(out.pop("summary_json", "{}"))
        return out
    finally:
        conn.close()


def get_nurse_personal_roster(
    actor_user: Optional[Dict[str, Any]] = None,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Return ONLY the authenticated nurse's assigned weekly duty roster and department
    shift-coverage summary, never exposing other staff members' confidential records
    or full hospital roster administration data.
    """
    from services.auth_service import has_permission, require_permission

    if not actor_user or not (
        has_permission(actor_user, "roster.view_own") or has_permission(actor_user, "roster.view")
    ):
        require_permission("roster.view_own", actor_user)

    raw_dept = str(actor_user.get("department") or "ICU").strip()
    dept_lower = raw_dept.lower()
    if "icu" in dept_lower:
        target_dept = "ICU"
    elif "emergency" in dept_lower or dept_lower.startswith("ed"):
        target_dept = "Emergency"
    else:
        target_dept = "General Ward"

    approved = get_latest_approved_roster(actor_user=actor_user, db_path=db_path)
    if approved:
        rdata = approved.get("roster_data") or {}
        att_rows = rdata.get("attendance_rows") or []
        cov_rows = rdata.get("coverage_rows") or []
        day_labels = rdata.get("day_labels") or []
        roster_status = approved.get("status", "APPROVED")
        approved_by = approved.get("approved_by") or "-"
        approved_at = approved.get("approved_at") or "-"
    else:
        fc_dem = load_7day_forecast_demand()
        solved = NurseRosterOptimizer(time_limit_seconds=3.0).solve(
            start_date=fc_dem.get("start_date"),
            forecast_daily_arrivals=fc_dem.get("daily_ed_arrivals"),
        )
        att_rows = solved["attendance_df"].to_dict(orient="records")
        cov_rows = solved["patient_care_df"].to_dict(orient="records")
        day_labels = solved.get("day_labels") or []
        roster_status = "BASELINE PREVIEW (Pending Admin Approval)"
        approved_by = "Pending"
        approved_at = "-"

    dept_rows = [r for r in att_rows if str(r.get("Department", "")).lower() == target_dept.lower()]
    username_l = str(actor_user.get("username") or "").strip().lower()
    assigned_row = next(
        (
            r for r in dept_rows
            if username_l and (
                username_l in str(r.get("Staff ID", "")).lower()
                or username_l in str(r.get("Staff Name", "")).lower()
            )
        ),
        dept_rows[0] if dept_rows else (att_rows[0] if att_rows else {}),
    )
    dept_cov_rows = [r for r in cov_rows if str(r.get("Department", "")).lower() == target_dept.lower()]

    return {
        "nurse_username": actor_user.get("username"),
        "nurse_name": actor_user.get("full_name"),
        "department": target_dept,
        "roster_status": roster_status,
        "approved_by": approved_by,
        "approved_at": approved_at,
        "day_labels": day_labels,
        "assigned_slot": assigned_row,
        "department_coverage": dept_cov_rows,
    }


def run_audited_what_if(
    base_staff_counts: Dict[str, int],
    staff_delta: int,
    *,
    float_nurses: int = 0,
    surge_multiplier: float = 1.0,
    forecast_daily_arrivals: Optional[Sequence[float]] = None,
    time_limit_seconds: float = 2.0,
    policy: Optional[Union[WorkforcePolicy, Dict[str, Any]]] = None,
    actor_user: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Enforce 'whatif.run' RBAC permission, execute OR-Tools CP-SAT what-if analysis, and audit."""
    from services.auth_service import has_permission, log_audit_event, require_permission

    if not actor_user or not (
        has_permission(actor_user, "whatif.run") or has_permission(actor_user, "optimization.manage")
    ):
        require_permission("whatif.run", actor_user)

    res = run_staff_what_if(
        base_staff_counts=base_staff_counts,
        staff_delta=staff_delta,
        float_nurses=float_nurses,
        surge_multiplier=surge_multiplier,
        forecast_daily_arrivals=forecast_daily_arrivals,
        time_limit_seconds=time_limit_seconds,
        policy=policy,
    )
    actor_uname = str(actor_user.get("username") or "system").strip().lower()
    actor_role = str(actor_user.get("role") or "HOSPITAL_OPERATIONS_MANAGER").strip().upper()
    log_audit_event(
        actor_username=actor_uname,
        actor_role=actor_role,
        action="whatif.run",
        target_id=f"delta_{int(staff_delta):+d}",
        target_type="staffing_whatif",
        status="SUCCESS",
        details=(
            f"Ran CP-SAT staffing what-if (delta={int(staff_delta):+d}, "
            f"coverage={res['adjusted']['audit']['nurse_shift_coverage_pct']:.1f}%, "
            f"shortfall={res['adjusted']['audit']['total_nurse_shortfall']})"
        ),
    )
    return res


if __name__ == "__main__":
    import json
    opt = NurseRosterOptimizer()
    print("=== Baseline 7-Day Nurse Roster (CP-SAT) ===")
    res = opt.solve()
    print(f"Status: {res['status']} | Optimal: {res['is_optimal']} | Time: {res['solve_time_ms']} ms")
    print(f"Total Nurses: {res['total_nurses']} ({res['staff_counts']})")
    print(f"Labor Rule Violations: {res['audit']['labor_rule_violations']} | Ratio Shortfalls: {res['audit']['ratio_shortfall_slots']}")
    print(f"Coverage: {res['audit']['nurse_shift_coverage_pct']}% | Slot Compliance: {res['audit']['slot_compliance_pct']}%")
    print(pd.DataFrame(res["audit"]["rule_checks"]).to_string(index=False))
    print("\n=== What-If Staff Count Sweep ===")
    sweep = sweep_staff_counts()
    print(sweep.to_string(index=False))
