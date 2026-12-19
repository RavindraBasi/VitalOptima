"""
Automated tests for Live Alert Demonstration (R5):
- Navigation placement immediately below Historical Data & Records
- Scenario evaluation using existing AlertClassifier thresholds
- Strict production database isolation
- Automatic voice pipeline integration and multilingual support (en, te, hi)
- Reset Demonstration isolation
"""
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from services.alert_audio import detect_new_audio_alerts
from services.alert_classifier import SEVERITY_CRITICAL
from services.live_alert_demo_service import (
    DEFAULT_DEMO_SCENARIO,
    DEMO_PRESETS,
    evaluate_demo_scenario,
    validate_demo_scenario,
)


def test_navigation_placement_and_translations():
    app_src = (ROOT_DIR / "app.py").read_text(encoding="utf-8")
    idx_hist = app_src.index('"Historical Data & Records",')
    idx_demo = app_src.index('"Live Alert Demonstration",')
    assert idx_demo > idx_hist
    # Ensure Live Alert Demonstration is immediately after Historical Data & Records
    between = app_src[idx_hist:idx_demo]
    assert between.count("\n") <= 2

    from localization.translations import TRANSLATIONS

    demo_keys = [k for k in TRANSLATIONS["en"] if k.startswith("demo_") or k == "nav_live_alert_demo"]
    assert len(demo_keys) >= 40
    for lang in ("en", "te", "hi"):
        for k in demo_keys:
            val = TRANSLATIONS[lang].get(k, "")
            assert isinstance(val, str) and len(val.strip()) > 0, f"Missing {k} in {lang}"
            if lang == "te":
                assert any(0x0C00 <= ord(c) <= 0x0C7F for c in val), f"Expected Telugu script for {k}"
            elif lang == "hi":
                assert any(0x0900 <= ord(c) <= 0x097F for c in val), f"Expected Devanagari script for {k}"


def test_demo_scenario_evaluation_thresholds_and_dedup():
    # Normal operations -> 0 alerts
    res_norm = evaluate_demo_scenario(DEFAULT_DEMO_SCENARIO, seq=1, scenario_name="Normal")
    assert res_norm["ok"] is True
    assert res_norm["evaluated_alerts"] == []
    assert res_norm["new_alerts"] == []

    # Invalid input -> safe error without crash
    _, errs = validate_demo_scenario({"total_beds": 0, "occupied_beds": 5, "available_nurses": -1})
    assert len(errs) >= 2
    res_bad = evaluate_demo_scenario({"total_beds": 0, "occupied_beds": 5})
    assert res_bad["ok"] is False

    # Staffing shortage preset -> CRITICAL alert via existing classifier
    shortage_vals = DEMO_PRESETS["staffing_shortage"]["values"]
    res_staff = evaluate_demo_scenario(
        shortage_vals,
        previous_scenario=DEFAULT_DEMO_SCENARIO,
        active_fingerprints=res_norm["active_fingerprints"],
        seq=2,
        scenario_name="Nursing Staff Shortage",
    )
    assert res_staff["ok"] is True
    assert len(res_staff["new_alerts"]) == 1
    assert res_staff["new_alerts"][0]["severity"] == SEVERITY_CRITICAL
    assert res_staff["new_alerts"][0]["is_demo"] is True
    assert any(c["field"] == "available_nurses" and c["before"] == 12 and c["after"] == 8 for c in res_staff["changes"])

    # Reapplying unchanged scenario -> deduplicated (0 new_alerts)
    res_dup = evaluate_demo_scenario(
        shortage_vals,
        previous_scenario=shortage_vals,
        active_fingerprints=res_staff["active_fingerprints"],
        seq=3,
        scenario_name="Nursing Staff Shortage",
    )
    assert res_dup["new_alerts"] == []

    # All critical presets trigger >= 1 CRITICAL alert when evaluated
    for pkey in ("high_occupancy", "staffing_shortage", "emergency_surge", "critical_resource"):
        r = evaluate_demo_scenario(DEMO_PRESETS[pkey]["values"], seq=10, scenario_name=pkey)
        assert r["ok"] is True
        assert any(a["severity"] == SEVERITY_CRITICAL for a in r["new_alerts"]), f"{pkey} should trigger CRITICAL"

    # Inventory stockout and low-stock warning via classify_inventory_stock
    inv_low = dict(DEFAULT_DEMO_SCENARIO, closing_stock=35, reorder_level=40)
    r_low = evaluate_demo_scenario(inv_low, previous_scenario=DEFAULT_DEMO_SCENARIO, seq=11, scenario_name="Low Stock")
    assert len(r_low["new_alerts"]) == 1
    assert r_low["new_alerts"][0]["category"] == "INVENTORY"
    assert r_low["new_alerts"][0]["severity"] == "WARNING"
    dispatched_inv, _ = detect_new_audio_alerts(
        r_low["new_alerts"],
        seen_ids=set(),
        initialize_baseline=False,
        lang="en",
        prefs={"sound_enabled": True, "voice_enabled": True, "muted": False},
    )
    assert len(dispatched_inv) == 1
    assert "N95 Respirators" in dispatched_inv[0]["spoken_text"]


def test_demo_multilingual_voice_pipeline_and_db_isolation(tmp_path, monkeypatch):
    import db.database as db_mod
    from services.alert_manager import get_alert_events
    from streamlit.testing.v1 import AppTest

    db_file = tmp_path / "demo_isolated.db"
    monkeypatch.setattr(db_mod, "DB_PATH", db_file)
    db_mod.init_db()

    # Mark admin onboarding completed so dashboard/demo opens directly
    db_mod.set_user_preference("onboarding_status_admin", "completed", db_path=str(db_file))
    prod_before = get_alert_events(include_dismissed=True, include_resolved=True, db_path=str(db_file))

    at = AppTest.from_file(str(ROOT_DIR / "app.py"), default_timeout=30)
    at.run()
    if any(b.key == "btn_get_started" for b in at.button):
        at.button(key="btn_get_started").click()
        at.run()
    if any(b.key == "quick_admin_btn" for b in at.button):
        at.button(key="quick_admin_btn").click()
        at.run()

    # Navigate to Live Alert Demonstration
    assert any(b.key == "nav_btn_live_alert_demo" for b in at.button)
    at.button(key="nav_btn_live_alert_demo").click()
    at.run()
    assert not at.exception

    # One-time voice activation
    if any(b.key == "btn_demo_enable_voice" for b in at.button):
        at.button(key="btn_demo_enable_voice").click()
        at.run()
    assert at.session_state["_audio_user_unlocked"] is True

    # Populate Staffing Shortage preset (must NOT create alerts yet)
    at.button(key="btn_demo_preset_staffing_shortage").click()
    at.run()
    assert at.session_state["_vo_demo_alerts"] == []

    # Click Apply Scenario -> generates alert automatically and feeds audio pipeline
    at.button(key="btn_demo_apply_scenario").click()
    at.run()
    assert not at.exception
    demo_alerts = at.session_state["_vo_demo_alerts"]
    assert len(demo_alerts) == 1
    assert demo_alerts[0]["severity"] == SEVERITY_CRITICAL
    assert len(at.session_state["_vo_demo_history"]) == 1

    # Verify multilingual spoken text generation for en, te, hi
    for lang_code in ("en", "te", "hi"):
        dispatched, _ = detect_new_audio_alerts(
            demo_alerts,
            seen_ids=set(),
            initialize_baseline=False,
            lang=lang_code,
            prefs={"sound_enabled": True, "voice_enabled": True, "muted": False},
        )
        assert len(dispatched) == 1
        assert dispatched[0]["sound_mode"] == "critical_buzzer"
        if lang_code == "te":
            assert any(0x0C00 <= ord(c) <= 0x0C7F for c in dispatched[0]["spoken_text"])
        elif lang_code == "hi":
            assert any(0x0900 <= ord(c) <= 0x097F for c in dispatched[0]["spoken_text"])

    # Reset Demonstration clears only demo state, never production DB
    at.checkbox(key="demo_chk_confirm_reset").check()
    at.run()
    at.button(key="btn_demo_reset").click()
    at.run()
    assert at.session_state["_vo_demo_alerts"] == []
    assert at.session_state["_vo_demo_history"] == []

    prod_after = get_alert_events(include_dismissed=True, include_resolved=True, db_path=str(db_file))
    assert prod_after == prod_before
