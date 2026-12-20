"""
VitalOptima NFR End-to-End User Flow & Performance Benchmark Verification.

Walks through the complete Phase-2 hospital operations user flow:
1. Role-based authentication (Admission Officer & Admin) + RBAC boundary enforcement
2. Live patient admission & real-time bed board / KPI synchronization
3. 200-bed MILP optimization, 7-day nurse roster, and human-in-the-loop decision logging
4. Surge mode activation, capacity reallocation impact, and deactivation
5. Patient discharge, Merkle audit chain verification, and Streamlit UI rendering
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import pytest
from streamlit.testing.v1 import AppTest

import config
import db.database as db_mod
import services.admission_service as adm_mod
import services.auth_service as auth_mod
import services.bed_board_service as bed_board_mod
import services.surge_service as surge_mod
from models.nurse_roster import NurseRosterOptimizer
from models.optimizer import ResourceOptimizer


def _setup_isolated_env(tmp_path: Path, monkeypatch) -> Path:
    temp_db = tmp_path / "nfr_e2e_flow.db"
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("SEED_DEMO_USERS", "true")
    monkeypatch.setattr(config, "DB_PATH", temp_db)
    monkeypatch.setattr(db_mod, "DB_PATH", temp_db)
    monkeypatch.setattr(adm_mod, "DB_PATH", temp_db)
    monkeypatch.setattr(bed_board_mod, "DB_PATH", temp_db)
    monkeypatch.setattr(surge_mod, "DB_PATH", temp_db)
    monkeypatch.setattr(db_mod, "POSTGRES_AVAILABLE", False)
    monkeypatch.setattr(
        db_mod,
        "sync_pending_outbox",
        lambda: {"status": "Offline", "synced_count": 0, "failed_count": 0},
    )
    db_mod.init_db()
    conn = auth_mod.get_sqlite_conn()
    conn.execute("UPDATE users SET must_change_password = 0")
    conn.commit()
    conn.close()
    return temp_db


def test_e2e_main_hospital_operations_user_flow(tmp_path, monkeypatch):
    """End-to-end integration test covering the core Phase-2 clinical & admin workflow."""
    _setup_isolated_env(tmp_path, monkeypatch)

    # 1. Authenticate Admission Officer & enforce RBAC boundary
    officer = auth_mod.authenticate_user("admit_officer", "Admit@Vital2026!")
    assert officer is not None
    assert officer["role"] == "ADMISSION_OFFICER"

    with pytest.raises(auth_mod.AccessDeniedError):
        surge_mod.activate_surge(
            surge_type="Mass Casualty",
            surge_level_pct=40,
            affected_departments=["Medicine"],
            reason="Unauthorized test attempt",
            actor_user=officer,
        )

    # 2. Live patient admission & real-time bed board / KPI sync
    before_metrics = adm_mod.get_live_bed_metrics()
    avail_med_beds = adm_mod.get_available_beds_for_department("Medicine", actor_user=officer)
    assert len(avail_med_beds) > 0
    chosen_bed = avail_med_beds[0]

    admission = adm_mod.create_patient_admission(
        patient_id="PAT-E2E-001",
        patient_name="Ananya Rao",
        department="Medicine",
        admission_type="Emergency",
        age=54,
        gender="Female",
        bed_number=chosen_bed,
        clinical_notes="E2E Phase-2 operational flow verification",
        actor_user=officer,
    )
    adm_id = admission["admission_id"]
    assert admission["bed_number"] == chosen_bed

    after_metrics = adm_mod.get_live_bed_metrics()
    assert after_metrics["general_occupied"] == before_metrics["general_occupied"] + 1

    board = bed_board_mod.get_bed_board_data(actor_user=officer)
    occupied_beds = {
        b["bed_number"]: b
        for b in board
        if b.get("department") == "Medicine" and b.get("status") == "Occupied"
    }
    assert chosen_bed in occupied_beds
    assert occupied_beds[chosen_bed]["patient_id"] == "PAT-E2E-001"

    # 3. Admin login, 200-bed MILP optimization, 7-day nurse roster & decision log
    admin = auth_mod.authenticate_user("admin", "Admin@Vital2026!")
    assert admin is not None
    assert admin["role"] == "ADMIN"

    t0 = time.perf_counter()
    opt = ResourceOptimizer()
    opt_res = opt.optimize_bed_allocation(
        pending_demands={"General_Medical": 90, "Surgery_PostOp": 45, "Emergency_Trauma": 35, "ICU_Critical": 30},
        available_capacities={"Internal Medicine": 85, "Surgery": 45, "Emergency": 40, "ICU": 30, "Pediatrics": 15},
        staffing_availability={"Internal Medicine": 22, "Surgery": 16, "Emergency": 16, "ICU": 32, "Pediatrics": 6},
    )
    opt_elapsed = time.perf_counter() - t0
    assert opt_elapsed < 10.0
    assert opt_res["status"] == "Optimal"
    assert opt_res["total_allocated"] == 200

    roster_res = NurseRosterOptimizer(time_limit_seconds=8.0, num_workers=2).solve(
        staff_counts={"ICU": 18, "Emergency": 14, "General Ward": 24},
        float_nurses=4,
        num_days=7,
        use_db_staff=False,
    )
    assert str(roster_res["status"]).upper() in ("OPTIMAL", "FEASIBLE")
    assert roster_res["audit"]["labor_rule_violations"] == 0

    db_mod.log_decision(
        category="Bed Reallocation",
        recommendation="Execute 200-bed MILP allocation plan",
        decision="Accepted",
        administrator=admin["full_name"],
        rationale="E2E verification decision",
        actor_user=admin,
    )
    logs = db_mod.get_decision_logs(actor_user=admin)
    assert any("200-bed MILP" in row["recommendation"] for row in logs)

    # 4. Surge mode activation, capacity reduction impact & deactivation
    pre_surge_ctx = surge_mod.get_optimizer_operational_context()
    pre_int_med = pre_surge_ctx["available_capacities"]["Internal Medicine"]

    surge_out = surge_mod.activate_surge(
        surge_type="Mass Casualty",
        surge_level_pct=50,
        affected_departments=["Medicine", "Surgery"],
        capacity_reductions={"Medicine": 2},
        reason="E2E mass-casualty drill",
        playbook_action="Open surgical overflow beds",
        actor_user=admin,
    )
    assert surge_out["current"]["is_active"] is True
    assert surge_mod.get_active_surge_state()["is_active"] is True

    post_surge_ctx = surge_mod.get_optimizer_operational_context()
    assert post_surge_ctx["available_capacities"]["Internal Medicine"] == max(0, pre_int_med - 2)
    reduced = surge_mod.apply_active_surge_capacity_reductions({"Internal Medicine": 999, "Surgery": 999})
    assert reduced["Internal Medicine"] == max(0, pre_int_med - 2)

    surge_mod.deactivate_surge(reason="E2E drill completed", actor_user=admin)
    assert surge_mod.get_active_surge_state()["is_active"] is False

    # 5. Discharge patient, verify bed freed & cryptographic audit chain intact
    adm_mod.discharge_patient(adm_id, discharge_notes="Recovered", actor_user=officer)
    post_discharge_metrics = adm_mod.get_live_bed_metrics()
    assert post_discharge_metrics["general_occupied"] == before_metrics["general_occupied"]

    audit_integrity = auth_mod.verify_audit_log_chain()
    assert audit_integrity["valid"] is True

    # 6. Walk through Dashboard, Optimization, and Decision Log in Streamlit AppTest
    for page in ("Dashboard", "Optimization", "Decision Log"):
        t_ui = time.perf_counter()
        at = AppTest.from_file(str(PROJECT_ROOT / "app.py"), default_timeout=20)
        at.session_state["authenticated_user"] = dict(admin)
        at.session_state["current_page"] = page
        at.run()
        ui_elapsed = time.perf_counter() - t_ui
        assert not at.exception, f"Page {page} raised: {at.exception}"
        if page == "Dashboard":
            assert ui_elapsed < 3.0

    auth_mod.revoke_server_session(officer["session_token"])
    auth_mod.revoke_server_session(admin["session_token"])


def test_nfr_performance_benchmark_script_passes():
    """Verify scripts/benchmark_nfr.py passes all 200-bed optimization and dashboard NFR budgets."""
    from scripts.benchmark_nfr import run_benchmarks

    report = run_benchmarks(include_ui=False)
    assert report["overall_passed"] is True
    assert all(c["passed"] for c in report["checks"])
