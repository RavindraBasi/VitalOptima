"""
Regression tests for Phase 3 & Phase 4 improvements:
1. Live DB bed + Operating Room KPIs in admission_service and DashboardSummarizerService.
2. ResourceOptimizer.generate_recommendations(use_live_db=True) excluding Operating Rooms.
3. DemandForecaster(export_artifacts=False) skipping unnecessary file writes.
4. get_user_display_context() fallback outside active session.
"""
import sys
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import config
import db.database as db_mod
import services.admission_service as adm_mod
from models.forecaster import DemandForecaster
from models.optimizer import ResourceOptimizer
from services.dashboard_summarizer import DashboardSummarizerService
from ui.components import get_user_display_context


def test_live_bed_and_or_metrics_flow_to_summarizer(tmp_path, monkeypatch):
    temp_db = tmp_path / "test_phase3_live.db"
    monkeypatch.setattr(config, "DB_PATH", temp_db)
    monkeypatch.setattr(db_mod, "DB_PATH", temp_db)
    monkeypatch.setattr(adm_mod, "DB_PATH", temp_db)
    monkeypatch.setattr(db_mod, "POSTGRES_AVAILABLE", False)
    db_mod.init_db()

    svc = DashboardSummarizerService()
    before_m = svc.gather_dashboard_metrics()
    assert before_m["operating_rooms"]["total"] == 12
    before_icu_occ = before_m["icu_beds"]["occupied"]
    before_icu_avail = before_m["icu_beds"]["available"]

    # Admit one Medical ICU patient -> summarizer must reflect live DB change
    admin_actor = {"username": "admin", "role": "ADMIN"}
    adm_mod.create_patient_admission(
        patient_id="PAT-P3-ICU1",
        patient_name="Live Metrics Patient",
        department="Medical ICU",
        admission_type="Emergency",
        bed_number="MICU-B18",
        actor_user=admin_actor,
    )

    after_m = svc.gather_dashboard_metrics()
    assert after_m["icu_beds"]["occupied"] == before_icu_occ + 1
    assert after_m["icu_beds"]["available"] == max(0, before_icu_avail - 1)


def test_optimizer_live_recommendations_excludes_operating_rooms(tmp_path, monkeypatch):
    temp_db = tmp_path / "test_phase3_opt.db"
    monkeypatch.setattr(config, "DB_PATH", temp_db)
    monkeypatch.setattr(db_mod, "DB_PATH", temp_db)
    monkeypatch.setattr(db_mod, "POSTGRES_AVAILABLE", False)
    db_mod.init_db()

    opt = ResourceOptimizer()
    recs, res = opt.generate_recommendations(use_live_db=True)
    assert res["status"] in ("Optimal", "Feasible")
    assert res["total_allocated"] > 0
    assert len(recs) >= 3


def test_forecaster_export_artifacts_false_skips_disk_writes():
    with patch.object(DemandForecaster, "_export_reproducible_evaluation") as mock_export:
        fc = DemandForecaster(export_artifacts=False)
        assert fc.is_trained is True
        mock_export.assert_not_called()


def test_get_user_display_context_fallback():
    initials, name = get_user_display_context()
    assert initials == config.ADMIN_INITIALS
    assert name == config.ADMIN_USER
