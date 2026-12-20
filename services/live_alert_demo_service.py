"""
VitalOptima Isolated Live Alert Demonstration Service (R5)

Evaluates simulated hospital operational scenarios using VitalOptima's existing
AlertThresholds and alert_classifier rules without touching production database
tables, rosters, forecasts, or operational alert_events.
"""
from __future__ import annotations

from copy import deepcopy
from typing import Any, Dict, List, Optional, Set, Tuple

from config import get_ist_now
from services.alert_classifier import (
    DEFAULT_ALERT_THRESHOLDS,
    SEVERITY_CRITICAL,
    SEVERITY_INFO,
    SEVERITY_WARNING,
    classify_capacity_risk,
    classify_forecast_event,
    classify_inventory_stock,
    classify_staffing_gap,
)

DEMO_DEPARTMENTS = ["ICU", "Emergency", "General Ward"]

DEFAULT_DEMO_SCENARIO: Dict[str, Any] = {
    "department": "ICU",
    "total_beds": 30,
    "occupied_beds": 21,
    "required_nurses": 12,
    "available_nurses": 12,
    "baseline_arrivals": 20.0,
    "projected_arrivals": 21.0,
    "critical_item_id": "DEMO-MSK-N95",
    "critical_item_name": "N95 Respirators",
    "closing_stock": 120,
    "reorder_level": 40,
}

DEMO_PRESETS: Dict[str, Dict[str, Any]] = {
    "normal": {
        "label_key": "demo_preset_normal",
        "values": {
            "department": "ICU",
            "total_beds": 30,
            "occupied_beds": 21,
            "required_nurses": 12,
            "available_nurses": 12,
            "baseline_arrivals": 20.0,
            "projected_arrivals": 21.0,
            "critical_item_id": "DEMO-MSK-N95",
            "critical_item_name": "N95 Respirators",
            "closing_stock": 120,
            "reorder_level": 40,
        },
    },
    "high_occupancy": {
        "label_key": "demo_preset_high_occupancy",
        "values": {
            "department": "ICU",
            "total_beds": 30,
            "occupied_beds": 28,
            "required_nurses": 12,
            "available_nurses": 12,
            "baseline_arrivals": 20.0,
            "projected_arrivals": 21.0,
            "critical_item_id": "DEMO-MSK-N95",
            "critical_item_name": "N95 Respirators",
            "closing_stock": 120,
            "reorder_level": 40,
        },
    },
    "staffing_shortage": {
        "label_key": "demo_preset_staffing_shortage",
        "values": {
            "department": "ICU",
            "total_beds": 30,
            "occupied_beds": 21,
            "required_nurses": 12,
            "available_nurses": 8,
            "baseline_arrivals": 20.0,
            "projected_arrivals": 21.0,
            "critical_item_id": "DEMO-MSK-N95",
            "critical_item_name": "N95 Respirators",
            "closing_stock": 120,
            "reorder_level": 40,
        },
    },
    "emergency_surge": {
        "label_key": "demo_preset_emergency_surge",
        "values": {
            "department": "Emergency",
            "total_beds": 50,
            "occupied_beds": 46,
            "required_nurses": 16,
            "available_nurses": 13,
            "baseline_arrivals": 20.0,
            "projected_arrivals": 27.0,
            "critical_item_id": "DEMO-MSK-N95",
            "critical_item_name": "N95 Respirators",
            "closing_stock": 120,
            "reorder_level": 40,
        },
    },
    "critical_resource": {
        "label_key": "demo_preset_critical_resource",
        "values": {
            "department": "ICU",
            "total_beds": 30,
            "occupied_beds": 21,
            "required_nurses": 12,
            "available_nurses": 12,
            "baseline_arrivals": 20.0,
            "projected_arrivals": 21.0,
            "critical_item_id": "DEMO-MSK-N95",
            "critical_item_name": "N95 Respirators",
            "closing_stock": 0,
            "reorder_level": 40,
        },
    },
}


def validate_demo_scenario(raw: Dict[str, Any]) -> Tuple[Dict[str, Any], List[str]]:
    """Normalizes and validates simulated hospital scenario parameters."""
    errors: List[str] = []
    dept = str(raw.get("department") or "ICU").strip()
    if dept not in DEMO_DEPARTMENTS:
        dept = "ICU"

    def _to_int(val: Any, default: int) -> int:
        try:
            return int(val)
        except Exception:
            return default

    def _to_float(val: Any, default: float) -> float:
        try:
            return float(val)
        except Exception:
            return default

    total_beds = _to_int(raw.get("total_beds", 30), 30)
    occupied_beds = _to_int(raw.get("occupied_beds", 21), 21)
    required_nurses = _to_int(raw.get("required_nurses", 12), 12)
    available_nurses = _to_int(raw.get("available_nurses", 12), 12)
    baseline_arrivals = _to_float(raw.get("baseline_arrivals", 20.0), 20.0)
    projected_arrivals = _to_float(raw.get("projected_arrivals", 21.0), 21.0)
    closing_stock = _to_int(raw.get("closing_stock", 120), 120)
    reorder_level = _to_int(raw.get("reorder_level", 40), 40)

    if total_beds <= 0:
        errors.append("total_beds must be greater than 0")
    if occupied_beds < 0 or occupied_beds > max(1, total_beds):
        errors.append("occupied_beds must be between 0 and total_beds")
    if required_nurses <= 0:
        errors.append("required_nurses must be greater than 0")
    if available_nurses < 0:
        errors.append("available_nurses cannot be negative")
    if baseline_arrivals <= 0 or projected_arrivals < 0:
        errors.append("arrivals must be valid positive numbers")
    if closing_stock < 0 or reorder_level < 0:
        errors.append("stock values cannot be negative")

    cleaned = {
        "department": dept,
        "total_beds": max(1, total_beds),
        "occupied_beds": max(0, min(max(1, total_beds), occupied_beds)),
        "required_nurses": max(1, required_nurses),
        "available_nurses": max(0, available_nurses),
        "baseline_arrivals": round(max(1.0, baseline_arrivals), 1),
        "projected_arrivals": round(max(0.0, projected_arrivals), 1),
        "critical_item_id": str(raw.get("critical_item_id") or "DEMO-MSK-N95").strip(),
        "critical_item_name": str(raw.get("critical_item_name") or "N95 Respirators").strip() or "N95 Respirators",
        "closing_stock": max(0, closing_stock),
        "reorder_level": max(0, reorder_level),
    }
    return cleaned, errors


def compute_scenario_changes(prev: Optional[Dict[str, Any]], curr: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Returns factual before-and-after parameter deltas between two scenarios."""
    if not prev:
        return []
    tracked = [
        ("department", "demo_lbl_dept"),
        ("occupied_beds", "demo_lbl_occupied_beds"),
        ("total_beds", "demo_lbl_total_beds"),
        ("available_nurses", "demo_lbl_avail_nurses"),
        ("required_nurses", "demo_lbl_req_nurses"),
        ("projected_arrivals", "demo_lbl_proj_arrivals"),
        ("closing_stock", "demo_lbl_closing_stock"),
    ]
    changes: List[Dict[str, Any]] = []
    for field, label_key in tracked:
        if prev.get(field) != curr.get(field):
            changes.append({
                "field": field,
                "label_key": label_key,
                "before": prev.get(field),
                "after": curr.get(field),
            })
    return changes


def evaluate_demo_scenario(
    scenario: Dict[str, Any],
    previous_scenario: Optional[Dict[str, Any]] = None,
    active_fingerprints: Optional[Set[str]] = None,
    seq: int = 1,
    scenario_name: str = "Custom Scenario",
) -> Dict[str, Any]:
    """
    Evaluates simulated hospital conditions using existing VitalOptima alert
    classifiers and thresholds. Returns newly triggered demo alerts, all active
    demo conditions, and factual before/after changes without touching production DB.
    """
    cleaned, errors = validate_demo_scenario(scenario)
    if errors:
        return {
            "ok": False,
            "errors": errors,
            "scenario": cleaned,
            "changes": [],
            "evaluated_alerts": [],
            "new_alerts": [],
            "active_fingerprints": set(active_fingerprints or set()),
            "evaluated_at": get_ist_now().strftime("%Y-%m-%d %H:%M:%S IST"),
        }

    dept = cleaned["department"]
    warn_pct = (
        DEFAULT_ALERT_THRESHOLDS.icu_warning_pct
        if "icu" in dept.lower()
        else DEFAULT_ALERT_THRESHOLDS.capacity_warning_pct
    )
    crit_pct = DEFAULT_ALERT_THRESHOLDS.capacity_critical_pct

    raw_events = []
    cap_ev = classify_capacity_risk(
        unit_name=dept,
        occupied=cleaned["occupied_beds"],
        total=cleaned["total_beds"],
        warning_threshold_pct=warn_pct,
        critical_threshold_pct=crit_pct,
        source_module="DEMO · Bed Capacity",
    )
    if cap_ev is not None:
        raw_events.append(cap_ev)

    staff_ev = classify_staffing_gap(
        department=dept,
        available=cleaned["available_nurses"],
        required=cleaned["required_nurses"],
        source_module="DEMO · Staffing Monitor",
    )
    if staff_ev is not None:
        raw_events.append(staff_ev)

    fc_ev = classify_forecast_event(
        peak_arrivals=cleaned["projected_arrivals"],
        baseline_avg_arrivals=cleaned["baseline_arrivals"],
        peak_hour="Next 4h (Demo)",
        source_module="DEMO · Demand Surge",
    )
    if fc_ev.severity in (SEVERITY_CRITICAL, SEVERITY_WARNING):
        raw_events.append(fc_ev)

    inv_ev = classify_inventory_stock(
        item_id=cleaned["critical_item_id"],
        item_name=cleaned["critical_item_name"],
        closing_stock=cleaned["closing_stock"],
        reorder_level=cleaned["reorder_level"],
        source_module="DEMO · Inventory Telemetry",
    )
    if inv_ev is not None:
        raw_events.append(inv_ev)

    prev_fps = set(active_fingerprints or set())
    current_fps: Set[str] = set()
    evaluated_dicts: List[Dict[str, Any]] = []
    new_alerts: List[Dict[str, Any]] = []
    now_str = get_ist_now().strftime("%Y-%m-%d %H:%M:%S IST")

    for idx, ev in enumerate(raw_events, start=1):
        demo_fp = f"demo_{ev.fingerprint}"
        current_fps.add(demo_fp)
        d = ev.to_dict()
        d["alert_id"] = f"{demo_fp}_{seq}_{idx}"
        d["fingerprint"] = demo_fp
        d["timestamp"] = now_str
        d["is_read"] = 0
        d["is_dismissed"] = 0
        d["is_resolved"] = 0
        d["is_demo"] = True
        d["demo_scenario"] = scenario_name
        evaluated_dicts.append(d)

        # Deduplicate: reapplying an unchanged active condition does NOT re-emit
        if demo_fp not in prev_fps:
            new_alerts.append(deepcopy(d))

    changes = compute_scenario_changes(previous_scenario, cleaned)
    return {
        "ok": True,
        "errors": [],
        "scenario": cleaned,
        "changes": changes,
        "evaluated_alerts": evaluated_dicts,
        "new_alerts": new_alerts,
        "active_fingerprints": current_fps,
        "evaluated_at": now_str,
    }
