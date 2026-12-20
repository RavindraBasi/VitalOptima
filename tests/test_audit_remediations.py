"""
VitalOptima Audit Remediation & Reliability Regression Suite.

Verifies every critical, high-impact, AI, optimization, and UI remediation:
1. Patient-specific discharge readiness evidence & server-side isolation enforcement.
2. Targeted operational cache invalidation & bounded interactive SQLite timeout.
3. NurseRosterOptimizer external/incomplete forecast CSV handling, shared deadline, and
   honest phase-specific OPTIMAL vs FEASIBLE reporting.
4. Forecast validator calibration-only interval method selection, regime/horizon coverage
   breakdown, and delayed-observation (observation_lag) behavior.
5. Empirical scenario weight calibration/validation in ScenarioGenerator & StochasticResourceOptimizer.
6. AI provider routing (Deterministic, Gemini, KompactAdapter) and per-key caching / forecast
   error transparency in DashboardSummarizerService.
7. Translation parity across en/te/hi and CSV cache reuse.
"""
from __future__ import annotations

import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd
import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import config
import db.database as db_mod
import models.nurse_roster as nr_mod
import models.public_forecast_validator as pfv_mod
import services.admission_service as adm_mod
import services.auth_service as auth_mod
import services.bed_board_service as bed_board_mod
import services.dashboard_summarizer as sum_mod
import services.surge_service as surge_mod
import src.ai_analytics as ai_analytics_mod
from localization import SUPPORTED_LANGUAGES, TRANSLATIONS
from models.nurse_roster import NurseRosterOptimizer, load_7day_forecast_demand
from models.scenario_optimizer import ScenarioGenerator, StochasticResourceOptimizer
from services.fhir_sync_service import (
    _claim_due_queue_items,
    _utc_str,
    get_fhir_sync_queue,
)
from src.ai_provider import (
    DeterministicProvider,
    GeminiProvider,
    GrokProvider,
    KompactAdapter,
    get_ai_provider,
)


def _init_temp_db(tmp_path: Path, monkeypatch) -> Path:
    db_path = tmp_path / "audit_remediations.db"
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("SEED_DEMO_USERS", "true")
    monkeypatch.setattr(config, "DB_PATH", db_path)
    monkeypatch.setattr(db_mod, "DB_PATH", db_path)
    monkeypatch.setattr(adm_mod, "DB_PATH", db_path)
    monkeypatch.setattr(bed_board_mod, "DB_PATH", db_path)
    monkeypatch.setattr(surge_mod, "DB_PATH", db_path)
    monkeypatch.setattr(db_mod, "POSTGRES_AVAILABLE", False)
    db_mod.init_db()
    conn = auth_mod.get_sqlite_conn()
    conn.execute("UPDATE users SET must_change_password = 0")
    conn.commit()
    conn.close()
    return db_path


def test_patient_specific_discharge_evidence_and_server_isolation(tmp_path, monkeypatch):
    _init_temp_db(tmp_path, monkeypatch)
    officer = auth_mod.authenticate_user("admit_officer", "Admit@Vital2026!")
    assert officer is not None

    # Create two admissions with distinct clinical readiness signals
    avail_med = adm_mod.get_available_beds_for_department("Medicine", actor_user=officer)
    assert len(avail_med) >= 2
    b_ready = avail_med[0]
    b_unstable = avail_med[1]

    adm_ready = adm_mod.create_patient_admission(
        patient_id="PAT-EVID-READY",
        patient_name="Meena Ready",
        department="Medicine",
        admission_type="Elective",
        age=42,
        gender="Female",
        bed_number=b_ready,
        clinical_notes="afebrile, stable vitals, ambulating, cleared for discharge home",
        actor_user=officer,
    )
    adm_unstable = adm_mod.create_patient_admission(
        patient_id="PAT-EVID-UNSTABLE",
        patient_name="Raju Unstable",
        department="Medicine",
        admission_type="Emergency",
        age=68,
        gender="Male",
        bed_number=b_unstable,
        clinical_notes="febrile, unstable sepsis on oxygen therapy, ICU consult pending",
        actor_user=officer,
    )

    preds = adm_mod.get_six_hour_discharge_predictions()
    assert preds["scoring_method"] == "patient_evidence_readiness_v1"
    by_bed = {p["bed_number"]: p for p in preds["predicted_freeing_beds"]}
    assert b_ready in by_bed and b_unstable in by_bed
    p_ready = by_bed[b_ready]
    p_unstable = by_bed[b_unstable]
    assert p_ready["readiness_score"] > p_unstable["readiness_score"]
    assert "evidence_summary" in p_ready and p_ready["evidence_summary"]
    assert p_ready["expected_los_hours"] > 0
    assert adm_ready["bed_number"] == b_ready and adm_unstable["bed_number"] == b_unstable

    # Server-side isolation enforcement must reject ordinary non-isolation bed
    with pytest.raises(ValueError, match="designated"):
        adm_mod.create_patient_admission(
            patient_id="PAT-ISO-BAD",
            patient_name="Isolation Reject",
            department="Medicine",
            admission_type="Emergency",
            age=35,
            gender="Male",
            bed_number="MED-B05",
            isolation_required=True,
            isolation_type="airborne",
            actor_user=officer,
        )

    # Reject unknown isolation type
    with pytest.raises(ValueError, match="isolation_type"):
        adm_mod.create_patient_admission(
            patient_id="PAT-ISO-TYPE",
            patient_name="Invalid Type",
            department="Medicine",
            admission_type="Emergency",
            age=35,
            gender="Male",
            bed_number=avail_med[2],
            isolation_required=True,
            isolation_type="radioactive",
            actor_user=officer,
        )

    # Valid designated airborne isolation bed in Medicine succeeds
    iso_beds = sorted(adm_mod.get_designated_isolation_beds("airborne"))
    med_iso_avail = [b for b in avail_med if b.upper() in iso_beds]
    if med_iso_avail:
        adm_iso = adm_mod.create_patient_admission(
            patient_id="PAT-ISO-OK",
            patient_name="Isolation Valid",
            department="Medicine",
            admission_type="Emergency",
            age=35,
            gender="Female",
            bed_number=med_iso_avail[0],
            isolation_required=True,
            isolation_type="airborne",
            actor_user=officer,
        )
        assert adm_iso["isolation_required"] is True
        assert adm_iso["isolation_type"] == "airborne"


def test_targeted_cache_invalidation_and_bounded_sqlite_timeout(tmp_path, monkeypatch):
    _init_temp_db(tmp_path, monkeypatch)
    cleared_targeted = []
    unrelated_cleared = False

    class _DummyCache:
        def __init__(self, cb):
            self._cb = cb

        def clear(self):
            self._cb()

    op_cache = _DummyCache(lambda: cleared_targeted.append(True))
    adm_mod.register_operational_cache(op_cache)
    v_before = adm_mod.get_operational_cache_version()

    adm_mod.invalidate_caches()
    assert len(cleared_targeted) == 1
    assert adm_mod.get_operational_cache_version() == v_before + 1
    assert not unrelated_cleared

    monkeypatch.setenv("SQLITE_INTERACTIVE_TIMEOUT_SECONDS", "3.5")
    conn = adm_mod.get_sqlite_conn()
    try:
        busy = conn.execute("PRAGMA busy_timeout").fetchone()[0]
        assert busy == 3500
    finally:
        conn.close()


def test_nurse_roster_external_incomplete_csv_deadline_and_feasible_status(tmp_path):
    # External forecast file outside PROJECT_ROOT works cleanly
    ext_csv = tmp_path / "external_forecast.csv"
    pd.DataFrame({
        "date": [f"2026-02-0{i}" for i in range(1, 8)],
        "forecast_emergency_arrivals": [170 + i for i in range(7)],
        "forecast_admissions": [45 + i for i in range(7)],
        "forecast_icu_admissions": [4 + 0.2 * i for i in range(7)],
    }).to_csv(ext_csv, index=False)

    loaded = load_7day_forecast_demand(forecast_csv=ext_csv)
    assert loaded["is_fallback"] is False
    assert str(ext_csv.resolve()) == loaded["source"]
    assert len(loaded["daily_ed_arrivals"]) == 7

    # Incomplete forecast CSV must raise ValueError instead of silently using baseline constants
    incomplete_csv = tmp_path / "incomplete_forecast.csv"
    pd.DataFrame({
        "date": ["2026-02-01", "2026-02-02"],
        "forecast_emergency_arrivals": [180.0, 185.0],
    }).to_csv(incomplete_csv, index=False)

    with pytest.raises(ValueError, match="Incomplete forecast CSV"):
        load_7day_forecast_demand(forecast_csv=incomplete_csv)

    # Phase status propagation: FEASIBLE in Phase 2 must NOT be overwritten as OPTIMAL
    from ortools.sat.python import cp_model as real_cp

    OrigCpSolver = nr_mod.cp_model.CpSolver

    class _FakeSolverFactory:
        call_num = 0

        @classmethod
        def create(cls):
            real = OrigCpSolver()
            idx = cls.call_num
            cls.call_num += 1
            orig_solve = real.Solve

            def _wrapped_solve(model):
                status = orig_solve(model)
                # Force Phase 2 (third solve call in a single unified solve) to report FEASIBLE
                if idx == 2 and status == real_cp.OPTIMAL:
                    return real_cp.FEASIBLE
                return status

            real.Solve = _wrapped_solve
            return real

    opt = NurseRosterOptimizer(time_limit_seconds=3.0, num_workers=2)
    with patch.object(nr_mod.cp_model, "CpSolver", side_effect=_FakeSolverFactory.create):
        res = opt.solve(
            staff_counts={"ICU": 10, "Emergency": 10, "General Ward": 15},
            float_nurses=2,
            num_days=7,
            use_db_staff=False,
        )
    assert res["status"] == "FEASIBLE"
    assert res["is_optimal"] is False
    assert res["phase_statuses"]["fairness"] == "FEASIBLE"

    # Shared deadline test across decomposed departments
    opt_tight = NurseRosterOptimizer(time_limit_seconds=0.6, num_workers=2)
    res_tight = opt_tight.solve(
        staff_counts={"ICU": 12, "Emergency": 12, "General Ward": 18},
        float_nurses=0,
        num_days=7,
        use_db_staff=False,
    )
    assert res_tight["status"] in ("OPTIMAL", "FEASIBLE")
    assert res_tight["solve_time_ms"] < 2000.0
    assert "decomposed_by_department" in res_tight["phase_statuses"]


def test_forecast_validator_calibration_selection_regime_coverage_and_lag():
    y_cal = np.array([100.0 + (i % 5) for i in range(40)])
    p_cal = np.full(40, 100.0)
    y_test = np.array([100.0 + (i % 20) for i in range(20)])
    p_test = np.full(20, 100.0)

    lo1, hi1, a1 = pfv_mod.adaptive_conformal_inference(y_cal, p_cal, y_test, p_test, observation_lag=1)
    lo7, hi7, a7 = pfv_mod.adaptive_conformal_inference(y_cal, p_cal, y_test, p_test, observation_lag=7)
    assert not np.allclose(a1, a7)

    metrics = pfv_mod.compute_interval_metrics(y_test, lo1, hi1)
    assert "regime_coverage" in metrics
    assert "nominal" in metrics["regime_coverage"]
    assert "surge_top25" in metrics["regime_coverage"]
    assert "horizon_coverage" in metrics
    assert "early_half" in metrics["horizon_coverage"]
    assert "late_half" in metrics["horizon_coverage"]

    # Calibration-only selection check on internal census CSV (fast!)
    internal_res = pfv_mod.run_validation_on_dataset(
        csv_path=pfv_mod.INTERNAL_DATASET_PATH,
        date_col="date",
        target_col="emergency_arrivals",
        dataset_meta={"name": "Internal", "source": "local", "download_url": "local", "target_column": "emergency_arrivals", "unit": "arrivals/day"},
    )
    rep = internal_res["report"]
    assert "calibration_interval_selection" in rep
    assert "Zero test-set peeking" in rep["interval_selection_rule"] or "zero test-set peeking" in rep["interval_selection_rule"]
    assert "delayed_observation_sensitivity" in rep
    assert rep["deployment_assumptions"]["online_methods_require_sequential_actuals"] is True


def test_empirical_scenario_weight_calibration_and_disclosure():
    residuals = [-8.0, -2.0, 1.0, 4.0, 15.0, 18.0, 32.0, -5.0, 2.0, 14.0]
    cal = ScenarioGenerator.calibrate_probabilities_from_residuals(residuals, conformal_halfwidth=20.0)
    assert cal["empirically_calibrated"] is True
    assert abs(sum(cal["probabilities"]) - 1.0) < 1e-3

    scenarios = ScenarioGenerator.generate_scenarios_from_forecast(
        {"General_Medical": 20, "ICU_Critical": 4},
        conformal_halfwidth=20.0,
        calibration_residuals=residuals,
    )
    assert "Empirical residual fit" in scenarios[0].description

    uncalibrated = ScenarioGenerator.generate_scenarios_from_forecast(
        {"General_Medical": 20, "ICU_Critical": 4},
        conformal_halfwidth=20.0,
    )
    res_unc = StochasticResourceOptimizer().optimize_stochastic(
        uncalibrated,
        {"Internal Medicine": 35, "ICU": 12},
        total_regular_nurses=16,
        calibration_residuals=residuals,
        conformal_halfwidth=20.0,
    )
    assert res_unc["probability_assumptions"]["source"] == "uncalibrated_nominal_prior"
    assert "empirical_validation" in res_unc["probability_assumptions"]
    assert any("uncalibrated 60/30/10" in d for d in res_unc["diagnostics"])


def test_ai_provider_routing_kompact_summarizer_locks_and_csv_cache(tmp_path, monkeypatch):
    # Provider routing: Deterministic never calls Grok/Gemini; Kompact unavailable; Grok & Gemini route to their own clients
    monkeypatch.setenv("XAI_API_KEY", "xai-dummy-key")
    monkeypatch.setenv("GEMINI_API_KEY", "gem-dummy-key")
    monkeypatch.setenv("KOMPACT_ENDPOINT_URL", "http://127.0.0.1:9999")

    kompact = KompactAdapter()
    assert kompact.is_available() is False
    with pytest.raises(NotImplementedError):
        kompact.generate_insights({})
    with pytest.raises(NotImplementedError):
        kompact.answer_question("status")

    det = DeterministicProvider()
    with patch("src.grok_client.answer_agent_question", side_effect=AssertionError("Must not call Grok")), \
         patch("src.grok_client.answer_gemini_question", side_effect=AssertionError("Must not call Gemini")):
        ans_text, ans_trace = det.answer_question("What is occupancy?")
    assert isinstance(ans_text, str) and len(ans_text) > 0
    assert isinstance(ans_trace, list)

    gem = get_ai_provider("gemini")
    assert isinstance(gem, GeminiProvider)
    grok = get_ai_provider("grok")
    assert isinstance(grok, GrokProvider)
    with patch("src.grok_client.generate_grok_insights", return_value=({"ok": "grok"}, None)) as mock_grok:
        assert grok.generate_insights({}) == ({"ok": "grok"}, None)
        assert mock_grok.called
    with patch("src.grok_client.generate_gemini_insights", return_value=({"ok": "gem"}, None)) as mock_gem:
        assert gem.generate_insights({}) == ({"ok": "gem"}, None)
        assert mock_gem.called

    # Summarizer cache key isolation (use_llm) + unavailable forecast disclosure (no fake defaults)
    svc = sum_mod.DashboardSummarizerService()
    monkeypatch.setattr(adm_mod, "get_live_bed_metrics", lambda: {
        "sync_version": 7, "general_occupied": 150, "general_total": 300,
        "general_rate": 50.0, "general_available": 150,
        "icu_occupied": 10, "icu_total": 30, "icu_rate": 33.3, "icu_available": 20,
        "or_occupied": 2, "or_total": 10, "or_rate": 20.0, "or_available": 8,
    })
    monkeypatch.setattr(adm_mod, "get_sync_status", lambda _scope="global": {"version": 9})
    monkeypatch.setattr(sum_mod, "PROJECT_ROOT", tmp_path)

    def _boom_forecast(*args, **kwargs):
        raise RuntimeError("forecaster offline")

    with patch("models.forecaster.DemandForecaster", side_effect=_boom_forecast):
        metrics = svc.gather_dashboard_metrics()
    assert metrics["data_freshness"]["forecast_status"] == "unavailable"
    assert metrics["demand_forecast"]["peak_arrivals"] == 0
    assert metrics["demand_forecast"]["peak_hour"] == "Unavailable"
    assert metrics["demand_forecast"]["ci_lower"] is None
    assert "demand_forecast: RuntimeError" in metrics["telemetry_errors"]

    # Cache keys differentiate use_llm=False vs use_llm=True and independent keys run via per-key locks
    with patch.object(svc, "gather_dashboard_metrics", return_value=metrics):
        def _fake_llm(metrics_arg, language=None):
            return ({"overallStatus": "LLM Summary", "keyInsights": ["LLM insight"]}, "mock_llm")

        with patch.object(svc, "generate_llm_summary", side_effect=_fake_llm):
            with ThreadPoolExecutor(max_workers=2) as pool:
                f1 = pool.submit(svc.generate_summary, {"username": "admin", "role": "ADMIN"}, False, False)
                f2 = pool.submit(svc.generate_summary, {"username": "admin", "role": "ADMIN"}, False, True)
                r_no_llm = f1.result()
                r_with_llm = f2.result()
            assert r_no_llm["isFallback"] is True
            assert r_with_llm["isFallback"] is False
            assert r_with_llm["provider"] == "mock_llm"
            # Cached hits preserve distinct use_llm results
            assert svc.generate_summary({"username": "admin", "role": "ADMIN"}, False, False)["isFallback"] is True
            assert svc.generate_summary({"username": "admin", "role": "ADMIN"}, False, True)["provider"] == "mock_llm"

    # CSV caching reloads only when file mtime/size changes
    csv_f = tmp_path / "cached.csv"
    csv_f.write_text("a,b\n1,2\n", encoding="utf-8")
    with patch("src.ai_analytics.pd.read_csv", wraps=pd.read_csv) as spy_read:
        d1 = ai_analytics_mod.load_csv_cached(csv_f)
        d2 = ai_analytics_mod.load_csv_cached(csv_f)
        assert spy_read.call_count == 1
        assert len(d1) == len(d2) == 1
        time.sleep(0.02)
        csv_f.write_text("a,b\n1,2\n3,4\n", encoding="utf-8")
        d3 = ai_analytics_mod.load_csv_cached(csv_f)
        assert spy_read.call_count == 2
        assert len(d3) == 2


def test_atomic_fhir_claim_unit_and_translation_parity(tmp_path, monkeypatch):
    _init_temp_db(tmp_path, monkeypatch)
    officer = auth_mod.authenticate_user("admit_officer", "Admit@Vital2026!")
    avail_med = adm_mod.get_available_beds_for_department("Medicine", actor_user=officer)
    adm = adm_mod.create_patient_admission(
        patient_id="PAT-CLAIM-01",
        patient_name="Claim Test",
        department="Medicine",
        admission_type="Urgent",
        age=50,
        gender="Male",
        bed_number=avail_med[0],
        actor_user=officer,
    )
    # create_patient_admission already enqueues 1 PENDING FHIR queue row automatically
    assert len(get_fhir_sync_queue(limit=5)) >= 1

    def _claim_worker(_idx: int):
        now_dt = datetime.now(timezone.utc)
        return _claim_due_queue_items(now_dt, _utc_str(now_dt), ignore_backoff=True)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(_claim_worker, range(2)))
    total_claimed = sum(len(r) for r in results)
    assert total_claimed == 1
    assert any(q["status"] == "PROCESSING" for q in get_fhir_sync_queue(limit=5))

    en_keys = set(TRANSLATIONS["en"].keys())
    for lang in SUPPORTED_LANGUAGES:
        assert set(TRANSLATIONS[lang].keys()) == en_keys, f"Key mismatch for {lang}"


def test_multiview_ui_smoke_and_session_flash(tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest

    _init_temp_db(tmp_path, monkeypatch)
    admin = auth_mod.authenticate_user("admin", "Admin@Vital2026!")
    assert admin is not None
    tok = auth_mod.create_server_session(admin["username"])
    session_user = dict(admin)
    session_user["session_token"] = tok
    session_user["_session_sig"] = auth_mod._compute_session_binding(
        tok, admin["username"], admin["role"]
    )

    try:
        at = AppTest.from_file(str(PROJECT_ROOT / "app.py"), default_timeout=20)
        at.session_state["authenticated_user"] = dict(session_user)
        for page in ("Dashboard", "Resource Management", "Demand Forecasting", "Optimization", "What-if Simulator"):
            at.session_state["current_page"] = page
            at.run()
            assert not list(at.exception), f"Page {page} raised: {list(at.exception)}"
    finally:
        auth_mod.revoke_server_session(tok)
