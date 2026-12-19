"""Tests for R5.2 Stage 1: Centralized Visual Alert Management, Classification & History."""

from __future__ import annotations

import os
import re
import sys
import tempfile
from unittest.mock import patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from models.nurse_roster import NurseRosterOptimizer
from models.optimizer import ResourceOptimizer
from services.alert_classifier import (
    SEVERITY_CRITICAL,
    SEVERITY_INFO,
    SEVERITY_SUCCESS,
    SEVERITY_WARNING,
    VALID_SEVERITIES,
    classify_capacity_risk,
    classify_forecast_event,
    classify_inventory_stock,
    classify_optimization_result,
    classify_rostering_result,
    classify_staffing_gap,
)
from services.alert_manager import AlertManager, localize_alert


def _make_temp_db() -> str:
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
        return tmp.name


def test_severity_classification_rules():
    assert VALID_SEVERITIES == (SEVERITY_CRITICAL, SEVERITY_WARNING, SEVERITY_INFO, SEVERITY_SUCCESS)

    # Staffing
    assert classify_staffing_gap("ICU", available=6, required=10).severity == SEVERITY_CRITICAL
    assert classify_staffing_gap("General Ward", available=18, required=20).severity == SEVERITY_WARNING
    assert classify_staffing_gap("General Ward", available=20, required=20) is None

    # Capacity
    assert classify_capacity_risk("ICU", occupied=28, total=30).severity == SEVERITY_CRITICAL
    assert classify_capacity_risk("General Ward", occupied=250, total=300).severity == SEVERITY_WARNING
    assert classify_capacity_risk("General Ward", occupied=180, total=300) is None

    # Inventory
    assert classify_inventory_stock("MSK-N95", "N95 Respirator", closing_stock=0, reorder_level=50).severity == SEVERITY_CRITICAL
    assert classify_inventory_stock("GLV-SURG", "Surgical Gloves", closing_stock=120, reorder_level=150).severity == SEVERITY_WARNING
    assert classify_inventory_stock("SYR-5ML", "Syringe 5ml", closing_stock=500, reorder_level=100) is None

    # Forecasting
    assert classify_forecast_event(peak_arrivals=130, baseline_avg_arrivals=100, peak_hour="15:00").severity == SEVERITY_CRITICAL
    assert classify_forecast_event(peak_arrivals=118, baseline_avg_arrivals=100, peak_hour="15:00").severity == SEVERITY_WARNING
    assert classify_forecast_event(peak_arrivals=105, baseline_avg_arrivals=100, peak_hour="15:00").severity == SEVERITY_INFO


def test_deduplication_and_recurrence_after_resolution():
    tmp_db = _make_temp_db()
    try:
        mgr = AlertManager(db_path=tmp_db)
        created1, id1 = mgr.record_inventory_stock("MSK-N95", "N95 Respirator", closing_stock=0, reorder_level=50)
        created2, id2 = mgr.record_inventory_stock("MSK-N95", "N95 Respirator", closing_stock=0, reorder_level=50)

        assert created1 is True
        assert created2 is False
        assert id1 == id2
        assert mgr.get_unread_count(user_role="ADMIN") == 1
        assert len(mgr.get_active_alerts(user_role="ADMIN")) == 1

        # Condition clears -> resolved
        created3, _ = mgr.record_inventory_stock("MSK-N95", "N95 Respirator", closing_stock=200, reorder_level=50)
        assert created3 is False
        assert len(mgr.get_active_alerts(user_role="ADMIN")) == 0

        # Recurrence -> creates a new alert with a new alert_id
        created4, id4 = mgr.record_inventory_stock("MSK-N95", "N95 Respirator", closing_stock=0, reorder_level=50)
        assert created4 is True
        assert id4 != id1
        assert mgr.get_unread_count(user_role="ADMIN") == 1
        assert len(mgr.get_alert_history(user_role="ADMIN")) == 2
    finally:
        if os.path.exists(tmp_db):
            os.remove(tmp_db)


def test_read_unread_dismiss_and_role_visibility():
    tmp_db = _make_temp_db()
    try:
        mgr = AlertManager(db_path=tmp_db)
        # Capacity alert has user_scope="ALL", Staffing gap has user_scope="ADMIN"
        _, cap_id = mgr.record_capacity_risk("ICU", occupied=28, total=30)
        _, stf_id = mgr.record_staffing_gap("ICU", available=5, required=10)

        assert len(mgr.get_active_alerts(user_role="ADMIN")) == 2
        assert len(mgr.get_active_alerts(user_role="ADMISSION_OFFICER")) == 1
        assert mgr.get_active_alerts(user_role="ADMISSION_OFFICER")[0]["alert_id"] == cap_id

        # Mark read
        mgr.mark_read(cap_id, True)
        assert mgr.get_unread_count(user_role="ADMIN") == 1

        # Dismiss
        mgr.dismiss(stf_id)
        assert len(mgr.get_active_alerts(user_role="ADMIN")) == 1
        # History still preserves dismissed alert
        assert len(mgr.get_alert_history(user_role="ADMIN")) == 2
    finally:
        if os.path.exists(tmp_db):
            os.remove(tmp_db)


def test_real_rostering_and_milp_event_integration():
    tmp_db = _make_temp_db()
    try:
        mgr = AlertManager(db_path=tmp_db)

        roster_res = NurseRosterOptimizer().solve()
        created_r, _ = mgr.record_rostering_result(roster_res)
        assert created_r is True

        # Infeasible roster produces CRITICAL alert
        infeasible_res = {"status": "INFEASIBLE", "audit": {"total_violations": 2, "total_shortfall": 5}}
        ev_inf = classify_rostering_result(infeasible_res)
        assert ev_inf.severity == SEVERITY_CRITICAL

        # Real MILP optimizer
        _, opt_res = ResourceOptimizer().generate_recommendations()
        created_o, _ = mgr.record_optimization_result({
            "status": opt_res.get("status", "Optimal"),
            "unmet_demand": sum((opt_res.get("unmet_demand") or {}).values()),
            "total_reallocated": opt_res.get("total_allocated", 0),
        })
        assert created_o is True
        assert len(mgr.get_active_alerts(user_role="ADMIN")) == 2
    finally:
        if os.path.exists(tmp_db):
            os.remove(tmp_db)


def test_live_sync_and_localization_without_duplicates():
    tmp_db = _make_temp_db()
    try:
        mgr = AlertManager(db_path=tmp_db)
        alerts_run1 = mgr.sync_live_hospital_alerts()
        alerts_run2 = mgr.sync_live_hospital_alerts()
        assert len(alerts_run1) == len(alerts_run2)
        assert len(alerts_run1) > 0

        for alert in alerts_run1:
            t_en, d_en, s_en, _ = localize_alert(alert, lang="en")
            t_te, d_te, s_te, _ = localize_alert(alert, lang="te")
            t_hi, d_hi, s_hi, _ = localize_alert(alert, lang="hi")
            assert t_en and d_en and s_en
            assert re.search(r"[\u0c00-\u0c7f]", f"{t_te} {d_te} {s_te}")
            assert re.search(r"[\u0900-\u097f]", f"{t_hi} {d_hi} {s_hi}")
    finally:
        if os.path.exists(tmp_db):
            os.remove(tmp_db)


def test_dashboard_renders_alert_center_and_survives_reruns():
    from streamlit.testing.v1 import AppTest

    app_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app.py"))
    at = AppTest.from_file(app_path, default_timeout=35)
    at.run()
    if any(b.key == "btn_get_started" for b in at.button):
        at.button(key="btn_get_started").click()
        at.run()
    if any(b.key == "quick_admin_btn" for b in at.button):
        at.button(key="quick_admin_btn").click()
        at.run()
    at.session_state["current_page"] = "Dashboard"
    at.run()
    assert not at.exception
    alert_btns = [b for b in at.button if b.key in ("btn_open_alert_center_banner", "btn_open_alert_center_quiet")]
    assert len(alert_btns) == 1


def test_configurable_thresholds_and_dismissal_does_not_resolve():
    from services.alert_classifier import AlertThresholds

    custom = AlertThresholds(
        staffing_critical_coverage_pct=92.0,
        forecast_surge_warning_pct=10.0,
        forecast_surge_critical_pct=20.0,
    )
    assert classify_staffing_gap("General Ward", available=9, required=10, thresholds=custom).severity == SEVERITY_CRITICAL
    assert classify_forecast_event(peak_arrivals=122, baseline_avg_arrivals=100, peak_hour="15:00", thresholds=custom).severity == SEVERITY_CRITICAL

    tmp_db = _make_temp_db()
    try:
        mgr = AlertManager(db_path=tmp_db)
        _, aid = mgr.record_inventory_stock("MSK-N95", "N95 Respirator", closing_stock=0, reorder_level=50)
        mgr.dismiss(aid)
        # Active list is empty because dismissed, but underlying condition is still unresolved -> re-emitting does NOT duplicate
        assert len(mgr.get_active_alerts(user_role="ADMIN")) == 0
        created_again, same_id = mgr.record_inventory_stock("MSK-N95", "N95 Respirator", closing_stock=0, reorder_level=50)
        assert created_again is False
        assert same_id == aid
    finally:
        if os.path.exists(tmp_db):
            os.remove(tmp_db)


def test_rostering_milp_resolution_and_real_forecaster_integration():
    from models.forecaster import DemandForecaster

    tmp_db = _make_temp_db()
    try:
        mgr = AlertManager(db_path=tmp_db)

        # 1. Infeasible roster -> resolved when optimal roster succeeds
        mgr.record_rostering_result({"status": "INFEASIBLE", "audit": {"total_violations": 1, "total_shortfall": 3}})
        assert any(a["severity"] == SEVERITY_CRITICAL for a in mgr.get_active_alerts(user_role="ADMIN"))

        optimal_roster = NurseRosterOptimizer().solve()
        mgr.record_rostering_result(optimal_roster)
        roster_active = [a for a in mgr.get_active_alerts(user_role="ADMIN") if a["category"] == "ROSTERING"]
        assert len(roster_active) == 1
        assert roster_active[0]["severity"] != SEVERITY_CRITICAL

        # 2. Unmet MILP demand -> resolved when 0 unmet demand succeeds
        mgr.record_optimization_result({"status": "Optimal", "unmet_demand": 4, "total_reallocated": 6})
        mgr.record_optimization_result({"status": "Optimal", "unmet_demand": 0, "total_reallocated": 8})
        opt_active = [a for a in mgr.get_active_alerts(user_role="ADMIN") if a["category"] == "OPTIMIZATION"]
        assert len(opt_active) == 1
        assert opt_active[0]["severity"] == SEVERITY_SUCCESS

        # 3. Real DemandForecaster integration
        fc = DemandForecaster()
        df_24, fc_metrics = fc.get_24h_forecast(surge_multiplier=1.3)
        created_fc, _ = mgr.record_forecast_event(
            peak_arrivals=float(fc_metrics["peak_value"]),
            baseline_avg_arrivals=float(df_24["Historical_Demand"].mean()),
            peak_hour=str(fc_metrics["peak_hour"]),
            completed=True,
        )
        assert created_fc is True
    finally:
        if os.path.exists(tmp_db):
            os.remove(tmp_db)
