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
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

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
    "Morning": "07:00–15:00",
    "Evening": "15:00–23:00",
    "Night": "23:00–07:00",
}
SHIFT_START_HOUR: Dict[str, int] = {"Morning": 7, "Evening": 15, "Night": 23}
SHIFT_END_HOUR: Dict[str, int] = {"Morning": 15, "Evening": 23, "Night": 31}  # +24 for next day 07:00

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
    forecast_csv: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    Consumes the 7-day forecasted patient demand from ml_outputs/forecast_next_days.csv
    (produced by VitalOptima's forecasting pipeline) and returns dates, daily ED arrivals,
    daily inpatient admissions, and ICU admissions.
    """
    path = forecast_csv or (PROJECT_ROOT / "ml_outputs" / "forecast_next_days.csv")
    if path.exists():
        df = pd.read_csv(path).head(7)
        if not df.empty and "forecast_emergency_arrivals" in df.columns:
            return {
                "source": str(path.relative_to(PROJECT_ROOT)),
                "start_date": str(df["date"].iloc[0]) if "date" in df.columns else None,
                "dates": df["date"].astype(str).tolist() if "date" in df.columns else [],
                "daily_ed_arrivals": [float(x) for x in df["forecast_emergency_arrivals"]],
                "daily_admissions": [float(x) for x in df.get("forecast_admissions", pd.Series([48.0] * len(df)))],
                "daily_icu_admissions": [float(x) for x in df.get("forecast_icu_admissions", pd.Series([4.5] * len(df)))],
                "shift_shares": get_shift_demand_shares(),
            }
    return {
        "source": "default_baseline",
        "start_date": None,
        "dates": [],
        "daily_ed_arrivals": [178.0] * 7,
        "daily_admissions": [48.0] * 7,
        "daily_icu_admissions": [4.5] * 7,
        "shift_shares": get_shift_demand_shares(),
    }

MAX_SHIFTS_PER_WEEK = 5        # 5 * 8h = 40h
MAX_HOURS_PER_WEEK = 40
MIN_REST_HOURS = 11
MIN_DAYS_OFF = 2
MAX_CONSECUTIVE_NIGHTS = 3

# Precomputed forbidden (shift_day_d, shift_day_d_plus_1) transitions violating 11h rest
FORBIDDEN_TRANSITIONS: Tuple[Tuple[str, str], ...] = tuple(
    (s1, s2)
    for s1 in SHIFT_NAMES
    for s2 in SHIFT_NAMES
    if (24 + SHIFT_START_HOUR[s2] - SHIFT_END_HOUR[s1]) < MIN_REST_HOURS
)


@dataclass(frozen=True)
class Nurse:
    nurse_id: str
    name: str
    home_department: str
    certified_departments: Tuple[str, ...]
    role: str = "Registered Nurse"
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

    nurses = build_nurse_pool(staff_counts=dept_counts, float_nurses=float_nurses, source_table="staffing_roster")
    metadata = {
        "table_used": "staffing_roster",
        "records_loaded": int(len(df_roster)),
        "eligible_roles": [k[1] for k in ELIGIBLE_ROSTER_ROLE_MAP],
        "excluded_roles": excluded_roles,
        "missing_fields": ["staff_id", "staff_name", "individual_availability"],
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

        seen_ids.add(sid)
        nurses.append(
            Nurse(
                nurse_id=sid,
                name=str(row.get("staff_name") or sid).strip(),
                home_department=dept,
                certified_departments=(dept,),
                role=role,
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
    max_hours_per_week: int = MAX_HOURS_PER_WEEK,
    min_rest_hours: int = MIN_REST_HOURS,
    max_consecutive_nights: int = MAX_CONSECUTIVE_NIGHTS,
    min_days_off: int = MIN_DAYS_OFF,
) -> Dict[str, Any]:
    """
    Independently verifies every labor, safety, certification, and ratio rule
    directly from the generated assignment rows.

    Distinguishes:
      - labor_rule_violations: violations of nurse safety/labor/skill rules (target = 0)
      - ratio_shortfall_slots: shift slots where assigned nurses < ratio-required nurses
      - total_nurse_shortfall: sum of missing nurse-shifts across all slots
    """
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

    # Rule 2: Minimum rest hours between consecutive shifts (>= 11h)
    r2_count = 0
    for nurse in nurses:
        for d in range(num_days - 1):
            today = by_nurse_day.get((nurse.nurse_id, d), [])
            tomorrow = by_nurse_day.get((nurse.nurse_id, d + 1), [])
            for a1 in today:
                for a2 in tomorrow:
                    rest = 24 + SHIFT_START_HOUR[a2["shift"]] - SHIFT_END_HOUR[a1["shift"]]
                    if rest < min_rest_hours:
                        r2_count += 1
                        violations.append(
                            f"Rule 2 violation: {nurse.nurse_id} worked {a1['shift']} (day {d + 1}) "
                            f"then {a2['shift']} (day {d + 2}) with only {rest}h rest (< {min_rest_hours}h)."
                        )
    rule_checks.append({
        "rule": f"Minimum {min_rest_hours}h rest between consecutive shifts",
        "category": "Safety / Labor",
        "limit": f">= {min_rest_hours}h rest",
        "violations": r2_count,
        "status": "PASS" if r2_count == 0 else "FAIL",
    })

    # Rule 3: Maximum 40 working hours per nurse per 7-day week
    r3_count = 0
    nurse_hours: Dict[str, int] = {}
    for nurse in nurses:
        hrs = sum(
            SHIFT_HOURS[r["shift"]]
            for d in range(num_days)
            for r in by_nurse_day.get((nurse.nurse_id, d), [])
        )
        nurse_hours[nurse.nurse_id] = hrs
        if hrs > max_hours_per_week:
            r3_count += 1
            violations.append(
                f"Rule 3 violation: {nurse.nurse_id} scheduled {hrs}h (> {max_hours_per_week}h max)."
            )
    rule_checks.append({
        "rule": f"Maximum {max_hours_per_week} working hours per week",
        "category": "Labor",
        "limit": f"<= {max_hours_per_week}h / {num_days} days",
        "violations": r3_count,
        "status": "PASS" if r3_count == 0 else "FAIL",
    })

    # Rule 4: Minimum 2 days off per 7-day week
    r4_count = 0
    for nurse in nurses:
        days_worked = sum(1 for d in range(num_days) if by_nurse_day.get((nurse.nurse_id, d)))
        days_off = num_days - days_worked
        if days_off < min_days_off:
            r4_count += 1
            violations.append(
                f"Rule 4 violation: {nurse.nurse_id} has only {days_off} days off (< {min_days_off})."
            )
    rule_checks.append({
        "rule": f"Minimum {min_days_off} days off per {num_days}-day week",
        "category": "Labor",
        "limit": f">= {min_days_off} days off",
        "violations": r4_count,
        "status": "PASS" if r4_count == 0 else "FAIL",
    })

    # Rule 5: Maximum 3 consecutive night shifts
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
        if max_streak > max_consecutive_nights:
            r5_count += 1
            violations.append(
                f"Rule 5 violation: {nurse.nurse_id} worked {max_streak} consecutive nights "
                f"(> {max_consecutive_nights})."
            )
    rule_checks.append({
        "rule": f"Maximum {max_consecutive_nights} consecutive night shifts",
        "category": "Fatigue Safety",
        "limit": f"<= {max_consecutive_nights} nights",
        "violations": r5_count,
        "status": "PASS" if r5_count == 0 else "FAIL",
    })

    # Rule 6: Skill / department certification match
    r6_count = 0
    for row in assignments:
        nurse = nurse_map.get(row["nurse_id"])
        if nurse is None or row["department"] not in nurse.certified_departments:
            r6_count += 1
            violations.append(
                f"Rule 6 violation: {row['nurse_id']} is not certified for {row['department']}."
            )
    rule_checks.append({
        "rule": "Skill & department certification match",
        "category": "Clinical Governance",
        "limit": "100% certified",
        "violations": r6_count,
        "status": "PASS" if r6_count == 0 else "FAIL",
    })

    # Rule 7: Nurse-to-patient acuity ratio per (day, shift, department)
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

    labor_violations = r1_count + r2_count + r3_count + r4_count + r5_count + r6_count
    total_violations = labor_violations + ratio_shortfall_slots

    hours_list = list(nurse_hours.values())
    avg_hours = sum(hours_list) / max(1, len(hours_list))
    max_hours_actual = max(hours_list) if hours_list else 0
    utilization_pct = 100.0 * avg_hours / max(1, max_hours_per_week)

    return {
        "rule_checks": rule_checks,
        "total_available_nurses": len(nurses),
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
        "nurse_shift_coverage_pct": round(nurse_shift_coverage_pct, 1),
        "estimated_uncovered_patient_shifts": round(total_patients_uncovered, 1),
        "avg_weekly_hours": round(avg_hours, 1),
        "max_weekly_hours": max_hours_actual,
        "utilization_pct": round(utilization_pct, 1),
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
    ) -> Dict[str, Any]:
        """
        Builds and solves the CP-SAT nurse rostering problem.

        Uses exact department decomposition when float_nurses == 0 (since dedicated
        pools are mathematically independent) plus two-phase lexicographic optimization:
          Phase 1: Minimize total acuity-ratio shortfall (proves minimum deficit fast).
          Phase 2: Lock shortfall at optimum, then balance workload and night equity.

        Args:
            staff_counts: Optional nurses per department override (used for What-If).
            float_nurses: Cross-certified float nurses usable in any department.
            num_days: Scheduling horizon (default 7).
            start_date: Optional YYYY-MM-DD start date.
            surge_multiplier: Demand multiplier on patient census.
            forecast_daily_arrivals: Optional 7-day forecasted daily ED arrivals.
            require_full_coverage: If True, forbids shortfall slack (returns INFEASIBLE
                if understaffed). If False, minimizes shortfall while strictly enforcing
                all labor and safety constraints.
            nurses: Optional explicit list of Nurse objects.
            staff_df: Optional DataFrame of individual staff records.
            use_db_staff: If True and no explicit pool/counts given, loads eligible
                staff from VitalOptima's existing `staffing_roster` database table.
        """
        if not CPSAT_AVAILABLE or cp_model is None:
            raise RuntimeError("OR-Tools CP-SAT is required for nurse roster optimization.")

        t0 = time.perf_counter()
        data_source_info: Dict[str, Any] = {}
        if nurses is not None:
            data_source_info = {"table_used": "explicit_nurse_pool", "total_eligible_staff": len(nurses)}
        elif staff_df is not None:
            nurses = build_nurse_pool_from_records(staff_df)
            data_source_info = {"table_used": "staff_records", "total_eligible_staff": len(nurses)}
        elif staff_counts is None and use_db_staff:
            nurses, data_source_info = load_staff_pool_from_db(
                float_nurses=float_nurses,
                max_shifts_per_week=max_shifts_per_week,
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
            # Exact department decomposition: solve each department independently
            assignments: List[Dict[str, Any]] = []
            roster_grid: Dict[str, Dict[str, str]] = {n.nurse_id: {dl: "OFF" for dl in day_labels} for n in nurses}
            nurse_shift_counts: Dict[str, int] = {n.nurse_id: 0 for n in nurses}
            nurse_night_counts: Dict[str, int] = {n.nurse_id: 0 for n in nurses}
            assigned_per_slot: Dict[Tuple[int, str, str], int] = {}
            sub_statuses: List[str] = []
            all_optimal = True
            total_obj = 0.0

            for dept in departments:
                dept_nurses = [n for n in nurses if n.home_department == dept]
                dept_reqs = {k: v for k, v in requirements.items() if k[2] == dept}
                sub = self._solve_subproblem(
                    nurses=dept_nurses,
                    departments=[dept],
                    requirements=dept_reqs,
                    day_labels=day_labels,
                    num_days=num_days,
                    require_full_coverage=require_full_coverage,
                    max_shifts_per_week=max_shifts_per_week,
                    max_consecutive_nights=max_consecutive_nights,
                )
                sub_statuses.append(sub["status"])
                all_optimal = all_optimal and sub["is_optimal"]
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
        else:
            sub = self._solve_subproblem(
                nurses=nurses,
                departments=departments,
                requirements=requirements,
                day_labels=day_labels,
                num_days=num_days,
                require_full_coverage=require_full_coverage,
                max_shifts_per_week=max_shifts_per_week,
                max_consecutive_nights=max_consecutive_nights,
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

        solve_ms = round((time.perf_counter() - t0) * 1000, 1)

        # Build roster DataFrame (one row per nurse)
        roster_rows = []
        for nurse in nurses:
            row = {
                "Staff ID": nurse.nurse_id,
                "Staff Name": nurse.name,
                "Department": nurse.home_department,
                "Role": nurse.role,
                **roster_grid[nurse.nurse_id],
                "Shifts": nurse_shift_counts[nurse.nurse_id],
                "Nights": nurse_night_counts[nurse.nurse_id],
                "Hours": nurse_shift_counts[nurse.nurse_id] * 8,
            }
            roster_rows.append(row)
        roster_df = pd.DataFrame(roster_rows)

        # Build coverage DataFrame (one row per day x shift x department)
        cov_rows = []
        for d in range(num_days):
            for shift in SHIFT_NAMES:
                for dept in departments:
                    req = requirements[(d, shift, dept)]
                    assigned = assigned_per_slot.get((d, shift, dept), 0)
                    needed = req["required_nurses"]
                    shortfall = max(0, needed - assigned)
                    cov_rows.append({
                        "Day": day_labels[d],
                        "Shift": shift,
                        "Time": SHIFT_TIMES[shift],
                        "Department": dept,
                        "Patients": req["patients"],
                        "Ratio": DEPT_RATIO_LABELS[dept],
                        "Required": needed,
                        "Assigned": assigned,
                        "Shortfall": shortfall,
                        "Status": "OK" if shortfall == 0 else f"Short -{shortfall}",
                    })
        coverage_df = pd.DataFrame(cov_rows)

        # Independent audit (zero solver trust)
        audit = verify_roster(
            assignments=assignments,
            nurses=nurses,
            requirements=requirements,
            num_days=num_days,
            max_consecutive_nights=max_consecutive_nights,
        )

        actual_staff_counts = {
            dept: sum(1 for n in nurses if n.home_department == dept) for dept in departments
        }
        allocated_ids = sorted({a["nurse_id"] for a in assignments})
        unassigned_ids = [n.nurse_id for n in nurses if nurse_shift_counts[n.nurse_id] == 0]

        return {
            "status": status_name,
            "is_optimal": is_optimal,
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
            "coverage_df": coverage_df,
            "audit": audit,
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
    ) -> Dict[str, Any]:
        """Two-phase lexicographic CP-SAT solve with symmetry breaking."""
        model = cp_model.CpModel()

        # Decision variables: x[(n_idx, d, shift, dept)] in {0, 1}
        x: Dict[Tuple[int, int, str, str], Any] = {}
        for n_idx, nurse in enumerate(nurses):
            for d in range(num_days):
                for shift in SHIFT_NAMES:
                    for dept in nurse.certified_departments:
                        if dept in departments:
                            x[(n_idx, d, shift, dept)] = model.NewBoolVar(
                                f"x_{n_idx}_{d}_{shift[0]}_{dept[:2]}"
                            )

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

        # Constraint 1: At most 1 shift per nurse per day
        for n_idx in range(len(nurses)):
            for d in range(num_days):
                model.Add(sum(works_shift[(n_idx, d, s)] for s in SHIFT_NAMES) <= 1)

        # Constraint 2: Minimum 11h rest (forbidden consecutive-day shift transitions)
        for n_idx in range(len(nurses)):
            for d in range(num_days - 1):
                for s1, s2 in FORBIDDEN_TRANSITIONS:
                    model.Add(
                        works_shift[(n_idx, d, s1)] + works_shift[(n_idx, d + 1, s2)] <= 1
                    )

        # Constraint 3 & 4: Max shifts/week (<= 40h, implies >= 2 days off for 7 days)
        nurse_total_shifts: List[Any] = []
        nurse_night_shifts: List[Any] = []
        for n_idx in range(len(nurses)):
            total_s = sum(
                works_shift[(n_idx, d, s)]
                for d in range(num_days)
                for s in SHIFT_NAMES
            )
            model.Add(total_s <= max_shifts_per_week)

            t_var = model.NewIntVar(0, max_shifts_per_week, f"tot_{n_idx}")
            model.Add(t_var == total_s)
            nurse_total_shifts.append(t_var)

            n_var = model.NewIntVar(0, num_days, f"night_{n_idx}")
            model.Add(n_var == sum(works_shift[(n_idx, d, "Night")] for d in range(num_days)))
            nurse_night_shifts.append(n_var)

        # Symmetry breaking among identical nurses (same certified pool)
        for i in range(len(nurses) - 1):
            if nurses[i].certified_departments == nurses[i + 1].certified_departments:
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

        # Phase 1: Minimize total shortfall (solves to proven optimal almost instantly!)
        solver = cp_model.CpSolver()
        solver.parameters.num_search_workers = self.num_workers
        solver.parameters.random_seed = 42

        total_sf_expr = sum(shortfall_vars) if shortfall_vars else 0
        if not require_full_coverage and shortfall_vars:
            model.Minimize(total_sf_expr)
            solver.parameters.max_time_in_seconds = max(2.0, self.time_limit_seconds * 0.6)
            status_1 = solver.Solve(model)
            if status_1 not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
                return {"status": solver.StatusName(status_1), "is_optimal": False, "objective_value": float("inf")}
            opt_shortfall = int(round(solver.ObjectiveValue()))
            is_sf_optimal = status_1 == cp_model.OPTIMAL

            # Lock shortfall at proven optimum for Phase 2 fairness polish
            model.Add(total_sf_expr == opt_shortfall)
        else:
            opt_shortfall = 0
            is_sf_optimal = True

        # Phase 2: Minimize overstaffing + night spread + total shift spread
        model.Minimize(
            20 * sum(overstaff_vars) + 15 * (max_n - min_n) + 10 * (max_s - min_s)
        )
        solver2 = cp_model.CpSolver()
        solver2.parameters.num_search_workers = self.num_workers
        solver2.parameters.random_seed = 42
        solver2.parameters.max_time_in_seconds = max(0.3, min(0.6, self.time_limit_seconds * 0.15))
        status_2 = solver2.Solve(model)

        if status_2 in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            active_solver = solver2
            status_name = "OPTIMAL" if (is_sf_optimal and status_2 == cp_model.OPTIMAL) else (
                "OPTIMAL" if (is_sf_optimal and opt_shortfall >= 0 and not require_full_coverage) else solver2.StatusName(status_2)
            )
            is_optimal = is_sf_optimal
            obj_val = float(10000 * opt_shortfall + solver2.ObjectiveValue())
        elif not require_full_coverage and shortfall_vars:
            active_solver = solver
            status_name = "OPTIMAL" if is_sf_optimal else "FEASIBLE"
            is_optimal = is_sf_optimal
            obj_val = float(10000 * opt_shortfall)
        else:
            return {"status": solver2.StatusName(status_2), "is_optimal": False, "objective_value": float("inf")}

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
                    "hours": SHIFT_HOURS[shift],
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
    )
    res_adj = opt.solve(
        staff_counts=adjusted,
        float_nurses=float_nurses,
        surge_multiplier=surge_multiplier,
        forecast_daily_arrivals=forecast_daily_arrivals,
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

        res = opt.solve(staff_counts=counts, float_nurses=float_nurses, surge_multiplier=surge_multiplier)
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
