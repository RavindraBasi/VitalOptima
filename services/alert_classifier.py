"""
VitalOptima Alert Classifier & Language-Neutral Event Model (R5.2 Stage 1)

Defines the 4 canonical severities (CRITICAL, WARNING, INFO, SUCCESS),
operational categories, deterministic deduplication fingerprints, and
threshold-based classification rules grounded in existing VitalOptima metrics.
"""
from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict

from config import get_ist_now

SEVERITY_CRITICAL = "CRITICAL"
SEVERITY_WARNING = "WARNING"
SEVERITY_INFO = "INFO"
SEVERITY_SUCCESS = "SUCCESS"

VALID_SEVERITIES = (SEVERITY_CRITICAL, SEVERITY_WARNING, SEVERITY_INFO, SEVERITY_SUCCESS)

SEVERITY_RANK = {
    SEVERITY_CRITICAL: 0,
    SEVERITY_WARNING: 1,
    SEVERITY_INFO: 2,
    SEVERITY_SUCCESS: 3,
}

CATEGORY_STAFFING = "STAFFING"
CATEGORY_CAPACITY = "CAPACITY"
CATEGORY_FORECASTING = "FORECASTING"
CATEGORY_INVENTORY = "INVENTORY"
CATEGORY_OPTIMIZATION = "OPTIMIZATION"
CATEGORY_ROSTERING = "ROSTERING"


@dataclass(frozen=True)
class AlertThresholds:
    """
    Documented alert classification thresholds for R5.2 Stage 1.
    - capacity_warning_pct (80.0%) / icu_warning_pct (85.0%): Pre-existing in DashboardSummarizerService.
    - capacity_critical_pct (90.0%): Pre-existing 90% Capacity Risk Barrier in ai_insights.py / grok_client.py.
    - staffing_critical_coverage_pct (85.0%) & icu_critical_shortfall (2): Newly introduced defaults
      representing severe understaffing (>15% gap) or multi-nurse ICU deficit.
    - forecast_surge_warning_pct (15.0%) & forecast_surge_critical_pct (25.0%): Newly introduced defaults
      aligned with VitalOptima's +15% default surge check and +25% severe surge escalation.
    """

    capacity_warning_pct: float = 80.0
    icu_warning_pct: float = 85.0
    capacity_critical_pct: float = 90.0
    staffing_critical_coverage_pct: float = 85.0
    icu_critical_shortfall: int = 2
    forecast_surge_warning_pct: float = 15.0
    forecast_surge_critical_pct: float = 25.0


DEFAULT_ALERT_THRESHOLDS = AlertThresholds()


@dataclass
class AlertEvent:
    """Language-neutral internal representation of a VitalOptima alert."""

    alert_id: str
    fingerprint: str
    category: str
    severity: str
    title_key: str
    description_key: str
    params: Dict[str, Any]
    fallback_title: str
    fallback_desc: str
    source_module: str
    resource: str
    user_scope: str = "ALL"
    timestamp: str = ""
    is_read: bool = False
    is_dismissed: bool = False
    is_resolved: bool = False
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "alert_id": self.alert_id,
            "fingerprint": self.fingerprint,
            "category": self.category,
            "severity": self.severity,
            "title_key": self.title_key,
            "description_key": self.description_key,
            "params": dict(self.params),
            "fallback_title": self.fallback_title,
            "fallback_desc": self.fallback_desc,
            "source_module": self.source_module,
            "resource": self.resource,
            "user_scope": self.user_scope,
            "timestamp": self.timestamp,
            "is_read": self.is_read,
            "is_dismissed": self.is_dismissed,
            "is_resolved": self.is_resolved,
            "metadata": dict(self.metadata),
        }


def compute_fingerprint(category: str, event_code: str, resource: str = "", condition_key: str = "") -> str:
    """Generates a deterministic, language-independent SHA-256 fingerprint."""
    raw = "|".join([
        str(category).strip().upper(),
        str(event_code).strip().lower(),
        str(resource).strip().lower(),
        str(condition_key).strip().lower(),
    ])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _now_ist_str() -> str:
    try:
        return get_ist_now().strftime("%Y-%m-%d %H:%M IST")
    except Exception:
        return datetime.now().strftime("%Y-%m-%d %H:%M")


def classify_staffing_gap(
    department: str,
    available: int,
    required: int,
    source_module: str = "Staffing Monitor",
    thresholds: AlertThresholds = DEFAULT_ALERT_THRESHOLDS,
) -> AlertEvent | None:
    """Classifies a department nurse/staffing gap against required headcount."""
    shortfall = max(0, int(required) - int(available))
    if shortfall <= 0 or required <= 0:
        return None
    coverage_pct = round(100.0 * int(available) / max(1, int(required)), 1)
    dept_lower = str(department).lower()
    is_critical = (
        coverage_pct < thresholds.staffing_critical_coverage_pct
        or ("icu" in dept_lower and shortfall >= thresholds.icu_critical_shortfall)
    )
    severity = SEVERITY_CRITICAL if is_critical else SEVERITY_WARNING
    fp = compute_fingerprint(CATEGORY_STAFFING, "staffing_gap", department, severity)
    return AlertEvent(
        alert_id=f"alt_{uuid.uuid4().hex[:12]}",
        fingerprint=fp,
        category=CATEGORY_STAFFING,
        severity=severity,
        title_key="alert_staffing_gap_title",
        description_key="alert_staffing_gap_desc",
        params={"department": department, "available": available, "required": required, "shortfall": shortfall},
        fallback_title=f"Staffing Shortage: {department}",
        fallback_desc=f"{available} available vs {required} required (-{shortfall} shortfall).",
        source_module=source_module,
        resource=department,
        user_scope="ADMIN",
        timestamp=_now_ist_str(),
        metadata={"available": available, "required": required, "shortfall": shortfall, "coverage_pct": coverage_pct},
    )


def classify_capacity_risk(
    unit_name: str,
    occupied: int,
    total: int,
    warning_threshold_pct: float = 80.0,
    critical_threshold_pct: float = 90.0,
    source_module: str = "Bed Capacity",
) -> AlertEvent | None:
    """Classifies ICU or ward capacity utilization using VitalOptima's 80%/85% warning & 90% risk barrier."""
    if total <= 0:
        return None
    util_pct = round(100.0 * occupied / total, 1)
    if util_pct < warning_threshold_pct:
        return None
    severity = SEVERITY_CRITICAL if util_pct >= critical_threshold_pct else SEVERITY_WARNING
    fp = compute_fingerprint(CATEGORY_CAPACITY, "capacity_risk", unit_name, severity)
    return AlertEvent(
        alert_id=f"alt_{uuid.uuid4().hex[:12]}",
        fingerprint=fp,
        category=CATEGORY_CAPACITY,
        severity=severity,
        title_key="alert_capacity_risk_title",
        description_key="alert_capacity_risk_desc",
        params={"unit": unit_name, "util_pct": util_pct, "occupied": occupied, "total": total},
        fallback_title=f"Capacity Risk: {unit_name} ({util_pct}%)",
        fallback_desc=f"{occupied}/{total} beds occupied ({util_pct}% utilization).",
        source_module=source_module,
        resource=unit_name,
        user_scope="ALL",
        timestamp=_now_ist_str(),
        metadata={"occupied": occupied, "total": total, "utilization_pct": util_pct},
    )


def classify_inventory_stock(
    item_id: str,
    item_name: str,
    closing_stock: int,
    reorder_level: int,
    source_module: str = "Inventory Telemetry",
) -> AlertEvent | None:
    """Classifies inventory stockouts (<= 0 -> CRITICAL) and low-stock warnings (<= reorder_level -> WARNING)."""
    if closing_stock > reorder_level:
        return None
    if closing_stock <= 0:
        severity = SEVERITY_CRITICAL
        title_key = "alert_stockout_title"
        desc_key = "alert_stockout_desc"
        fb_title = f"Critical Stockout: {item_name} ({item_id})"
        fb_desc = f"Closing stock is {closing_stock} units (reorder level: {reorder_level})."
    else:
        severity = SEVERITY_WARNING
        title_key = "alert_low_stock_title"
        desc_key = "alert_low_stock_desc"
        fb_title = f"Low Stock Warning: {item_name} ({item_id})"
        fb_desc = f"Closing stock {closing_stock} is at or below reorder threshold ({reorder_level})."
    fp = compute_fingerprint(CATEGORY_INVENTORY, "inventory_level", item_id, severity)
    return AlertEvent(
        alert_id=f"alt_{uuid.uuid4().hex[:12]}",
        fingerprint=fp,
        category=CATEGORY_INVENTORY,
        severity=severity,
        title_key=title_key,
        description_key=desc_key,
        params={"item_name": item_name, "item_id": item_id, "stock": closing_stock, "reorder_level": reorder_level},
        fallback_title=fb_title,
        fallback_desc=fb_desc,
        source_module=source_module,
        resource=item_id,
        user_scope="ADMIN",
        timestamp=_now_ist_str(),
        metadata={"closing_stock": closing_stock, "reorder_level": reorder_level},
    )


def classify_forecast_event(
    peak_arrivals: float,
    baseline_avg_arrivals: float = 0.0,
    peak_hour: str = "",
    completed: bool = True,
    source_module: str = "Demand Forecasting",
    thresholds: AlertThresholds = DEFAULT_ALERT_THRESHOLDS,
) -> AlertEvent:
    """Classifies forecast completion (INFO) or predicted demand surge."""
    surge_pct = 0.0
    if baseline_avg_arrivals > 0:
        surge_pct = round(100.0 * (peak_arrivals - baseline_avg_arrivals) / baseline_avg_arrivals, 1)

    if surge_pct >= thresholds.forecast_surge_critical_pct:
        severity = SEVERITY_CRITICAL
        title_key = "alert_forecast_surge_title"
        desc_key = "alert_forecast_surge_desc"
        fb_title = f"Emergency Demand Surge Predicted (+{surge_pct}%)"
        fb_desc = f"Peak projected arrivals: {peak_arrivals}/hr at {peak_hour}."
        cond = f"surge_crit_{peak_hour}"
    elif surge_pct >= thresholds.forecast_surge_warning_pct:
        severity = SEVERITY_WARNING
        title_key = "alert_forecast_surge_title"
        desc_key = "alert_forecast_surge_desc"
        fb_title = f"Elevated Demand Forecast (+{surge_pct}%)"
        fb_desc = f"Peak projected arrivals: {peak_arrivals}/hr at {peak_hour}."
        cond = f"surge_warn_{peak_hour}"
    else:
        severity = SEVERITY_INFO
        title_key = "alert_forecast_done_title"
        desc_key = "alert_forecast_done_desc"
        fb_title = "Demand Forecast Generated"
        fb_desc = f"Forecast updated; peak projected arrivals {peak_arrivals}/hr at {peak_hour}."
        cond = "forecast_completed"

    fp = compute_fingerprint(CATEGORY_FORECASTING, "forecast_event", peak_hour or "7d", cond)
    return AlertEvent(
        alert_id=f"alt_{uuid.uuid4().hex[:12]}",
        fingerprint=fp,
        category=CATEGORY_FORECASTING,
        severity=severity,
        title_key=title_key,
        description_key=desc_key,
        params={"surge_pct": surge_pct, "peak_arrivals": peak_arrivals, "peak_hour": peak_hour or "N/A"},
        fallback_title=fb_title,
        fallback_desc=fb_desc,
        source_module=source_module,
        resource="ED Forecast",
        user_scope="ADMIN",
        timestamp=_now_ist_str(),
        metadata={"peak_arrivals": peak_arrivals, "surge_pct": surge_pct, "completed": completed},
    )


def classify_rostering_result(roster_result: Dict[str, Any], source_module: str = "R2 Nurse Rostering") -> AlertEvent:
    """Classifies actual NurseRosterOptimizer.solve() results."""
    status = str(roster_result.get("status", "UNKNOWN")).upper()
    audit = roster_result.get("audit", {}) or {}
    violations = int(audit.get("total_violations", 0) or 0)
    shortage = int(audit.get("total_shortfall", 0) or 0)
    if shortage == 0:
        wf = roster_result.get("workforce_summary", {}) or {}
        shortage = int(wf.get("unfilled_shifts", 0) or 0)

    if status not in ("OPTIMAL", "FEASIBLE") or violations > 0:
        severity = SEVERITY_CRITICAL
        title_key = "alert_roster_fail_title"
        desc_key = "alert_roster_fail_desc"
        fb_title = f"Nurse Roster Validation / Solver Issue ({status})"
        fb_desc = f"Solver status: {status}, violations: {violations}, unfilled shifts: {shortage}."
        cond = f"{status}_v{violations}"
    elif shortage > 0:
        severity = SEVERITY_WARNING
        title_key = "alert_roster_gap_title"
        desc_key = "alert_roster_gap_desc"
        fb_title = f"Nurse Roster Unfilled Shifts ({shortage})"
        fb_desc = f"7-day roster solved ({status}) with {shortage} unfilled shift(s) and 0 labor violations."
        cond = f"gap_{shortage}"
    else:
        severity = SEVERITY_SUCCESS
        title_key = "alert_roster_ok_title"
        desc_key = "alert_roster_ok_desc"
        fb_title = "7-Day Nurse Roster Generated (Zero Violations)"
        fb_desc = f"Solver status: {status}, 0 constraint violations, full shift coverage."
        cond = "optimal_zero_violations"

    fp = compute_fingerprint(CATEGORY_ROSTERING, "roster_solve", "7day_roster", cond)
    return AlertEvent(
        alert_id=f"alt_{uuid.uuid4().hex[:12]}",
        fingerprint=fp,
        category=CATEGORY_ROSTERING,
        severity=severity,
        title_key=title_key,
        description_key=desc_key,
        params={"status": status, "violations": violations, "shortage": shortage},
        fallback_title=fb_title,
        fallback_desc=fb_desc,
        source_module=source_module,
        resource="7-Day Nurse Roster",
        user_scope="ADMIN",
        timestamp=_now_ist_str(),
        metadata={"status": status, "violations": violations, "shortage": shortage},
    )


def classify_optimization_result(opt_result: Dict[str, Any], source_module: str = "MILP Optimization") -> AlertEvent:
    """Classifies actual ResourceOptimizer.optimize() MILP results."""
    status = str(opt_result.get("status", "Optimal")).upper()
    unmet = int(opt_result.get("unmet_demand", 0) or 0)
    realloc = int(opt_result.get("total_reallocated", opt_result.get("reallocated_patients", 0)) or 0)

    if "INFEASIBLE" in status or "FAIL" in status or unmet > 0:
        severity = SEVERITY_CRITICAL
        title_key = "alert_opt_fail_title"
        desc_key = "alert_opt_fail_desc"
        fb_title = f"Resource Optimization Unmet Demand ({unmet})"
        fb_desc = f"MILP status: {status}, unmet acute demand: {unmet}."
        cond = f"{status}_u{unmet}"
    else:
        severity = SEVERITY_SUCCESS
        title_key = "alert_opt_ok_title"
        desc_key = "alert_opt_ok_desc"
        fb_title = "Resource Optimization Completed"
        fb_desc = f"MILP status: {status}, {realloc} patients/resources reallocated, 0 unmet demand."
        cond = "optimal_ok"

    fp = compute_fingerprint(CATEGORY_OPTIMIZATION, "milp_optimize", "hospital_milp", cond)
    return AlertEvent(
        alert_id=f"alt_{uuid.uuid4().hex[:12]}",
        fingerprint=fp,
        category=CATEGORY_OPTIMIZATION,
        severity=severity,
        title_key=title_key,
        description_key=desc_key,
        params={"status": status, "unmet": unmet, "reallocated": realloc},
        fallback_title=fb_title,
        fallback_desc=fb_desc,
        source_module=source_module,
        resource="MILP Optimizer",
        user_scope="ADMIN",
        timestamp=_now_ist_str(),
        metadata={"status": status, "unmet_demand": unmet, "reallocated": realloc},
    )
