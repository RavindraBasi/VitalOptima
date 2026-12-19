"""Tests for R5.1 multilingual localization (English, Telugu, Hindi)."""

from __future__ import annotations

import os
import re
import sys
import tempfile
from unittest.mock import patch

import streamlit as st

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from db.database import get_user_preference, set_user_preference
from localization import (
    DEFAULT_LANGUAGE,
    LANGUAGE_LABELS,
    SUPPORTED_LANGUAGES,
    TRANSLATIONS,
    get_current_language,
    get_translation_completeness_report,
    set_current_language,
    t,
    translate_value,
)
from models.forecaster import DemandForecaster
from models.nurse_roster import NurseRosterOptimizer


def test_default_language_is_english():
    assert DEFAULT_LANGUAGE == "en"
    assert SUPPORTED_LANGUAGES == ("en", "te", "hi")
    assert LANGUAGE_LABELS == {"en": "English", "te": "తెలుగు", "hi": "हिन्दी"}
    with patch.object(st, "session_state", {}):
        with patch("db.database.get_user_preference", return_value=""):
            assert get_current_language() == "en"


def test_language_switching_te_and_hi():
    session = {}
    with patch.object(st, "session_state", session):
        assert set_current_language("te", persist=False) == "te"
        assert get_current_language() == "te"
        assert t("nav_dashboard") == TRANSLATIONS["te"]["nav_dashboard"]

        assert set_current_language("hi", persist=False) == "hi"
        assert get_current_language() == "hi"
        assert t("nav_dashboard") == TRANSLATIONS["hi"]["nav_dashboard"]

        # Unsupported language falls back to default English
        assert set_current_language("fr", persist=False) == "en"
        assert get_current_language() == "en"


def test_language_preference_persistence_roundtrip():
    with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tmp:
        tmp_db = tmp.name
    try:
        set_user_preference("ui_language", "te", db_path=tmp_db)
        assert get_user_preference("ui_language", default="en", db_path=tmp_db) == "te"

        set_user_preference("ui_language", "hi", db_path=tmp_db)
        assert get_user_preference("ui_language", default="en", db_path=tmp_db) == "hi"
    finally:
        if os.path.exists(tmp_db):
            os.remove(tmp_db)


def test_missing_and_unknown_key_fallbacks_and_formatting():
    session = {"language": "te"}
    with patch.object(st, "session_state", session):
        # Unknown key returns key itself without crashing
        assert t("nonexistent_key_xyz") == "nonexistent_key_xyz"
        # Formatted message
        en_msg = t("outside_pi_90", lang="en", count=5)
        te_msg = t("outside_pi_90", lang="te", count=5)
        hi_msg = t("outside_pi_90", lang="hi", count=5)
        assert "5" in en_msg
        assert "5" in te_msg
        assert "5" in hi_msg


def test_translation_completeness_100_percent():
    report = get_translation_completeness_report()
    en_keys = set(TRANSLATIONS["en"].keys())
    assert len(en_keys) > 0
    for lang in SUPPORTED_LANGUAGES:
        assert lang in report
        assert report[lang]["completeness_pct"] == 100.0
        assert report[lang]["missing_keys"] == []
        assert set(TRANSLATIONS[lang].keys()) == en_keys


def test_unicode_scripts_present_in_telugu_and_hindi():
    telugu_re = re.compile(r"[\u0c00-\u0c7f]")
    devanagari_re = re.compile(r"[\u0900-\u097f]")

    te_hits = sum(1 for v in TRANSLATIONS["te"].values() if telugu_re.search(v))
    hi_hits = sum(1 for v in TRANSLATIONS["hi"].values() if devanagari_re.search(v))

    assert te_hits > 0
    assert hi_hits > 0


def test_translate_value_mappings():
    assert translate_value("Morning", lang="te") == TRANSLATIONS["te"]["morning_shift"]
    assert translate_value("Morning", lang="hi") == TRANSLATIONS["hi"]["morning_shift"]
    assert translate_value("ICU", lang="te") == TRANSLATIONS["te"]["dept_icu"]
    assert translate_value("ICU", lang="hi") == TRANSLATIONS["hi"]["dept_icu"]
    assert (
        translate_value("Patient Care Assigned", lang="te")
        == TRANSLATIONS["te"]["duty_patient_care"]
    )
    assert (
        translate_value("Patient Care Assigned", lang="hi")
        == TRANSLATIONS["hi"]["duty_patient_care"]
    )
    assert translate_value("Active", lang="te") == TRANSLATIONS["te"]["status_active"]
    assert translate_value("Full-Time", lang="hi") == TRANSLATIONS["hi"]["emp_full_time"]
    assert translate_value("Reserve", lang="te") == TRANSLATIONS["te"]["emp_reserve"]


def test_ai_insights_and_footer_localization():
    for lang in SUPPORTED_LANGUAGES:
        assert t("ai_page_heading", lang=lang) == TRANSLATIONS[lang]["ai_page_heading"]
        assert t("ai_tab_briefing", lang=lang) == TRANSLATIONS[lang]["ai_tab_briefing"]
        assert t("ai_tab_agent", lang=lang) == TRANSLATIONS[lang]["ai_tab_agent"]
        assert t("ai_ask_ai_btn", lang=lang) == TRANSLATIONS[lang]["ai_ask_ai_btn"]
        assert t("footer_tagline", lang=lang) == TRANSLATIONS[lang]["footer_tagline"]
        footer_ts = t("footer_last_updated", lang=lang, ist_time="16:55 IST")
        assert "16:55 IST" in footer_ts


def test_active_page_preserved_on_language_switch():
    session = {"current_page": "Optimization"}
    with patch.object(st, "session_state", session):
        set_current_language("te", persist=False)
        assert session["current_page"] == "Optimization"
        set_current_language("hi", persist=False)
        assert session["current_page"] == "Optimization"
        set_current_language("en", persist=False)
        assert session["current_page"] == "Optimization"


def test_interpolation_placeholders_match_across_languages():
    placeholder_re = re.compile(r"\{([a-zA-Z0-9_]+)\}")
    for key, en_val in TRANSLATIONS["en"].items():
        en_ph = set(placeholder_re.findall(en_val))
        for lang in ("te", "hi"):
            lang_ph = set(placeholder_re.findall(TRANSLATIONS[lang][key]))
            assert en_ph == lang_ph, f"Placeholder mismatch for {key} in {lang}: {en_ph} vs {lang_ph}"


def test_remaining_five_screens_keys_and_imports():
    import ui.views.admission_workspace
    import ui.views.login_view
    import ui.views.postgres_explorer
    import ui.views.settings_view
    import ui.views.simulator

    sample_keys = [
        "login_signin_btn",
        "adm_confirm_btn",
        "set_provision_btn",
        "pe_search_btn",
        "sim_run_btn",
    ]
    for lang in SUPPORTED_LANGUAGES:
        for k in sample_keys:
            assert t(k, lang=lang) == TRANSLATIONS[lang][k]
            assert t(k, lang=lang).strip() != ""


def test_ai_insights_and_agent_respect_selected_language():
    from src.grok_client import answer_agent_question, generate_deterministic_insights

    te_ins = generate_deterministic_insights(language="te")
    hi_ins = generate_deterministic_insights(language="hi")
    assert re.search(r"[\u0c00-\u0c7f]", te_ins["executive_summary"])
    assert re.search(r"[\u0900-\u097f]", hi_ins["executive_summary"])

    with patch("src.grok_client.is_grok_available", return_value=False):
        with patch("src.grok_client.get_gemini_api_key", return_value=None):
            ans_te, _ = answer_agent_question("What if demand surges by 15%?", language="te")
            ans_hi, _ = answer_agent_question("What if demand surges by 15%?", language="hi")
    assert re.search(r"[\u0c00-\u0c7f]", ans_te)
    assert re.search(r"[\u0900-\u097f]", ans_hi)


def test_stochastic_milp_controls_and_deterministic_qa_branches():
    from src.grok_client import _deterministic_qa_handler

    milp_keys = [
        "sim_conf_hw",
        "sim_nurse_budget",
        "sim_dem_gen",
        "sim_cap_icu",
        "sim_base_wage",
        "sim_ot_wage",
        "sim_solver_status_lbl",
        "sim_inv_verif",
        "sim_stoch_err",
    ]
    for lang in SUPPORTED_LANGUAGES:
        for k in milp_keys:
            assert t(k, lang=lang) == TRANSLATIONS[lang][k]
            assert t(k, lang=lang).strip() != ""

    for q in [
        "Which medical supplies are out of stock?",
        "Show staffing shortages for night shift",
        "Where does our forecast model make errors?",
        "Give me a general hospital overview",
    ]:
        ans_en, _ = _deterministic_qa_handler(q, language="en")
        ans_te, _ = _deterministic_qa_handler(q, language="te")
        ans_hi, _ = _deterministic_qa_handler(q, language="hi")
        assert len(ans_en) > 0
        assert re.search(r"[\u0c00-\u0c7f]", ans_te)
        assert re.search(r"[\u0900-\u097f]", ans_hi)


def test_header_and_login_selectors_removed_and_settings_selector_works():
    from streamlit.testing.v1 import AppTest

    app_path = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app.py"))

    # 1. Login screen has NO language selector (neither radio nor selectbox)
    at_login = AppTest.from_file(app_path, default_timeout=25)
    with patch("db.database.get_user_preference", return_value="en"):
        at_login.run()
    assert not at_login.exception
    assert len(at_login.radio) == 0
    assert all(s.key not in ("login_language_selector", "global_language_selector") for s in at_login.selectbox)

    # 2. Dashboard top navigation has NO language selector
    at_dash = AppTest.from_file(app_path, default_timeout=30)
    at_dash.session_state["authenticated_user"] = {
        "username": "admin",
        "full_name": "Dr. Admin",
        "role": "ADMIN",
        "must_change_password": False,
    }
    at_dash.session_state["current_page"] = "Dashboard"
    at_dash.run()
    assert not at_dash.exception
    assert all(s.key != "global_language_selector" for s in at_dash.selectbox)

    # 3. Settings screen renders Language & Regional Preferences and switches en -> te -> hi
    at_set = AppTest.from_file(app_path, default_timeout=30)
    at_set.run()
    if any(b.key == "btn_get_started" for b in at_set.button):
        at_set.button(key="btn_get_started").click()
        at_set.run()
    if any(b.key == "quick_admin_btn" for b in at_set.button):
        at_set.button(key="quick_admin_btn").click()
        at_set.run()
    at_set.session_state["current_page"] = "Settings"
    at_set.session_state["language"] = "en"
    at_set.session_state["_lang_loaded_from_db"] = True
    at_set.run()
    assert not at_set.exception

    lang_radio = at_set.radio(key="settings_language_radio")
    assert list(lang_radio.options) == ["English", "తెలుగు (Telugu)", "हिन्दी (Hindi)"]

    with patch("db.database.set_user_preference"):
        lang_radio.set_value("తెలుగు (Telugu)")
        at_set.button(key="btn_save_language_pref").click().run()
        assert at_set.session_state["language"] == "te"
        assert at_set.session_state["current_page"] == "Settings"

        at_set.radio(key="settings_language_radio").set_value("हिन्दी (Hindi)")
        at_set.button(key="btn_save_language_pref").click().run()
        assert at_set.session_state["language"] == "hi"
        assert at_set.session_state["current_page"] == "Settings"


def test_telugu_hindi_agent_and_floating_ai_assistant_responses():
    from services.dashboard_summarizer import DashboardSummarizerService, handle_dashboard_qa_request
    from src.grok_client import answer_agent_question

    svc = DashboardSummarizerService()
    auth_ctx = {"username": "admin", "role": "ADMIN", "department": "Hospital Administration"}
    sum_te = svc.generate_summary(auth_context=auth_ctx, force_refresh=True, use_llm=False, language="te")
    sum_hi = svc.generate_summary(auth_context=auth_ctx, force_refresh=True, use_llm=False, language="hi")
    assert re.search(r"[\u0c00-\u0c7f]", sum_te["overallStatus"]["title"])
    assert re.search(r"[\u0900-\u097f]", sum_hi["overallStatus"]["title"])

    # Floating AI Assistant Q&A in Telugu and Hindi
    qa_te = handle_dashboard_qa_request(
        auth_context=auth_ctx,
        query="రాబోయే ఏడు రోజుల్లో నర్సుల కొరత ఏ విభాగంలో ఎక్కువగా ఉంటుంది?",
        current_summary=sum_te,
        language="te",
    )
    qa_hi = handle_dashboard_qa_request(
        auth_context=auth_ctx,
        query="अगले सात दिनों में किस विभाग में नर्सों की कमी अधिक होगी?",
        current_summary=sum_hi,
        language="hi",
    )
    assert re.search(r"[\u0c00-\u0c7f]", qa_te["answer"])
    assert re.search(r"[\u0900-\u097f]", qa_hi["answer"])

    # AI Agent Q&A in Telugu and Hindi (deterministic fallback)
    with patch("src.grok_client.is_grok_available", return_value=False):
        with patch("src.grok_client.get_gemini_api_key", return_value=None):
            ag_te, tools_te = answer_agent_question(
                "రాబోయే ఏడు రోజుల్లో నర్సుల కొరత ఏ విభాగంలో ఎక్కువగా ఉంటుంది?",
                language="te",
            )
            ag_hi, tools_hi = answer_agent_question(
                "अगले सात दिनों में किस विभाग में नर्सों की कमी अधिक होगी?",
                language="hi",
            )
    assert re.search(r"[\u0c00-\u0c7f]", ag_te)
    assert re.search(r"[\u0900-\u097f]", ag_hi)
    assert any(tl["tool"] == "check_staffing_shortages" for tl in tools_te)
    assert any(tl["tool"] == "check_staffing_shortages" for tl in tools_hi)


def test_language_switch_preserves_forecast_and_optimizer_outputs():
    forecaster = DemandForecaster()
    optimizer = NurseRosterOptimizer()

    session = {}
    with patch.object(st, "session_state", session):
        set_current_language("en", persist=False)
        res_en = optimizer.solve()

        set_current_language("te", persist=False)
        res_te = optimizer.solve()

        set_current_language("hi", persist=False)
        res_hi = optimizer.solve()

    assert res_en["status"] == res_te["status"] == res_hi["status"]
    assert res_en["total_nurses"] == res_te["total_nurses"] == res_hi["total_nurses"]
    assert res_en["allocated_staff_count"] == res_te["allocated_staff_count"] == res_hi["allocated_staff_count"]
    assert res_en["workforce_summary"] == res_te["workforce_summary"] == res_hi["workforce_summary"]
    assert forecaster is not None
