"""
Regression and modularity verification tests for Phase 3 and Phase 4:
1. Canonical UTC helpers in config.py and zero datetime.utcnow usage across runtime modules.
2. Transactional Resource & Staffing CRUD persistence and live staffing metrics.
3. Live Dashboard optimization snapshot and Recent Forecasts ML snapshot.
4. Extracted UI modules (ui.notifications, ui.views.fhir_settings_panel) and 100% i18n parity.
5. End-to-end Streamlit AppTest walkthrough of core views verifying zero exceptions and active user identity.
"""
import re
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import config
import db.database as db_mod
import services.admission_service as admission_svc
import services.resource_service as resource_svc
from localization.translator import get_translation_completeness_report


def _setup_isolated_db(tmp_path: Path, monkeypatch) -> Path:
    temp_db = tmp_path / "test_phase3_4.db"
    monkeypatch.setattr(config, "DB_PATH", temp_db)
    monkeypatch.setattr(db_mod, "DB_PATH", temp_db)
    monkeypatch.setattr(db_mod, "POSTGRES_AVAILABLE", False)
    monkeypatch.setattr(admission_svc, "DB_PATH", temp_db)
    monkeypatch.setattr(db_mod, "sync_pending_outbox", lambda: {"status": "Offline", "synced_count": 0, "failed_count": 0})
    db_mod.init_db()
    return temp_db


def test_config_utc_helpers_replace_deprecated_utcnow():
    """Verify canonical UTC helpers return expected aware, naive, and string representations."""
    aware = config.utc_now()
    naive = config.utc_now_naive()
    stamp = config.utc_now_str()

    assert aware.tzinfo == timezone.utc
    assert naive.tzinfo is None
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", stamp)
    parsed = datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S")
    assert isinstance(parsed, datetime)


def test_no_deprecated_datetime_utcnow_in_runtime_code():
    """Ensure deprecated datetime.utcnow calls do not exist across runtime source directories."""
    scan_targets = [
        PROJECT_ROOT / "config.py",
        PROJECT_ROOT / "app.py",
        PROJECT_ROOT / "db",
        PROJECT_ROOT / "localization",
        PROJECT_ROOT / "models",
        PROJECT_ROOT / "services",
        PROJECT_ROOT / "src",
        PROJECT_ROOT / "ui",
        PROJECT_ROOT / "scripts",
    ]
    offenders = []
    for target in scan_targets:
        paths = [target] if target.is_file() else sorted(target.rglob("*.py"))
        for py_file in paths:
            text = py_file.read_text(encoding="utf-8")
            if "datetime.utcnow" in text:
                offenders.append(str(py_file.relative_to(PROJECT_ROOT)))
    assert offenders == [], f"Found deprecated datetime.utcnow in: {offenders}"


def test_resource_and_staffing_crud_updates_live_metrics(tmp_path, monkeypatch):
    """Transactional ward/bed and staffing CRUD persists atomically and updates live KPIs."""
    temp_db = _setup_isolated_db(tmp_path, monkeypatch)
    admin_actor = {"username": "admin", "role": "ADMIN", "full_name": "Test Director"}

    created = resource_svc.upsert_department_resource(
        resource_id="TST-W01",
        resource_type="General Bed",
        department="Test Overflow Ward",
        total_capacity=24,
        unavailable_capacity=4,
        staffed_capacity=20,
        forecast_demand=12,
        actor_user=admin_actor,
    )
    assert created["operation"] == "INSERT"
    assert created["available_capacity"] == 20

    # Simulate active occupancy on the new ward and verify update preserves it & guards capacity
    conn = sqlite3.connect(str(temp_db))
    conn.execute("UPDATE department_resources SET occupied_capacity = 6, available_capacity = 14 WHERE resource_id = 'TST-W01'")
    conn.commit()
    conn.close()

    with pytest.raises(ValueError, match="cannot be less than occupied"):
        resource_svc.upsert_department_resource(
            resource_id="TST-W01",
            resource_type="General Bed",
            department="Test Overflow Ward",
            total_capacity=8,
            unavailable_capacity=4,
            actor_user=admin_actor,
        )

    updated = resource_svc.upsert_department_resource(
        resource_id="TST-W01",
        resource_type="General Bed",
        department="Test Overflow Ward",
        total_capacity=30,
        unavailable_capacity=4,
        actor_user=admin_actor,
    )
    assert updated["operation"] == "UPDATE"
    assert updated["occupied_capacity"] == 6
    assert updated["available_capacity"] == 20

    # Test staffing roster upsert & live metric query
    roster_res = resource_svc.upsert_staffing_roster_entry(
        schedule_date="2099-12-31",
        shift="Morning",
        department="Medicine",
        staff_role="Registered Nurse",
        available_count=18,
        required_count=20,
        actor_user=admin_actor,
    )
    assert roster_res["available_count"] == 18
    assert roster_res["required_count"] == 20

    live_staff = resource_svc.get_live_staffing_metrics()
    assert live_staff["source"] == "staffing_roster"
    assert live_staff["schedule_date"] == "2099-12-31"
    assert live_staff["available"] >= 18
    assert live_staff["required"] >= 20


def test_dashboard_live_optimization_and_forecast_snapshots():
    """Verify Before/After optimization and Recent Forecasts helpers return structured live metrics."""
    opt_snap = resource_svc.get_dashboard_optimization_snapshot()
    assert opt_snap["categories"] == ["Beds", "Staff", "ORs"]
    assert len(opt_snap["before_vals"]) == 3
    assert len(opt_snap["after_vals"]) == 3
    assert opt_snap["after_util"] >= opt_snap["before_util"]

    fc_snap = resource_svc.get_recent_forecasts_snapshot()
    assert isinstance(fc_snap.get("rows"), list)
    assert len(fc_snap["rows"]) >= 3
    for row in fc_snap["rows"]:
        assert {"target", "model", "forecast", "confidence"}.issubset(row.keys())


def test_extracted_notifications_and_fhir_panel_and_i18n():
    """Verify modular notifications, FHIR panel import, and 100% i18n parity for Phase 3 keys."""
    from ui.notifications import get_sorted_hospital_alerts
    from ui.views.fhir_settings_panel import render_fhir_settings_tab

    assert callable(render_fhir_settings_tab)
    alerts = get_sorted_hospital_alerts()
    assert isinstance(alerts, list) and len(alerts) >= 1
    assert {"title", "severity", "department", "metric", "desc"}.issubset(alerts[0].keys())

    # Severity order: High/Critical items must never trail Medium/Low items
    rank = {"Critical": 0, "High": 1, "Medium": 2, "Low": 3}
    severities = [rank.get(a["severity"], 9) for a in alerts]
    assert severities == sorted(severities)

    report = get_translation_completeness_report()
    for lang in ("en", "te", "hi"):
        assert report[lang]["missing_keys"] == [], f"Language {lang} missing keys: {report[lang]}"
        assert report[lang]["completeness_pct"] == 100.0

    from localization import translations as tr
    phase3_keys = [
        "res_ward_matrix_hdr",
        "or_suites_hdr",
        "notif_title",
        "set_tab_fhir",
        "fhir_header_title",
        "adm_subtitle",
    ]
    for lang in ("en", "te", "hi"):
        for key in phase3_keys:
            assert key in tr.TRANSLATIONS[lang]


@pytest.mark.slow
def test_apptest_core_views_render_cleanly_with_active_user(tmp_path, monkeypatch):
    """Run all 11 application pages via AppTest verifying zero exceptions and active user identity."""
    from streamlit.testing.v1 import AppTest

    _setup_isolated_db(tmp_path, monkeypatch)
    import services.auth_service as auth_svc

    conn = auth_svc.get_sqlite_conn()
    conn.execute("UPDATE users SET full_name = 'Dr. Test Identity', must_change_password = 0 WHERE LOWER(username) = 'admin'")
    conn.execute("UPDATE users SET full_name = 'Priya Test Officer', must_change_password = 0 WHERE LOWER(username) = 'admit_officer'")
    conn.commit()
    conn.close()

    admin_tok = auth_svc.create_server_session("admin")
    admin_user = auth_svc.validate_server_session(admin_tok)
    assert admin_user is not None

    for page_name in (
        "Dashboard",
        "AI Insights & Agent",
        "Resource Management",
        "Demand Forecasting",
        "Optimization",
        "What-if Simulator",
        "Decision Log",
        "Inventory Forecasting",
        "Historical Data & Records",
        "Settings",
    ):
        at = AppTest.from_file(str(PROJECT_ROOT / "app.py"), default_timeout=25)
        at.session_state["authenticated_user"] = dict(admin_user)
        at.session_state["current_page"] = page_name
        at.run()
        assert not at.exception, f"Page '{page_name}' raised exception: {at.exception}"

        if page_name in ("AI Insights & Agent", "Historical Data & Records"):
            rendered_html = " ".join(
                getattr(elem, "body", "") or getattr(elem, "value", "")
                for elem in at.get("html")
            )
            assert "Dr. Test Identity" in rendered_html

    adm_tok = auth_svc.create_server_session("admit_officer")
    adm_user = auth_svc.validate_server_session(adm_tok)
    assert adm_user is not None

    at_adm = AppTest.from_file(str(PROJECT_ROOT / "app.py"), default_timeout=25)
    at_adm.session_state["authenticated_user"] = dict(adm_user)
    at_adm.session_state["current_page"] = "Admission Workspace"
    at_adm.run()
    assert not at_adm.exception, f"Admission Workspace raised exception: {at_adm.exception}"


def test_gemini_provider_answer_question_signature():
    """Verify GeminiProvider.answer_question passes conversation_history cleanly."""
    from src.ai_provider import GeminiProvider

    provider = GeminiProvider(api_key=None)
    ans, tools = provider.answer_question("What is ICU occupancy?", chat_history=[])
    assert isinstance(ans, str) and len(ans) > 0
    assert isinstance(tools, list)


def test_storage_mode_routing_and_auth_audit_modularization(tmp_path, monkeypatch):
    """Verify storage mode routing, centralized logger, and extracted auth_audit re-exports."""
    _setup_isolated_db(tmp_path, monkeypatch)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("DB_PRIMARY_ENGINE", "auto")
    assert config.is_postgres_primary() is False

    status = db_mod.get_storage_status()
    assert status["primary_engine"] == "sqlite"
    assert status["postgres_configured"] is False

    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@localhost:5432/vitaloptima")
    assert config.is_postgres_primary() is True
    monkeypatch.setenv("DB_PRIMARY_ENGINE", "sqlite")
    assert config.is_postgres_primary() is False

    logger = config.get_logger("vitaloptima.test")
    assert logger.name == "vitaloptima.test"

    import services.auth_audit as auth_audit
    import services.auth_service as auth_svc

    assert auth_svc.log_audit_event is auth_audit.log_audit_event
    assert auth_svc.verify_audit_log_chain is auth_audit.verify_audit_log_chain
    assert auth_svc.export_audit_chain_checkpoint is auth_audit.export_audit_chain_checkpoint
