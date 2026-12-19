"""
Automated tests for R5.4 Commit 1: Guided Onboarding Experience.
"""
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from services.onboarding_service import (
    ONBOARDING_STEPS,
    TOTAL_ONBOARDING_STEPS,
    get_persisted_onboarding_status,
    mark_onboarding_status,
    should_show_onboarding,
)


def test_onboarding_step_count_and_pre_auth_guard(tmp_path):
    import db.database as db_mod

    db_file = tmp_path / "onb_unit.db"
    orig = db_mod.DB_PATH
    try:
        db_mod.DB_PATH = db_file
        db_mod.init_db()

        assert TOTAL_ONBOARDING_STEPS == 5
        assert len(ONBOARDING_STEPS) == 5

        # Never appears before authentication
        assert should_show_onboarding(None, db_path=str(db_file)) is False
        assert should_show_onboarding({}, db_path=str(db_file)) is False

        # Appears for a fresh authenticated user
        user = {"username": "fresh_nurse", "role": "ADMIN"}
        assert should_show_onboarding(user, db_path=str(db_file)) is True

        # Persisting completion prevents reappearance
        mark_onboarding_status("fresh_nurse", "completed", db_path=str(db_file))
        assert get_persisted_onboarding_status("fresh_nurse", db_path=str(db_file)) == "completed"
        assert should_show_onboarding(user, db_path=str(db_file)) is False

        # Different user still gets first-run onboarding
        user2 = {"username": "another_staff", "role": "ADMIN"}
        assert should_show_onboarding(user2, db_path=str(db_file)) is True
        mark_onboarding_status("another_staff", "skipped", db_path=str(db_file))
        assert get_persisted_onboarding_status("another_staff", db_path=str(db_file)) == "skipped"
        assert should_show_onboarding(user2, db_path=str(db_file)) is False
    finally:
        db_mod.DB_PATH = orig


def test_onboarding_apptest_navigation_skip_and_completion(tmp_path, monkeypatch):
    import db.database as db_mod
    from streamlit.testing.v1 import AppTest

    db_file = tmp_path / "onb_apptest.db"
    monkeypatch.setattr(db_mod, "DB_PATH", db_file)
    db_mod.init_db()

    at = AppTest.from_file(str(ROOT_DIR / "app.py"), default_timeout=30)
    at.run()

    # Before login: onboarding controls must NOT be shown
    assert all(b.key != "onb_btn_next" for b in at.button)

    if any(b.key == "btn_get_started" for b in at.button):
        at.button(key="btn_get_started").click()
        at.run()
    assert all(b.key != "onb_btn_next" for b in at.button)

    if any(b.key == "quick_admin_btn" for b in at.button):
        at.button(key="quick_admin_btn").click()
        at.run()

    assert not at.exception
    # Step 1 visible
    assert any(b.key == "onb_btn_next" for b in at.button)
    assert any(b.key == "onb_btn_skip" for b in at.button)
    assert all(b.key != "onb_btn_prev" for b in at.button)

    # Next -> Step 2, Previous -> Step 1
    at.button(key="onb_btn_next").click()
    at.run()
    assert any(b.key == "onb_btn_prev" for b in at.button)
    at.button(key="onb_btn_prev").click()
    at.run()
    assert all(b.key != "onb_btn_prev" for b in at.button)

    # Advance to Step 5 and Finish
    for _ in range(4):
        at.button(key="onb_btn_next").click()
        at.run()
    assert any(b.key == "onb_btn_finish" for b in at.button)
    at.button(key="onb_btn_finish").click()
    at.run()

    assert not at.exception
    assert all(b.key not in ("onb_btn_next", "onb_btn_finish") for b in at.button)

    # Subsequent reruns and page navigation do not restart onboarding
    at.session_state["current_page"] = "Settings"
    at.run()
    assert not at.exception
    assert all(b.key not in ("onb_btn_next", "onb_btn_finish") for b in at.button)
    assert any(r.key == "settings_language_radio" for r in at.radio)


def test_onboarding_apptest_skip(tmp_path, monkeypatch):
    import db.database as db_mod
    from streamlit.testing.v1 import AppTest

    db_file = tmp_path / "onb_skip.db"
    monkeypatch.setattr(db_mod, "DB_PATH", db_file)
    db_mod.init_db()

    at = AppTest.from_file(str(ROOT_DIR / "app.py"), default_timeout=30)
    at.run()
    if any(b.key == "btn_get_started" for b in at.button):
        at.button(key="btn_get_started").click()
        at.run()
    if any(b.key == "quick_admin_btn" for b in at.button):
        at.button(key="quick_admin_btn").click()
        at.run()

    assert any(b.key == "onb_btn_skip" for b in at.button)
    at.button(key="onb_btn_skip").click()
    at.run()
    assert not at.exception
    assert all(b.key not in ("onb_btn_next", "onb_btn_skip") for b in at.button)
    assert get_persisted_onboarding_status("admin", db_path=str(db_file)) == "skipped"


def test_onboarding_translations_complete_in_en_te_hi():
    from localization.translations import TRANSLATIONS

    onb_keys = [k for k in TRANSLATIONS["en"] if k.startswith("onb_")]
    assert len(onb_keys) >= 18
    for lang in ("en", "te", "hi"):
        for k in onb_keys:
            val = TRANSLATIONS[lang].get(k, "")
            assert isinstance(val, str) and len(val.strip()) > 0, f"Missing {k} in {lang}"
            if lang == "te":
                assert any(0x0C00 <= ord(c) <= 0x0C7F for c in val), f"Expected Telugu script for {k}"
            elif lang == "hi":
                assert any(0x0900 <= ord(c) <= 0x097F for c in val), f"Expected Devanagari script for {k}"


def test_onboarding_replay_from_settings_and_multilingual(tmp_path, monkeypatch):
    import db.database as db_mod
    from streamlit.testing.v1 import AppTest

    db_file = tmp_path / "onb_replay.db"
    monkeypatch.setattr(db_mod, "DB_PATH", db_file)
    db_mod.init_db()

    # Pre-mark admin as completed
    mark_onboarding_status("admin", "completed", db_path=str(db_file))

    at = AppTest.from_file(str(ROOT_DIR / "app.py"), default_timeout=30)
    at.run()
    if any(b.key == "btn_get_started" for b in at.button):
        at.button(key="btn_get_started").click()
        at.run()
    if any(b.key == "quick_admin_btn" for b in at.button):
        at.button(key="quick_admin_btn").click()
        at.run()

    # Completed user does not get auto-onboarding
    assert all(b.key != "onb_btn_next" for b in at.button)

    # Navigate to Settings -> Replay button is present
    at.session_state["current_page"] = "Settings"
    at.run()
    assert any(b.key == "btn_replay_onboarding" for b in at.button)

    # Click Replay -> opens at Step 1 without erasing persisted 'completed' status
    at.button(key="btn_replay_onboarding").click()
    at.run()
    assert not at.exception
    assert any(b.key == "onb_btn_next" for b in at.button)
    assert all(b.key != "onb_btn_prev" for b in at.button)
    assert get_persisted_onboarding_status("admin", db_path=str(db_file)) == "completed"

    # Switch language while onboarding is open -> stays translated without crashing or losing status
    for lang in ("te", "hi", "en"):
        at.session_state["language"] = lang
        at.session_state["_lang_loaded_from_db"] = True
        at.run()
        assert not at.exception
        assert any(b.key == "onb_btn_next" for b in at.button)

    # Skip the replayed walkthrough -> closes dialog and persists 'skipped', then Replay works again
    at.button(key="onb_btn_skip").click()
    at.run()
    assert all(b.key != "onb_btn_next" for b in at.button)
    assert get_persisted_onboarding_status("admin", db_path=str(db_file)) == "skipped"
    at.button(key="btn_replay_onboarding").click()
    at.run()
    assert any(b.key == "onb_btn_next" for b in at.button)
    assert get_persisted_onboarding_status("admin", db_path=str(db_file)) == "skipped"


def test_onboarding_per_user_isolation(tmp_path):
    import db.database as db_mod

    db_file = tmp_path / "onb_users.db"
    orig = db_mod.DB_PATH
    try:
        db_mod.DB_PATH = db_file
        db_mod.init_db()

        user_a = {"username": "dr_alpha", "role": "ADMIN"}
        user_b = {"username": "officer_beta", "role": "ADMISSION_OFFICER"}

        assert should_show_onboarding(user_a, db_path=str(db_file)) is True
        mark_onboarding_status("dr_alpha", "completed", db_path=str(db_file))
        assert should_show_onboarding(user_a, db_path=str(db_file)) is False

        # User B still sees onboarding; completing User B does not affect User A
        assert should_show_onboarding(user_b, db_path=str(db_file)) is True
        mark_onboarding_status("officer_beta", "skipped", db_path=str(db_file))
        assert get_persisted_onboarding_status("dr_alpha", db_path=str(db_file)) == "completed"
        assert get_persisted_onboarding_status("officer_beta", db_path=str(db_file)) == "skipped"
    finally:
        db_mod.DB_PATH = orig


def test_onboarding_multi_user_session_switch_and_pref_isolation(tmp_path, monkeypatch):
    import db.database as db_mod
    from types import SimpleNamespace
    import services.onboarding_service as onb_svc

    db_file = tmp_path / "onb_switch.db"
    monkeypatch.setattr(db_mod, "DB_PATH", db_file)
    db_mod.init_db()

    fake_st = SimpleNamespace(session_state={})
    monkeypatch.setattr(onb_svc, "_get_st", lambda: fake_st)

    # Seed unrelated preferences for User A
    db_mod.set_user_preference("language", "te", db_path=str(db_file))
    db_mod.set_user_preference("audio_volume", "0.75", db_path=str(db_file))
    onb_svc.mark_onboarding_status("user_a", "completed", db_path=str(db_file))

    # User A requests replay -> opens at Step 1 without erasing completed status or other prefs
    onb_svc.request_onboarding_replay("user_a")
    assert fake_st.session_state["_onboarding_replay_requested"] is True
    assert fake_st.session_state["_onboarding_step"] == 1
    assert onb_svc.get_persisted_onboarding_status("user_a", db_path=str(db_file)) == "completed"
    assert db_mod.get_user_preference("language", db_path=str(db_file)) == "te"
    assert db_mod.get_user_preference("audio_volume", db_path=str(db_file)) == "0.75"

    # Switch authenticated user to User B in the same session -> replay request must not leak
    fake_st.session_state["_onboarding_step"] = 4
    assert onb_svc.should_show_onboarding({"username": "user_b", "role": "ADMIN"}, db_path=str(db_file)) is True
    assert fake_st.session_state["_onboarding_active_user"] == "user_b"
    assert fake_st.session_state["_onboarding_replay_requested"] is False
    assert fake_st.session_state["_onboarding_step"] == 1


def test_onboarding_does_not_collide_with_notification_dialog(tmp_path, monkeypatch):
    import db.database as db_mod
    import streamlit as st
    import ui.onboarding as onb_ui

    db_file = tmp_path / "onb_collision.db"
    monkeypatch.setattr(db_mod, "DB_PATH", db_file)
    db_mod.init_db()

    called = {"dialog": False}
    monkeypatch.setattr(onb_ui, "_show_onboarding_dialog", lambda username: called.__setitem__("dialog", True))
    monkeypatch.setitem(st.session_state, "vo_notif_dialog_open", True)

    onb_ui.render_onboarding_if_needed({"username": "fresh_user", "role": "ADMIN"})
    assert called["dialog"] is False
    st.session_state.pop("vo_notif_dialog_open", None)
