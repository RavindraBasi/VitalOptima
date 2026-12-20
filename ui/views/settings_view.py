"""
VitalOptima Settings & Access Management View
Enterprise console for regional preferences, notification & alert diagnostics,
aligned accessor directory + security controls, audit verification, and HL7 FHIR monitoring.
"""
import html
import re
import pandas as pd
import streamlit as st
from config import HOSPITAL_NAME, ADMIN_USER, ADMIN_INITIALS, get_system_timestamp
from services.auth_service import (
    get_current_user, require_permission, get_all_users, create_new_user, toggle_user_status, delete_user,
    update_user_password, update_user_profile, validate_password_complexity,
    get_recent_audit_logs, logout_user, has_permission, verify_audit_integrity,
    ROLE_ADMIN, ROLE_ADMISSION_OFFICER, ROLE_DOCTOR, ROLE_NURSE, ROLE_OPERATIONS_MANAGER,
)
from ui.components import render_top_nav, render_footer, escape_html, format_safe_ui_error
from localization import SUPPORTED_LANGUAGES, get_current_language, set_current_language, t


def _clear_directory_filters() -> None:
    """Reset directory search and filter controls before widgets instantiate."""
    st.session_state["set_dir_search"] = ""
    st.session_state["set_dir_role"] = "All Roles"
    st.session_state["set_dir_status"] = "All Statuses"


def _render_password_checklist(pw_value: str, confirm_value: str) -> None:
    """Render live non-blocking password complexity and confirmation feedback."""
    if not pw_value and not confirm_value:
        return
    checks = [
        ("At least 8 characters", len(pw_value) >= 8),
        ("Uppercase letter (A-Z)", bool(re.search(r"[A-Z]", pw_value))),
        ("Lowercase letter (a-z)", bool(re.search(r"[a-z]", pw_value))),
        ("Numeric digit (0-9)", bool(re.search(r"\d", pw_value))),
        ("Special character (!@#$...)", bool(re.search(r"[!@#$%^&*(),.?\":{}|<>\-_=+\[\]\\/`~]", pw_value))),
        ("Matches confirmation", bool(pw_value) and pw_value == confirm_value),
    ]
    items_html = []
    for label, ok in checks:
        cls = "is-ok" if ok else "is-bad"
        mark = "&#10003;" if ok else "&#8226;"
        items_html.append(f'<div class="vo-pw-rule {cls}"><span>{mark}</span><span>{html.escape(label)}</span></div>')
    st.markdown(f'<div class="vo-pw-check-grid">{"".join(items_html)}</div>', unsafe_allow_html=True)


def _classify_audit_event(entry: dict) -> tuple[str, str]:
    """Classify audit event into (css_modifier, symbol)."""
    status = str(entry.get("status") or "SUCCESS").upper()
    action = str(entry.get("action") or "").lower()
    if status != "SUCCESS":
        return "is-alert", "!"
    if "password" in action or "role" in action or "delete" in action or "status" in action:
        return "is-security", "🔒"
    if "login" in action or "auth" in action:
        return "is-success", "✓"
    if "verify" in action or "warn" in action or "retry" in action:
        return "is-warning", "⚡"
    return "is-info", "ℹ"


def _render_audit_timeline(logs: list, max_items: int = 10) -> None:
    """Render security & RBAC audit records as a color-coded vertical activity timeline."""
    items_html = []
    for entry in logs[:max_items]:
        status = str(entry.get("status") or "SUCCESS").upper()
        is_ok = status == "SUCCESS"
        item_cls, node_icon = _classify_audit_event(entry)
        badge_cls = "teal" if is_ok else "danger"
        status_label = "VERIFIED" if is_ok else html.escape(status)
        action = html.escape(str(entry.get("action") or "system.event"))
        actor = html.escape(str(entry.get("actor_username") or "system"))
        role = html.escape(str(entry.get("actor_role") or "-"))
        target_id = html.escape(str(entry.get("target_id") or "-"))
        target_type = html.escape(str(entry.get("target_type") or "resource"))
        ts = html.escape(str(entry.get("timestamp") or "-"))
        details = html.escape(str(entry.get("details") or ""))

        detail_block = f'<div class="vo-audit-detail">{details}</div>' if details else ""
        items_html.append(
            f'<div class="vo-audit-item {item_cls}">'
            f'  <span class="vo-audit-node" aria-hidden="true">{node_icon}</span>'
            f'  <div class="vo-audit-card">'
            f'    <div class="vo-audit-top">'
            f'      <span class="vo-audit-action">{action}</span>'
            f'      <span class="vo-audit-time">{ts}</span>'
            f'    </div>'
            f'    <div class="vo-audit-meta">'
            f'      <span class="vo-set-pill {badge_cls}">{status_label}</span>'
            f'      <span class="vo-set-pill blue">@{actor}</span>'
            f'      <span class="vo-set-pill">{role}</span>'
            f'      <span class="vo-set-pill">Target: {target_type} / {target_id}</span>'
            f'    </div>'
            f'    {detail_block}'
            f'  </div>'
            f'</div>'
        )
    st.markdown(f'<div class="vo-audit-timeline">{"".join(items_html)}</div>', unsafe_allow_html=True)


def show_settings_view():
    """Renders the administrative settings and accessor management view."""
    user = get_current_user()
    if not user:
        st.error(t("set_auth_req"))
        return

    # Least-privilege backend check
    try:
        require_permission("users.manage", user)
    except PermissionError as e:
        st.error(f"⛔ {str(e)}")
        return

    user_name = user.get("full_name", ADMIN_USER)
    user_initials = user.get("username", ADMIN_INITIALS)[:2].upper()
    render_top_nav(HOSPITAL_NAME, get_system_timestamp(), user_initials, user_name)

    # ── Unified Enterprise Hero Banner (Flush Left & Right Edges) ──
    with st.container(border=False, key="panel_settings_hero_shell"):
        hdr_col, signout_col = st.columns([5.6, 1.0], vertical_alignment="center")
        with hdr_col:
            st.markdown(f"""
            <div class="vo-set-hero">
                <div class="vo-set-hero-left">
                    <span class="vo-set-hero-gear" aria-hidden="true">
                        <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                            <circle cx="12" cy="12" r="3"></circle>
                            <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9c.26.604.852.997 1.51 1H21a2 2 0 1 1 0 4h-.09c-.658.003-1.25.396-1.51 1z"></path>
                        </svg>
                    </span>
                    <div>
                        <div class="vo-set-eyebrow">Administrator Console</div>
                        <h1 class="vo-set-title">{escape_html(str(t("settings_title")))}</h1>
                        <p class="vo-set-subtitle">{escape_html(str(t("settings_subtitle")))}</p>
                    </div>
                </div>
            </div>
            """, unsafe_allow_html=True)
        with signout_col:
            if st.button(t("sign_out"), key="btn_settings_signout", width="stretch", type="secondary"):
                logout_user()
                st.rerun()

    users_list = get_all_users(actor_user=user)
    admin_count = sum(1 for u in users_list if u.get("role") == ROLE_ADMIN and u.get("is_active", 1))
    officer_count = sum(1 for u in users_list if u.get("role") == ROLE_ADMISSION_OFFICER and u.get("is_active", 1))
    clin_ops_count = sum(
        1 for u in users_list
        if u.get("role") in (ROLE_DOCTOR, ROLE_NURSE, ROLE_OPERATIONS_MANAGER) and u.get("is_active", 1)
    )
    active_total = sum(1 for u in users_list if u.get("is_active", 1))

    # ── 4 Glassmorphism KPI Cards ──
    st.markdown(f"""
    <div class="vo-set-kpi-grid">
        <div class="vo-set-kpi-card accent-blue" tabindex="0">
            <div class="vo-set-kpi-top">
                <span class="vo-set-kpi-label">{escape_html(str(t("set_total_accessors")))}</span>
                <span class="vo-set-kpi-icon" aria-hidden="true">
                    <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/></svg>
                </span>
            </div>
            <div class="vo-set-kpi-value">{len(users_list)}</div>
            <div class="vo-set-kpi-foot"><span class="vo-set-kpi-dot"></span><span>{active_total} active directory accounts</span></div>
        </div>
        <div class="vo-set-kpi-card accent-indigo" tabindex="0">
            <div class="vo-set-kpi-top">
                <span class="vo-set-kpi-label">{escape_html(str(t("set_hosp_admins")))}</span>
                <span class="vo-set-kpi-icon" aria-hidden="true">
                    <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/></svg>
                </span>
            </div>
            <div class="vo-set-kpi-value">{admin_count}</div>
            <div class="vo-set-kpi-foot"><span class="vo-set-kpi-dot" style="background:#4F46E5;"></span><span>Full Command Access</span></div>
        </div>
        <div class="vo-set-kpi-card accent-teal" tabindex="0">
            <div class="vo-set-kpi-top">
                <span class="vo-set-kpi-label">{escape_html(str(t("set_adm_officers")))}</span>
                <span class="vo-set-kpi-icon" aria-hidden="true">
                    <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/></svg>
                </span>
            </div>
            <div class="vo-set-kpi-value">{officer_count}</div>
            <div class="vo-set-kpi-foot"><span class="vo-set-kpi-dot" style="background:#06B6D4;"></span><span>+{clin_ops_count} Clinical / Ops Active</span></div>
        </div>
        <div class="vo-set-kpi-card accent-emerald" tabindex="0">
            <div class="vo-set-kpi-top">
                <span class="vo-set-kpi-label">{escape_html(str(t("set_sec_level")))}</span>
                <span class="vo-set-kpi-icon" aria-hidden="true">
                    <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="11" width="18" height="11" rx="2" ry="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg>
                </span>
            </div>
            <div class="vo-set-kpi-value compact">NIST PBKDF2-SHA256</div>
            <div class="vo-set-kpi-foot"><span class="vo-set-kpi-dot"></span><span>Salted Hash Storage</span></div>
        </div>
    </div>
    """, unsafe_allow_html=True)

    # ── Symmetric Left/Right Preferences Rows ([1.15, 1.0] straight down the page) ──
    _SETTINGS_LANG_LABELS = {
        "en": "English",
        "te": "తెలుగు (Telugu)",
        "hi": "हिन्दी (Hindi)",
    }
    cur_lang = get_current_language()

    pref_r1_left, pref_r1_right = st.columns([1.15, 1.0], gap="medium")
    with pref_r1_left:
        with st.container(border=False, key="panel_settings_lang"):
            st.markdown(f"""
            <div class="vo-set-section-head">
                <div>
                    <div class="vo-set-section-title">{escape_html(str(t('set_lang_prefs_hdr')))}</div>
                    <div class="vo-set-section-desc">{escape_html(str(t('set_lang_prefs_desc')))}</div>
                </div>
                <span class="vo-set-section-badge teal">{escape_html(_SETTINGS_LANG_LABELS.get(cur_lang, cur_lang))}</span>
            </div>
            """, unsafe_allow_html=True)
            l_c1, l_c2 = st.columns([2.7, 1.15], vertical_alignment="center")
            with l_c1:
                selected_lang_code = st.radio(
                    t("language_label"),
                    options=list(SUPPORTED_LANGUAGES),
                    index=list(SUPPORTED_LANGUAGES).index(cur_lang),
                    format_func=lambda code: _SETTINGS_LANG_LABELS.get(code, code),
                    horizontal=True,
                    key="settings_language_radio",
                    label_visibility="collapsed",
                )
            with l_c2:
                if st.button(t("set_apply_lang_btn"), type="primary", width="stretch", key="btn_save_language_pref"):
                    if selected_lang_code != cur_lang:
                        set_current_language(selected_lang_code, persist=True)
                        st.session_state["lang_saved_notice"] = selected_lang_code
                        st.rerun()
                    else:
                        st.info(t("set_lang_already_active"))
            if st.session_state.pop("lang_saved_notice", None):
                st.success(t("set_lang_saved_ok"))

    with pref_r1_right:
        with st.container(border=False, key="panel_settings_tour"):
            st.markdown(f"""
            <div class="vo-set-section-head">
                <div>
                    <div class="vo-set-section-title">{escape_html(str(t('onb_replay_hdr')))}</div>
                    <div class="vo-set-section-desc">{escape_html(str(t('onb_replay_desc')))}</div>
                </div>
                <span class="vo-set-section-badge blue">Walkthrough</span>
            </div>
            """, unsafe_allow_html=True)
            t_c1, t_c2 = st.columns([1.45, 1.0], vertical_alignment="center")
            with t_c1:
                st.markdown(
                    '<div class="vo-set-pill-row" style="margin:0;">'
                    '<span class="vo-set-pill blue">5-Step Interactive Tour</span>'
                    '<span class="vo-set-pill teal">Zero Data Changes</span>'
                    '</div>',
                    unsafe_allow_html=True,
                )
            with t_c2:
                if st.button(t("onb_replay_btn"), key="btn_replay_onboarding", type="secondary", width="stretch"):
                    from services.onboarding_service import request_onboarding_replay
                    request_onboarding_replay(user.get("username", ""))
                    st.rerun()

    from services.alert_audio import build_test_alert_event, get_audio_preferences, get_speech_locale, save_audio_preferences
    from services.telugu_tts import get_telugu_tts_status, install_telugu_model

    audio_prefs = get_audio_preferences()
    pref_r2_left, pref_r2_right = st.columns([1.15, 1.0], gap="medium")

    with pref_r2_left:
        with st.container(border=False, key="panel_settings_audio"):
            st.markdown(f"""
            <div class="vo-set-section-head">
                <div>
                    <div class="vo-set-section-title">{escape_html(str(t('audio_prefs_hdr')))}</div>
                    <div class="vo-set-section-desc">{escape_html(str(t('audio_prefs_desc')))}</div>
                </div>
                <span class="vo-set-section-badge teal">{'Muted' if audio_prefs['muted'] else 'Audio Ready'}</span>
            </div>
            """, unsafe_allow_html=True)

            a_col1, a_col2, a_col3 = st.columns(3)
            with a_col1:
                snd_on = st.checkbox(t("audio_sound_enable"), value=audio_prefs["sound_enabled"], key="set_audio_sound_chk")
            with a_col2:
                voc_on = st.checkbox(t("audio_voice_enable"), value=audio_prefs["voice_enabled"], key="set_audio_voice_chk")
            with a_col3:
                mut_on = st.checkbox(t("audio_temp_mute"), value=audio_prefs["muted"], key="set_audio_mute_chk")

            vol_val = st.slider(
                t("audio_volume_lbl"),
                min_value=0.1,
                max_value=1.0,
                value=float(audio_prefs["volume"]),
                step=0.05,
                key="set_audio_vol_slider",
            )

            ab1, ab2 = st.columns(2)
            with ab1:
                if st.button(t("audio_test_critical_btn"), key="btn_test_audio_sound", width="stretch"):
                    st.session_state["_audio_user_unlocked"] = True
                    st.session_state["_audio_pending_action"] = "test_sound_critical"
                    st.rerun()
            with ab2:
                if st.button(t("audio_test_warning_btn"), key="btn_test_audio_warning", width="stretch"):
                    st.session_state["_audio_user_unlocked"] = True
                    st.session_state["_audio_pending_action"] = "test_sound_warning"
                    st.rerun()

            ab3, ab4 = st.columns(2)
            with ab3:
                if st.button(t("audio_test_voice_btn"), key="btn_test_audio_voice", width="stretch"):
                    st.session_state["_audio_user_unlocked"] = True
                    st.session_state["_audio_pending_action"] = "test_voice"
                    st.rerun()
            with ab4:
                if st.button(t("audio_save_btn"), type="primary", key="btn_save_audio_prefs", width="stretch"):
                    save_audio_preferences(snd_on, voc_on, mut_on, vol_val)
                    st.session_state["_audio_saved_notice"] = True
                    st.rerun()

            if st.session_state.pop("_audio_saved_notice", None):
                st.success(t("audio_saved_ok"))
            st.html("<div id='vo-voice-status-banner' role='status' aria-live='polite' style='margin-top:0.3rem; font-size:0.78rem;'></div>")

            if get_current_language() == "te":
                te_tts = get_telugu_tts_status()
                if not te_tts["available"]:
                    if st.button(t("audio_install_te_btn"), key="btn_install_telugu_tts", width="stretch"):
                        with st.spinner(t("audio_installing_model")):
                            res_tts = install_telugu_model()
                        if res_tts["available"]:
                            st.success(t("audio_te_local_ready", model=res_tts["model_name"]))
                            st.rerun()
                        else:
                            st.error(res_tts.get("last_error") or t("audio_install_failed"))

    with pref_r2_right:
        with st.container(border=False, key="panel_settings_alert_test"):
            st.markdown(f"""
            <div class="vo-set-section-head">
                <div>
                    <div class="vo-set-section-title">{escape_html(str(t('test_panel_hdr')))}</div>
                    <div class="vo-set-section-desc">{escape_html(str(t('test_panel_desc')))}</div>
                </div>
                <span class="vo-set-section-badge blue">Diagnostics</span>
            </div>
            """, unsafe_allow_html=True)

            lang_opts = [("en", "English"), ("te", "తెలుగు"), ("hi", "हिन्दी")]
            tp_c1, tp_c2 = st.columns([1.15, 1.85], vertical_alignment="center")
            with tp_c1:
                test_lang = st.selectbox(
                    t("test_panel_lang_lbl"),
                    options=[x[0] for x in lang_opts],
                    format_func=lambda c: dict(lang_opts).get(c, c),
                    key="test_panel_lang_sel",
                )
            with tp_c2:
                exp_loc = get_speech_locale(test_lang)
                te_ready = get_telugu_tts_status()["available"]
                if test_lang == "te":
                    exp_prov = f"{t('audio_diag_native_provider')} (Edge) / {t('audio_diag_local_provider')} (Chrome: {'READY' if te_ready else 'NOT INSTALLED'})"
                else:
                    exp_prov = f"{t('audio_diag_native_provider')} ({exp_loc})"
                st.caption(f"**{t('test_panel_provider_lbl')}:** `{exp_loc}` — {exp_prov}")

            tb1, tb2 = st.columns(2)
            with tb1:
                if st.button(t("test_panel_trigger_warn"), key="btn_trigger_test_warn", width="stretch"):
                    seq = int(st.session_state.get("_vo_test_seq", 0)) + 1
                    st.session_state["_vo_test_seq"] = seq
                    ev_dict = build_test_alert_event("WARNING", test_lang, seq=seq)
                    st.session_state.setdefault("_vo_test_alerts", []).insert(0, ev_dict)
                    st.session_state["_audio_user_unlocked"] = True
                    st.session_state["_vo_last_test_notice"] = ("WARNING", test_lang, ev_dict["alert_id"])
                    st.rerun()
            with tb2:
                if st.button(t("test_panel_trigger_crit"), key="btn_trigger_test_crit", type="primary", width="stretch"):
                    seq = int(st.session_state.get("_vo_test_seq", 0)) + 1
                    st.session_state["_vo_test_seq"] = seq
                    ev_dict = build_test_alert_event("CRITICAL", test_lang, seq=seq)
                    st.session_state.setdefault("_vo_test_alerts", []).insert(0, ev_dict)
                    st.session_state["_audio_user_unlocked"] = True
                    st.session_state["_vo_last_test_notice"] = ("CRITICAL", test_lang, ev_dict["alert_id"])
                    st.rerun()

            tb3, tb4 = st.columns(2)
            with tb3:
                if st.button(t("test_panel_stop_btn"), key="btn_stop_test_audio", width="stretch"):
                    st.session_state["_audio_pending_action"] = "stop_all_audio"
                    st.rerun()
            with tb4:
                if st.button(t("test_panel_clear_btn"), key="btn_clear_test_alerts", width="stretch"):
                    st.session_state["_vo_test_alerts"] = []
                    st.session_state["_vo_test_cleared_notice"] = True
                    st.rerun()

            if st.session_state.pop("_vo_test_cleared_notice", None):
                st.success(t("test_panel_cleared_ok"))
            last_notice = st.session_state.pop("_vo_last_test_notice", None)
            if last_notice:
                l_sev, l_lang, l_id = last_notice
                st.info(f"{t('test_panel_triggered', severity=l_sev, lang=l_lang)} (`{l_id}`)")
            st.html("<div id='vo-test-pipeline-status' role='status' aria-live='polite' style='margin-top:0.3rem;'></div>")

    # ── Enterprise Segmented Administration Tabs ──
    tab_users, tab_add, tab_audit, tab_fhir = st.tabs([
        t("set_tab_users", count=len(users_list)),
        t("set_tab_add"),
        t("set_tab_audit"),
        t("set_tab_fhir"),
    ])

    # =========================================================================
    # TAB 1: EXISTING SYSTEM ACCESSORS (Aligned Left Box & Right Stacked Boxes)
    # =========================================================================
    with tab_users:
        if not users_list:
            st.info(t("set_no_users"))
        else:
            dir_col, acct_col = st.columns([1.15, 1.0], gap="medium")

            with dir_col:
                with st.container(border=False, key="panel_settings_directory"):
                    st.markdown("""
                    <div class="vo-set-section-head">
                        <div>
                            <div class="vo-set-section-title">Registered Accessors &amp; Active Privileges</div>
                            <div class="vo-set-section-desc">Authoritative hospital personnel directory stored in the database.</div>
                        </div>
                        <span class="vo-set-section-badge blue">Directory</span>
                    </div>
                    """, unsafe_allow_html=True)

                    flt_c1, flt_c2, flt_c3, flt_c4 = st.columns([2.1, 1.3, 1.2, 0.85], vertical_alignment="center")
                    with flt_c1:
                        dir_search = st.text_input(
                            "Search accessors",
                            placeholder="Search username, name, dept...",
                            key="set_dir_search",
                            label_visibility="collapsed",
                        )
                    with flt_c2:
                        dir_role = st.selectbox(
                            "Role filter",
                            [
                                "All Roles",
                                ROLE_ADMIN,
                                ROLE_ADMISSION_OFFICER,
                                ROLE_DOCTOR,
                                ROLE_NURSE,
                                ROLE_OPERATIONS_MANAGER,
                            ],
                            key="set_dir_role",
                            label_visibility="collapsed",
                        )
                    with flt_c3:
                        dir_status = st.selectbox(
                            "Status filter",
                            ["All Statuses", "Active", "Deactivated"],
                            key="set_dir_status",
                            label_visibility="collapsed",
                        )
                    with flt_c4:
                        st.button(
                            "Clear",
                            key="btn_clear_dir_filters",
                            on_click=_clear_directory_filters,
                            width="stretch",
                        )

                    search_q = (dir_search or "").strip().lower()
                    filtered_users = []
                    for u in users_list:
                        u_active = bool(u.get("is_active", 1))
                        if dir_role != "All Roles" and u.get("role") != dir_role:
                            continue
                        if dir_status == "Active" and not u_active:
                            continue
                        if dir_status == "Deactivated" and u_active:
                            continue
                        if search_q:
                            haystack = f"{u.get('username', '')} {u.get('full_name', '')} {u.get('department', '')}".lower()
                            if search_q not in haystack:
                                continue
                        filtered_users.append(u)

                    filt_active = sum(1 for u in filtered_users if u.get("is_active", 1))
                    filt_inactive = len(filtered_users) - filt_active
                    st.markdown(
                        f'<div class="vo-set-pill-row">'
                        f'<span class="vo-set-pill blue">Showing {len(filtered_users)} of {len(users_list)} accessors</span>'
                        f'<span class="vo-set-pill teal">Active: {filt_active}</span>'
                        f'<span class="vo-set-pill {"amber" if filt_inactive else ""}">Deactivated: {filt_inactive}</span>'
                        f'</div>',
                        unsafe_allow_html=True,
                    )

                    display_users = []
                    for u in filtered_users:
                        status_label = "Active" if u.get("is_active", 1) else "Deactivated"
                        display_users.append({
                            "ID": u.get("id"),
                            "Username": u.get("username"),
                            "Full Name": u.get("full_name"),
                            "Role": u.get("role"),
                            "Department": u.get("department", "Hospital"),
                            "Status": status_label,
                            "Last Login": u.get("last_login") or "Never"
                        })

                    if display_users:
                        df_users = pd.DataFrame(display_users)
                        st.dataframe(df_users, width="stretch", hide_index=True, height=540)
                    else:
                        st.info("No accessor accounts match the selected filters.")

            with acct_col:
                current_admin_user = (user.get("username") or "").strip().lower()
                user_options = {}
                for u in users_list:
                    uname = u["username"]
                    is_self_opt = " (You - Administrator)" if uname.lower() == current_admin_user else ""
                    user_options[f"{uname} — {u['full_name']} [{u['role']}]{is_self_opt}"] = uname

                with st.container(border=False, key="panel_settings_account"):
                    st.markdown("""
                    <div class="vo-set-section-head">
                        <div>
                            <div class="vo-set-section-title">Account &amp; Security Management</div>
                            <div class="vo-set-section-desc">Update titles, department, RBAC role, or account access status.</div>
                        </div>
                        <span class="vo-set-section-badge blue">RBAC Controls</span>
                    </div>
                    """, unsafe_allow_html=True)

                    selected_label = st.selectbox(
                        "Select Account to Manage or Update:",
                        list(user_options.keys()),
                        key="sb_manage_user"
                    )
                    selected_username = user_options[selected_label]
                    selected_obj = next((u for u in users_list if u["username"] == selected_username), None)

                    if selected_obj:
                        is_self = selected_username.lower() == current_admin_user
                        is_currently_active = bool(selected_obj.get("is_active", 1))
                        raw_name = str(selected_obj.get("full_name") or selected_username)
                        initials = "".join(part[0] for part in raw_name.split()[:2]).upper() or selected_username[:2].upper()
                        status_pill_cls = "active" if is_currently_active else "inactive"
                        status_text = "Active Access" if is_currently_active else "Suspended"
                        self_badge = '<span class="vo-set-pill blue">Current Session</span>' if is_self else ""

                        st.markdown(f"""
                        <div class="vo-set-user-banner">
                            <div class="vo-set-user-id">
                                <span class="vo-set-avatar">{escape_html(initials)}</span>
                                <div>
                                    <div style="font-size: 0.92rem; font-weight: 700; color: #10234B;">{escape_html(raw_name)}</div>
                                    <div style="font-size: 0.74rem; color: #475569;">@{escape_html(selected_username)} &bull; {escape_html(selected_obj.get('department') or 'General Hospital')}</div>
                                </div>
                            </div>
                            <div style="display:flex; align-items:center; gap:0.4rem; flex-wrap:wrap;">
                                {self_badge}
                                <span class="vo-set-status-pill {status_pill_cls}">{status_text}</span>
                            </div>
                        </div>
                        """, unsafe_allow_html=True)

                        edit_name = st.text_input(
                            "Full Name & Title",
                            value=selected_obj.get("full_name", ""),
                            key=f"edit_name_{selected_username}"
                        )
                        ed1, ed2 = st.columns([1.25, 1.0])
                        with ed1:
                            edit_dept = st.text_input(
                                "Hospital Department / Unit",
                                value=selected_obj.get("department", "Hospital Administration"),
                                key=f"edit_dept_{selected_username}"
                            )
                        with ed2:
                            role_choices = [
                                ROLE_ADMIN,
                                ROLE_ADMISSION_OFFICER,
                                ROLE_DOCTOR,
                                ROLE_NURSE,
                                ROLE_OPERATIONS_MANAGER,
                            ]
                            cur_role_val = selected_obj.get("role", ROLE_ADMISSION_OFFICER)
                            cur_role_idx = role_choices.index(cur_role_val) if cur_role_val in role_choices else 1
                            edit_role = st.selectbox(
                                "System Role",
                                role_choices,
                                index=cur_role_idx,
                                key=f"edit_role_{selected_username}"
                            )

                        btn_c1, btn_c2, btn_c3 = st.columns([1.45, 1.1, 1.05])
                        with btn_c1:
                            if st.button(t("set_save_profile"), type="secondary", width="stretch", key=f"btn_save_profile_{selected_username}"):
                                try:
                                    update_user_profile(
                                        selected_username,
                                        full_name=edit_name.strip(),
                                        department=edit_dept.strip(),
                                        role=edit_role,
                                        actor_user=user
                                    )
                                    st.success(f"Profile for '{selected_username}' successfully updated!")
                                    st.rerun()
                                except Exception as ex_p:
                                    st.error(format_safe_ui_error(ex_p))

                        with btn_c2:
                            btn_label = "Deactivate" if is_currently_active else "Activate"
                            if st.button(btn_label, width="stretch", key=f"btn_toggle_user_status_{selected_username}"):
                                try:
                                    toggle_user_status(selected_username, not is_currently_active, actor_user=user)
                                    st.success(f"Accessor '{selected_username}' status updated!")
                                    st.rerun()
                                except Exception as ex_t:
                                    st.error(format_safe_ui_error(ex_t))

                        with btn_c3:
                            if st.button(t("set_del_account"), width="stretch", type="secondary", key=f"btn_del_user_{selected_username}"):
                                try:
                                    delete_user(selected_username, actor_user=user)
                                    st.success(f"Accessor account '{selected_username}' permanently removed.")
                                    st.rerun()
                                except Exception as ex_d:
                                    st.error(format_safe_ui_error(ex_d))

                if selected_obj:
                    pw_header = "Change Administrator Password" if is_self else f"Change Password for @{selected_username}"
                    pw_desc = (
                        "Update your administrator password. Takes effect immediately for future sign-ins."
                        if is_self else
                        f"Reset password for {selected_obj.get('full_name')}. Hashes are never exposed."
                    )
                    with st.container(border=False, key="panel_settings_password"):
                        st.markdown(f"""
                        <div class="vo-set-section-head">
                            <div>
                                <div class="vo-set-section-title">{escape_html(pw_header)}</div>
                                <div class="vo-set-section-desc">{escape_html(pw_desc)}</div>
                            </div>
                            <span class="vo-set-section-badge teal">PBKDF2-SHA256</span>
                        </div>
                        """, unsafe_allow_html=True)

                        show_pw_plain = st.checkbox(
                            "Show password characters",
                            value=False,
                            key=f"chk_show_pw_{selected_username}",
                        )
                        pw_input_type = "default" if show_pw_plain else "password"

                        pw_col1, pw_col2 = st.columns(2)
                        with pw_col1:
                            new_pw_input = st.text_input(
                                "New Password",
                                type=pw_input_type,
                                placeholder="Min 8 chars & symbol",
                                key=f"input_new_pw_{selected_username}"
                            )
                        with pw_col2:
                            confirm_pw_input = st.text_input(
                                "Confirm New Password",
                                type=pw_input_type,
                                placeholder="Re-enter password",
                                key=f"input_confirm_pw_{selected_username}"
                            )

                        _render_password_checklist(new_pw_input or "", confirm_pw_input or "")

                        if st.button(t("set_set_pw"), width="stretch", type="primary", key=f"btn_update_pw_{selected_username}"):
                            if not new_pw_input:
                                st.error(t("set_pw_req"))
                            elif new_pw_input.strip() != confirm_pw_input.strip():
                                st.error(t("set_pw_mismatch"))
                            else:
                                valid, msg = validate_password_complexity(new_pw_input.strip())
                                if not valid:
                                    st.error(f"❌ {msg}")
                                else:
                                    try:
                                        update_user_password(selected_username, new_pw_input.strip(), actor_user=user)
                                        success_msg = "Your administrator password has been updated!" if is_self else f"Password for '{selected_username}' has been updated!"
                                        st.success(success_msg)
                                        st.rerun()
                                    except Exception as e_pw:
                                        st.error(format_safe_ui_error(e_pw))

    # =========================================================================
    # TAB 2: PROVISION NEW ACCESSOR ACCOUNT
    # =========================================================================
    with tab_add:
        col_form, col_info = st.columns([1.15, 1.0], gap="medium")

        with col_form:
            with st.container(border=False, key="panel_settings_provision_form"):
                st.markdown("""
                <div class="vo-set-section-head">
                    <div>
                        <div class="vo-set-section-title">Provision New Hospital Accessor</div>
                        <div class="vo-set-section-desc">Create an authenticated staff account with explicit RBAC scope.</div>
                    </div>
                    <span class="vo-set-section-badge blue">Onboarding</span>
                </div>
                """, unsafe_allow_html=True)

                f1, f2 = st.columns(2)
                with f1:
                    new_username = st.text_input("Username / Employee ID *", placeholder="e.g. dr_verma or admit_officer_3", key="new_u_username")
                with f2:
                    new_fullname = st.text_input("Full Name *", placeholder="e.g. Dr. Kavita Verma", key="new_u_fullname")

                f3, f4 = st.columns(2)
                with f3:
                    _role_labels = {
                        ROLE_ADMISSION_OFFICER: "Admission Officer (Admission Scoped)",
                        ROLE_DOCTOR: "Doctor (Clinical & Forecast Scoped)",
                        ROLE_NURSE: "Nurse (Roster & Ward Scoped)",
                        ROLE_OPERATIONS_MANAGER: "Hospital Operations Manager (Analytics & What-If)",
                        ROLE_ADMIN: "Admin (Full Command Center)",
                    }
                    new_role = st.selectbox(
                        "Assigned Role *",
                        [
                            ROLE_ADMISSION_OFFICER,
                            ROLE_DOCTOR,
                            ROLE_NURSE,
                            ROLE_OPERATIONS_MANAGER,
                            ROLE_ADMIN,
                        ],
                        format_func=lambda x: _role_labels.get(x, x),
                        key="new_u_role"
                    )
                with f4:
                    new_dept = st.selectbox(
                        "Clinical Department",
                        [
                            "Central Admissions & Triage",
                            "Hospital Administration",
                            "Emergency Medicine",
                            "Internal Medicine",
                            "Critical Care / ICU",
                            "Surgical Services",
                            "Pediatrics",
                            "Obstetrics & Gynecology",
                            "Orthopedics"
                        ],
                        key="new_u_dept"
                    )

                show_new_pw = st.checkbox("Reveal temporary password", value=False, key="chk_show_new_u_pw")
                new_pw_type = "default" if show_new_pw else "password"
                p1, p2 = st.columns(2)
                with p1:
                    new_pw = st.text_input("Temporary Password *", type=new_pw_type, placeholder="Min 8 characters", key="new_u_pw")
                with p2:
                    new_pw_conf = st.text_input("Confirm Temporary Password *", type=new_pw_type, placeholder="Re-enter password", key="new_u_pw_conf")

                _render_password_checklist(new_pw or "", new_pw_conf or "")
                force_mcp = st.checkbox(t("set_req_pw_first"), value=True, key="new_u_force_mcp")

                st.markdown("<div style='height: 0.35rem;'></div>", unsafe_allow_html=True)
                if st.button(t("set_provision_btn"), type="primary", width="stretch", key="btn_submit_new_user"):
                    if not new_username.strip():
                        st.error(t("set_user_req"))
                    elif not new_fullname.strip():
                        st.error(t("set_name_req"))
                    elif not new_pw:
                        st.error(t("set_pw_req"))
                    elif new_pw != new_pw_conf:
                        st.error(t("set_pw_mismatch"))
                    else:
                        valid, val_msg = validate_password_complexity(new_pw.strip())
                        if not valid:
                            st.error(f"❌ {val_msg}")
                        else:
                            try:
                                created = create_new_user(
                                    username=new_username,
                                    password=new_pw,
                                    role=new_role,
                                    full_name=new_fullname,
                                    department=new_dept,
                                    actor_user=user,
                                    must_change_password=force_mcp
                                )
                                st.success(f"✅ Accessor account successfully provisioned for **{created['full_name']}** (`{created['username']}`) with role **{created['role']}**!")
                                st.toast(f"Account '{created['username']}' provisioned successfully!")
                                st.rerun()
                            except Exception as ex:
                                st.error(f"❌ Failed to provision account: {format_safe_ui_error(ex)}")

        with col_info:
            with st.container(border=False, key="panel_settings_provision_scope"):
                st.markdown("""
                <div class="vo-set-section-head">
                    <div>
                        <div class="vo-set-section-title">Role-Based Permission Scope</div>
                        <div class="vo-set-section-desc">Least-privilege access boundaries enforced across all modules.</div>
                    </div>
                    <span class="vo-set-section-badge teal">RBAC Matrix</span>
                </div>
                <div style="background: #F4F7FF; border-radius: 10px; border: 1px solid rgba(23,105,255,0.14); padding: 0.85rem; font-size: 0.79rem; color: #334155; line-height: 1.6;">
                    <b style="color: #1769FF;">ADMIN Capabilities:</b>
                    <ul style="margin: 0.25rem 0 0.65rem 1.05rem; padding: 0;">
                        <li>Full Hospital Command Center Dashboard &amp; Operational KPIs</li>
                        <li>AI Dashboard Summarizer &amp; Follow-up Q&amp;A Assistant</li>
                        <li>ML Emergency Patient Demand Forecasting</li>
                        <li>Linear Programming Resource Allocation Optimizer</li>
                        <li>What-if Scenario Disaster Simulator</li>
                        <li>Clinical Decision Audit Logging &amp; Historical Records</li>
                        <li>System Settings &amp; User Access Management</li>
                    </ul>
                    <b style="color: #059669;">ADMISSION_OFFICER Capabilities:</b>
                    <ul style="margin: 0.25rem 0 0.55rem 1.05rem; padding: 0;">
                        <li>Admission &amp; Bed Allocation Workspace</li>
                        <li>Patient Clinical Intake, Transfer &amp; Discharge</li>
                        <li>Real-Time Departmental Bed Availability Matrix</li>
                    </ul>
                    <b style="color: #0284C7;">DOCTOR · NURSE · HOSPITAL_OPERATIONS_MANAGER:</b>
                    <ul style="margin: 0.25rem 0 0 1.05rem; padding: 0;">
                        <li><b>Doctor:</b> Masked admission status, ward beds, forecasts &amp; surge alerts</li>
                        <li><b>Nurse:</b> Personal 7-day duty roster, ward bed status &amp; masked unit census</li>
                        <li><b>Operations Manager:</b> Aggregated hospital analytics, forecasts &amp; CP-SAT What-If</li>
                    </ul>
                </div>
                """, unsafe_allow_html=True)

    # =========================================================================
    # TAB 3: SECURITY & AUDIT TRAIL
    # =========================================================================
    with tab_audit:
        with st.container(border=False, key="panel_settings_audit_verify"):
            st.markdown("""
            <div class="vo-set-section-head">
                <div>
                    <div class="vo-set-section-title">Audit Log Integrity Verification (SQLite Hash Chain)</div>
                    <div class="vo-set-section-desc">Read-only cryptographic SHA-256 verification of the local SQLite <code>audit_logs</code> hash chain.</div>
                </div>
                <span class="vo-set-section-badge teal">SHA-256 Verified</span>
            </div>
            """, unsafe_allow_html=True)

            if has_permission(user, "audit.view"):
                st.info(
                    "Scope Notice: Integrity checks verify the local **SQLite** `audit_logs` hash chain only. "
                    "PostgreSQL audit log verification is currently unavailable."
                )

                if st.button("Verify Audit Log Integrity", key="btn_verify_audit_integrity", type="secondary"):
                    try:
                        st.session_state["audit_integrity_result"] = verify_audit_integrity(actor_user=user)
                    except Exception as exc_int:
                        st.error(format_safe_ui_error(exc_int, fallback="Unable to verify audit log integrity safely."))

                integrity_res = st.session_state.get("audit_integrity_result")
                if isinstance(integrity_res, dict):
                    if integrity_res.get("valid"):
                        st.success(f"✅ {integrity_res.get('summary')}")
                    else:
                        st.error(f"❌ {integrity_res.get('first_failure') or 'Audit log integrity verification failed.'}")

                    ic1, ic2, ic3, ic4 = st.columns(4)
                    with ic1:
                        st.metric("Integrity Status", integrity_res.get("status", "UNKNOWN"))
                    with ic2:
                        st.metric(
                            "Total Records Checked",
                            f"{integrity_res.get('total_records', 0)} ({integrity_res.get('chained_records', 0)} chained)",
                        )
                    with ic3:
                        st.metric("Hash Chain Valid", "Yes" if integrity_res.get("valid") else "No")
                    with ic4:
                        st.metric("Database Checked", integrity_res.get("database_checked", "SQLite (local audit_logs)"))

                    st.caption(
                        f"Verification Timestamp: `{integrity_res.get('verified_at', '-')}` | "
                        f"PostgreSQL Verified: `No (unavailable — SQLite-only check)`"
                    )
            else:
                st.error("⛔ Access Denied: Administrator privileges required to inspect or verify audit logs.")

        with st.container(border=False, key="panel_settings_audit_timeline"):
            aud_h1, aud_h2 = st.columns([3.4, 1.0], vertical_alignment="center")
            with aud_h1:
                st.markdown("""
                <div style="margin-bottom:0.3rem;">
                    <div class="vo-set-section-title">Security &amp; RBAC Activity Timeline</div>
                    <div class="vo-set-section-desc">Tamper-resistant audit stream tracking authentication attempts, account creation, and role updates.</div>
                </div>
                """, unsafe_allow_html=True)
            with aud_h2:
                view_all_audit = bool(st.session_state.get("audit_view_all", False))
                if st.button("Show Compact (10)" if view_all_audit else "View All Events", key="btn_audit_view_all", width="stretch"):
                    st.session_state["audit_view_all"] = not view_all_audit
                    st.rerun()

            logs_raw = get_recent_audit_logs(limit=250, actor_user=user)
            if not logs_raw:
                st.info(t("set_no_audit"))
            else:
                all_actors = ["All Users"] + sorted({str(e.get("actor_username") or "") for e in logs_raw if e.get("actor_username")})
                all_actions = ["All Actions"] + sorted({str(e.get("action") or "") for e in logs_raw if e.get("action")})

                tl_f1, tl_f2, tl_f3, tl_f4 = st.columns([1.3, 1.4, 1.1, 1.1])
                with tl_f1:
                    audit_actor = st.selectbox("Filter User", all_actors, key="set_audit_actor")
                with tl_f2:
                    audit_action = st.selectbox("Filter Action", all_actions, key="set_audit_action")
                with tl_f3:
                    audit_date_from = st.text_input("From Date (YYYY-MM-DD)", value="", placeholder="YYYY-MM-DD", key="set_audit_date_from")
                with tl_f4:
                    audit_date_to = st.text_input("To Date (YYYY-MM-DD)", value="", placeholder="YYYY-MM-DD", key="set_audit_date_to")

                tl_c1, tl_c2, tl_c3 = st.columns([2.2, 1.4, 1.2])
                with tl_c1:
                    audit_search = st.text_input(
                        "Search audit events",
                        placeholder="Filter timeline by actor, action, or target...",
                        key="set_audit_search",
                        label_visibility="collapsed",
                    )
                with tl_c2:
                    audit_outcome = st.selectbox(
                        "Outcome filter",
                        ["All Outcomes", "Success Only", "Alerts / Failures"],
                        key="set_audit_outcome",
                        label_visibility="collapsed",
                    )
                with tl_c3:
                    audit_view_mode = st.selectbox(
                        "Display format",
                        ["Activity Timeline", "Tabular Log"],
                        key="set_audit_view_mode",
                        label_visibility="collapsed",
                    )

                status_param = "SUCCESS" if audit_outcome == "Success Only" else ("DENIED" if False else None)
                logs = get_recent_audit_logs(
                    limit=250,
                    actor_user=user,
                    actor_filter=None if audit_actor == "All Users" else audit_actor,
                    action_filter=None if audit_action == "All Actions" else audit_action,
                    status_filter=status_param,
                    date_from=audit_date_from.strip() or None,
                    date_to=audit_date_to.strip() or None,
                )

                aq = (audit_search or "").strip().lower()
                filtered_logs = []
                for entry in logs:
                    status_u = str(entry.get("status") or "SUCCESS").upper()
                    if audit_outcome == "Success Only" and status_u != "SUCCESS":
                        continue
                    if audit_outcome == "Alerts / Failures" and status_u == "SUCCESS":
                        continue
                    if aq:
                        blob = f"{entry.get('actor_username', '')} {entry.get('action', '')} {entry.get('target_id', '')} {entry.get('details', '')}".lower()
                        if aq not in blob:
                            continue
                    filtered_logs.append(entry)

                ok_count = sum(1 for e in filtered_logs if str(e.get("status") or "SUCCESS").upper() == "SUCCESS")
                fail_count = len(filtered_logs) - ok_count
                st.markdown(
                    f'<div class="vo-set-pill-row">'
                    f'<span class="vo-set-pill blue">Events Recorded: {len(filtered_logs)}</span>'
                    f'<span class="vo-set-pill teal">Verified / Success: {ok_count}</span>'
                    f'<span class="vo-set-pill {"danger" if fail_count else ""}">Alerts / Failures: {fail_count}</span>'
                    f'</div>',
                    unsafe_allow_html=True,
                )

                if not filtered_logs:
                    st.info("No audit events match the active filter criteria.")
                elif audit_view_mode == "Activity Timeline":
                    limit_shown = 100 if st.session_state.get("audit_view_all", False) else 10
                    _render_audit_timeline(filtered_logs, max_items=limit_shown)
                else:
                    log_rows = []
                    for l in filtered_logs:
                        log_rows.append({
                            "Timestamp": l.get("timestamp"),
                            "Actor": l.get("actor_username"),
                            "Role": l.get("actor_role"),
                            "Action": l.get("action"),
                            "Target ID": l.get("target_id") or "-",
                            "Target Type": l.get("target_type") or "-",
                            "Outcome": "SUCCESS" if l.get("status") == "SUCCESS" else str(l.get("status")),
                            "Details": l.get("details") or ""
                        })
                    df_logs = pd.DataFrame(log_rows)
                    st.dataframe(df_logs, width="stretch", hide_index=True)

    # =========================================================================
    # TAB 4: HL7 FHIR R4 EXCHANGE & SYNC QUEUE
    # =========================================================================
    with tab_fhir:
        from ui.views.fhir_settings_panel import render_fhir_settings_tab

        render_fhir_settings_tab(user)

    render_footer()
