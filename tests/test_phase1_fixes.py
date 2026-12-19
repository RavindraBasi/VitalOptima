"""
Regression tests for Phase 1 bug fixes:
1. ScenarioSimulator baseline capacity aggregation (no ICU double-counting).
2. ScenarioSimulator.save_and_log_simulation() persistence with JSON serialization.
3. BaseAIProvider.answer_question() parameter compatibility.
4. ResourceOptimizer._solve_priority_fallback() damaged_beds single-subtraction & validation.
"""
import json
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import config
import db.database as db_mod
from models.optimizer import ResourceOptimizer
from models.simulator import ScenarioSimulator
from src.ai_provider import DeterministicProvider, GrokProvider


def test_simulator_baseline_does_not_double_count_icu():
    """Baseline resources should reflect true department_resources totals (300 gen, 30 ICU)."""
    sim = ScenarioSimulator()
    base = sim._load_baseline_resources()
    assert base["general_beds"]["total"] == 300
    assert base["icu_beds"]["total"] == 30
    assert base["icu_beds"]["available"] == 5


def test_simulator_save_and_log_persists_cleanly(tmp_path, monkeypatch):
    """save_and_log_simulation must serialize results_json and succeed without TypeError."""
    temp_db = tmp_path / "test_phase1.db"
    monkeypatch.setattr(config, "DB_PATH", temp_db)
    monkeypatch.setattr(db_mod, "DB_PATH", temp_db)
    monkeypatch.setattr(db_mod, "POSTGRES_AVAILABLE", False)
    db_mod.init_db()

    from services.auth_service import authenticate_user, revoke_server_session

    admin_actor = authenticate_user("admin", "Admin@Vital2026!")
    assert admin_actor is not None
    try:
        sim = ScenarioSimulator()
        sim_result = sim.run_simulation(surge_pct=25, icu_loss_beds=3, staff_shortage_pct=10, scenario_name="Phase1 Test")
        ok = sim.save_and_log_simulation(
            sim_result=sim_result,
            decision="Accepted",
            administrator="Test Admin",
            rationale="Phase 1 regression check",
            actor_user=admin_actor,
        )
        assert ok is True
    finally:
        revoke_server_session(admin_actor["session_token"])

    conn = db_mod.get_sqlite_connection()
    cur = conn.cursor()
    cur.execute("SELECT name, surge_pct, icu_reduction, staff_loss, results_json FROM scenarios ORDER BY id DESC LIMIT 1")
    row = cur.fetchone()
    cur.execute("SELECT decision, category FROM decision_log ORDER BY id DESC LIMIT 1")
    dec_row = cur.fetchone()
    conn.close()

    assert row is not None
    assert row["name"] == "Phase1 Test"
    assert row["icu_reduction"] == 3
    parsed = json.loads(row["results_json"])
    assert parsed["parameters"]["icu_loss_beds"] == 3
    assert dec_row["decision"] == "Accepted"
    assert dec_row["category"] == "Crisis Optimization"


def test_ai_provider_answer_question_accepts_chat_history():
    """DeterministicProvider and GrokProvider answer_question must forward conversation_history properly."""
    history = [{"role": "user", "content": "Hello"}]
    det = DeterministicProvider()
    ans, tools = det.answer_question("Which inventory items are stocked out?", chat_history=history)
    assert isinstance(ans, str) and len(ans) > 0
    assert any(t["tool"] == "check_inventory_alerts" for t in tools)

    grok_offline = GrokProvider(api_key="")
    ans_g, tools_g = grok_offline.answer_question("What happens if demand increases by 15%?", chat_history=history)
    assert "Deterministic Simulation Results" in ans_g
    assert any(t["tool"] == "run_demand_what_if" for t in tools_g)


def test_optimizer_fallback_does_not_double_subtract_damaged_beds():
    """Fallback solver with damaged_beds must validate against net capacity once, not twice."""
    opt = ResourceOptimizer()
    demands = {"ICU_Critical": 4, "General_Medical": 10}
    gross_capacities = {"ICU": 6, "Internal Medicine": 12}
    damaged = {"ICU": 2, "Internal Medicine": 2}  # Net caps: ICU=4, Internal Medicine=10

    res = opt._solve_priority_fallback(
        demands, gross_capacities, allow_float_pool=False, start_time=time.time(), damaged_beds=damaged
    )
    assert res["is_verified"] is True
    assert res["verification_violations"] == []
    assert res["total_allocated"] == 14
    assert res["total_unmet"] == 0
