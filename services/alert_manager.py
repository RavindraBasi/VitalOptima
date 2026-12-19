"""
VitalOptima Centralized Alert Manager (R5.2 Stage 1)

Coordinates event classification, deterministic deduplication, persistence,
auto-resolution on cleared conditions, role-scoped retrieval, and dynamic
localized rendering without mutating stored operational records.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from db.database import (
    dismiss_alert_event,
    get_alert_events,
    mark_alert_read,
    mark_all_alerts_read,
    resolve_alert_by_fingerprint,
    upsert_alert_event,
)
from localization import t
from services.alert_classifier import (
    CATEGORY_CAPACITY,
    CATEGORY_INVENTORY,
    CATEGORY_STAFFING,
    SEVERITY_CRITICAL,
    SEVERITY_INFO,
    SEVERITY_RANK,
    SEVERITY_SUCCESS,
    SEVERITY_WARNING,
    AlertEvent,
    classify_capacity_risk,
    classify_forecast_event,
    classify_inventory_stock,
    classify_optimization_result,
    classify_rostering_result,
    classify_staffing_gap,
    compute_fingerprint,
)


class AlertManager:
    """Centralized alert lifecycle manager with fingerprint deduplication."""

    def __init__(self, db_path=None):
        self.db_path = db_path

    def emit(self, event: Optional[AlertEvent]) -> Tuple[bool, str]:
        """Persists a classified AlertEvent if not already active. Returns (created_new, alert_id)."""
        if event is None:
            return False, ""
        try:
            return upsert_alert_event(event.to_dict(), db_path=self.db_path)
        except Exception:
            return False, ""

    def resolve(self, fingerprint: str) -> None:
        """Marks an active alert with `fingerprint` as resolved so future recurrences alert anew."""
        try:
            resolve_alert_by_fingerprint(fingerprint, db_path=self.db_path)
        except Exception:
            pass

    def record_staffing_gap(
        self,
        department: str,
        available: int,
        required: int,
        source_module: str = "Staffing Monitor",
    ) -> Tuple[bool, str]:
        ev = classify_staffing_gap(department, available, required, source_module=source_module)
        if ev is None:
            for sev in (SEVERITY_CRITICAL, SEVERITY_WARNING):
                self.resolve(compute_fingerprint(CATEGORY_STAFFING, "staffing_gap", department, sev))
            return False, ""
        return self.emit(ev)

    def record_capacity_risk(
        self,
        unit_name: str,
        occupied: int,
        total: int,
        warning_threshold_pct: float = 80.0,
        critical_threshold_pct: float = 90.0,
        source_module: str = "Bed Capacity",
    ) -> Tuple[bool, str]:
        ev = classify_capacity_risk(
            unit_name,
            occupied,
            total,
            warning_threshold_pct=warning_threshold_pct,
            critical_threshold_pct=critical_threshold_pct,
            source_module=source_module,
        )
        if ev is None:
            for sev in (SEVERITY_CRITICAL, SEVERITY_WARNING):
                self.resolve(compute_fingerprint(CATEGORY_CAPACITY, "capacity_risk", unit_name, sev))
            return False, ""
        other_sev = SEVERITY_WARNING if ev.severity == SEVERITY_CRITICAL else SEVERITY_CRITICAL
        self.resolve(compute_fingerprint(CATEGORY_CAPACITY, "capacity_risk", unit_name, other_sev))
        return self.emit(ev)

    def record_inventory_stock(
        self,
        item_id: str,
        item_name: str,
        closing_stock: int,
        reorder_level: int,
        source_module: str = "Inventory Telemetry",
    ) -> Tuple[bool, str]:
        ev = classify_inventory_stock(
            item_id, item_name, closing_stock, reorder_level, source_module=source_module
        )
        if ev is None:
            for sev in (SEVERITY_CRITICAL, SEVERITY_WARNING):
                self.resolve(compute_fingerprint(CATEGORY_INVENTORY, "inventory_level", item_id, sev))
            return False, ""
        other_sev = SEVERITY_WARNING if ev.severity == SEVERITY_CRITICAL else SEVERITY_CRITICAL
        self.resolve(compute_fingerprint(CATEGORY_INVENTORY, "inventory_level", item_id, other_sev))
        return self.emit(ev)

    def record_forecast_event(
        self,
        peak_arrivals: float,
        baseline_avg_arrivals: float = 0.0,
        peak_hour: str = "",
        completed: bool = True,
        source_module: str = "Demand Forecasting",
    ) -> Tuple[bool, str]:
        ev = classify_forecast_event(
            peak_arrivals=peak_arrivals,
            baseline_avg_arrivals=baseline_avg_arrivals,
            peak_hour=peak_hour,
            completed=completed,
            source_module=source_module,
        )
        return self.emit(ev)

    def record_rostering_result(
        self,
        roster_result: Dict[str, Any],
        source_module: str = "R2 Nurse Rostering",
    ) -> Tuple[bool, str]:
        ev = classify_rostering_result(roster_result, source_module=source_module)
        # Resolve any prior active rostering alerts with a different condition fingerprint
        for prev in self.get_active_alerts(user_role="ADMIN", limit=100):
            if prev.get("category") == ev.category and prev.get("fingerprint") != ev.fingerprint:
                self.resolve(prev["fingerprint"])
        return self.emit(ev)

    def record_optimization_result(
        self,
        opt_result: Dict[str, Any],
        source_module: str = "MILP Optimization",
    ) -> Tuple[bool, str]:
        ev = classify_optimization_result(opt_result, source_module=source_module)
        for prev in self.get_active_alerts(user_role="ADMIN", limit=100):
            if prev.get("category") == ev.category and prev.get("fingerprint") != ev.fingerprint:
                self.resolve(prev["fingerprint"])
        return self.emit(ev)

    def sync_live_hospital_alerts(self) -> List[Dict[str, Any]]:
        """
        Reads real VitalOptima telemetry from DashboardSummarizerService and syncs
        active alerts (capacity, staffing, inventory, forecast) without fabricating shortages.
        """
        try:
            from services.dashboard_summarizer import DashboardSummarizerService
            metrics = DashboardSummarizerService().gather_dashboard_metrics()
        except Exception:
            return self.get_active_alerts()

        gb = metrics.get("general_beds", {})
        if gb.get("total", 0) > 0:
            self.record_capacity_risk(
                "General Ward",
                int(gb.get("occupied", 0)),
                int(gb.get("total", 0)),
                warning_threshold_pct=float(gb.get("warning_threshold_pct", 80.0)),
                source_module="Live Bed Management",
            )

        icu = metrics.get("icu_beds", {})
        if icu.get("total", 0) > 0:
            self.record_capacity_risk(
                "ICU",
                int(icu.get("occupied", 0)),
                int(icu.get("total", 0)),
                warning_threshold_pct=float(icu.get("warning_threshold_pct", 85.0)),
                source_module="Live Bed Management",
            )

        stf = metrics.get("staffing", {})
        if stf.get("scheduled", 0) > 0 and stf.get("shortage", 0) > 0:
            self.record_staffing_gap(
                "Hospital Staffing",
                int(stf.get("available", 0)),
                int(stf.get("scheduled", 0)),
                source_module="Clinical Shift Staffing",
            )

        # Real inventory stockouts / low stock from DB/CSV
        try:
            from db.postgres import load_inventory_supplies_dataset
            inv_df = load_inventory_supplies_dataset()
            if inv_df is not None and not inv_df.empty:
                for _, row in inv_df.iterrows():
                    stock = int(row.get("closing_stock", 0) or 0)
                    reorder = int(row.get("reorder_level", 0) or 0)
                    if stock <= reorder:
                        self.record_inventory_stock(
                            item_id=str(row.get("item_id", "")),
                            item_name=str(row.get("item_name", "")),
                            closing_stock=stock,
                            reorder_level=reorder,
                            source_module="Inventory Telemetry",
                        )
        except Exception:
            pass

        return self.get_active_alerts()

    def get_active_alerts(self, user_role: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
        try:
            rows = get_alert_events(
                include_dismissed=False,
                include_resolved=False,
                user_role=user_role,
                limit=limit,
                db_path=self.db_path,
            )
        except Exception:
            return []
        return sorted(
            rows,
            key=lambda a: (
                SEVERITY_RANK.get(str(a.get("severity", SEVERITY_INFO)), 9),
                1 if a.get("is_read") else 0,
                str(a.get("timestamp", "")),
            ),
        )

    def get_alert_history(self, user_role: Optional[str] = None, limit: int = 100) -> List[Dict[str, Any]]:
        try:
            return get_alert_events(
                include_dismissed=True,
                include_resolved=True,
                user_role=user_role,
                limit=limit,
                db_path=self.db_path,
            )
        except Exception:
            return []

    def get_unread_count(self, user_role: Optional[str] = None) -> int:
        active = self.get_active_alerts(user_role=user_role, limit=200)
        return sum(1 for a in active if not a.get("is_read"))

    def mark_read(self, alert_id: str, is_read: bool = True) -> None:
        try:
            mark_alert_read(alert_id, is_read=is_read, db_path=self.db_path)
        except Exception:
            pass

    def mark_all_read(self, user_role: Optional[str] = None) -> None:
        try:
            mark_all_alerts_read(user_role=user_role, db_path=self.db_path)
        except Exception:
            pass

    def dismiss(self, alert_id: str) -> None:
        try:
            dismiss_alert_event(alert_id, db_path=self.db_path)
        except Exception:
            pass


def localize_alert(alert: Dict[str, Any], lang: Optional[str] = None) -> Tuple[str, str, str, str]:
    """
    Returns (localized_title, localized_description, localized_severity_label, localized_category_label)
    without mutating stored alert records.
    """
    effective_lang = lang if lang is not None else alert.get("test_lang")
    params = dict(alert.get("params") or {})
    if "department" in params:
        from localization import translate_value
        params["department"] = translate_value(str(params["department"]), lang=effective_lang)
    if "unit" in params:
        from localization import translate_value
        params["unit"] = translate_value(str(params["unit"]), lang=effective_lang)

    title_key = str(alert.get("title_key", ""))
    desc_key = str(alert.get("description_key", ""))
    title = t(title_key, lang=effective_lang, **params)
    if title == title_key:
        title = str(alert.get("fallback_title", "Alert"))

    desc = t(desc_key, lang=effective_lang, **params)
    if desc == desc_key:
        desc = str(alert.get("fallback_desc", ""))

    sev = str(alert.get("severity", SEVERITY_INFO)).upper()
    sev_key = {
        SEVERITY_CRITICAL: "alert_sev_critical",
        SEVERITY_WARNING: "alert_sev_warning",
        SEVERITY_INFO: "alert_sev_info",
        SEVERITY_SUCCESS: "alert_sev_success",
    }.get(sev, "alert_sev_info")

    cat = str(alert.get("category", "")).upper()
    cat_key = f"alert_cat_{cat.lower()}"
    cat_label = t(cat_key, lang=effective_lang)
    if cat_label == cat_key:
        cat_label = cat

    return title, desc, t(sev_key, lang=lang), cat_label
