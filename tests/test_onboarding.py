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
