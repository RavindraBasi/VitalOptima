"""
VitalOptima Live Alert Demonstration View (R5)

Isolated operational scenario simulator that demonstrates VitalOptima's
existing alert classification, visual alert rendering, and automatic
multilingual voice notification pipeline without modifying production data.
"""
from __future__ import annotations

from copy import deepcopy
from typing import Any, Dict, List

import pandas as pd
import streamlit as st

from config import HOSPITAL_NAME, get_system_timestamp
from localization import t
from services.alert_audio import get_audio_preferences
from services.alert_classifier import SEVERITY_CRITICAL, SEVERITY_WARNING
from services.alert_manager import localize_alert
from ui.alert_center import SEVERITY_STYLE
from services.live_alert_demo_service import (
    DEFAULT_DEMO_SCENARIO,
    DEMO_DEPARTMENTS,
    DEMO_PRESETS,
    evaluate_demo_scenario,
)
from ui.components import get_user_display_context, render_footer, render_top_nav


def _init_demo_session_state() -> None:
    if "_vo_demo_inputs" not in st.session_state:
        st.session_state["_vo_demo_inputs"] = deepcopy(DEFAULT_DEMO_SCENARIO)
    if "_vo_demo_prev_scenario" not in st.session_state:
        st.session_state["_vo_demo_prev_scenario"] = None
    if "_vo_demo_active_fps" not in st.session_state:
        st.session_state["_vo_demo_active_fps"] = set()
    if "_vo_demo_alerts" not in st.session_state:
        st.session_state["_vo_demo_alerts"] = []
    if "_vo_demo_history" not in st.session_state:
        st.session_state["_vo_demo_history"] = []
    if "_vo_demo_last_eval" not in st.session_state:
        st.session_state["_vo_demo_last_eval"] = None
    if "_vo_demo_seq" not in st.session_state:
        st.session_state["_vo_demo_seq"] = 0
    if "_vo_demo_active_preset" not in st.session_state:
        st.session_state["_vo_demo_active_preset"] = "normal"
    inp = st.session_state["_vo_demo_inputs"]
    defaults_map = {
        "demo_inp_dept": inp.get("department", "ICU") if inp.get("department") in DEMO_DEPARTMENTS else "ICU",
        "demo_inp_total_beds": int(inp.get("total_beds", 30)),
        "demo_inp_occupied_beds": int(inp.get("occupied_beds", 21)),
        "demo_inp_req_nurses": int(inp.get("required_nurses", 12)),
        "demo_inp_avail_nurses": int(inp.get("available_nurses", 12)),
        "demo_inp_base_arrivals": float(inp.get("baseline_arrivals", 20.0)),
        "demo_inp_proj_arrivals": float(inp.get("projected_arrivals", 21.0)),
        "demo_inp_item_name": str(inp.get("critical_item_name", "N95 Respirators")),
        "demo_inp_closing_stock": int(inp.get("closing_stock", 120)),
        "demo_inp_reorder_level": int(inp.get("reorder_level", 40)),
    }
    for k, v in defaults_map.items():
        if k not in st.session_state:
            st.session_state[k] = v


def _apply_preset_to_inputs(preset_key: str) -> None:
    """Populates scenario input controls ONLY; never creates alerts directly."""
    preset = DEMO_PRESETS.get(preset_key)
    if not preset:
        return
    vals = deepcopy(preset["values"])
    st.session_state["_vo_demo_inputs"] = vals
    st.session_state["_vo_demo_active_preset"] = preset_key
    st.session_state["demo_inp_dept"] = vals["department"]
    st.session_state["demo_inp_total_beds"] = int(vals["total_beds"])
    st.session_state["demo_inp_occupied_beds"] = int(vals["occupied_beds"])
    st.session_state["demo_inp_req_nurses"] = int(vals["required_nurses"])
    st.session_state["demo_inp_avail_nurses"] = int(vals["available_nurses"])
    st.session_state["demo_inp_base_arrivals"] = float(vals["baseline_arrivals"])
    st.session_state["demo_inp_proj_arrivals"] = float(vals["projected_arrivals"])
    st.session_state["demo_inp_item_name"] = str(vals["critical_item_name"])
    st.session_state["demo_inp_closing_stock"] = int(vals["closing_stock"])
    st.session_state["demo_inp_reorder_level"] = int(vals["reorder_level"])


def _reset_demo_session() -> None:
    """Resets only isolated demonstration state; never touches production DB."""
    st.session_state["_vo_demo_prev_scenario"] = None
    st.session_state["_vo_demo_active_fps"] = set()
    st.session_state["_vo_demo_alerts"] = []
    st.session_state["_vo_demo_history"] = []
    st.session_state["_vo_demo_last_eval"] = None
    st.session_state["_vo_demo_seq"] = 0
    _apply_preset_to_inputs("normal")


def show_live_alert_demo() -> None:
    _init_demo_session_state()

    u_initials, u_name = get_user_display_context()
    render_top_nav(
        hospital_name=HOSPITAL_NAME,
        time_str=get_system_timestamp(),
        user_initials=u_initials,
        user_name=u_name,
        timezone_label="IST",
    )

    prefs = get_audio_preferences()
    unlocked = bool(st.session_state.get("_audio_user_unlocked", False))

    # --- DEMO MODE Banner & Header ---
    st.html(
        f"<div role='region' aria-label='{t('demo_page_title')}' style='background:linear-gradient(135deg,#FFF7ED 0%,#FEF3C7 100%);"
        f"border:1.5px solid #F59E0B;border-left:6px solid #D97706;border-radius:12px;padding:0.9rem 1.1rem;margin-bottom:0.9rem;'>"
        f"<div style='display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:0.5rem;'>"
        f"<span style='background:#B45309;color:#FFFFFF;font-size:0.72rem;font-weight:800;letter-spacing:0.04em;padding:0.2rem 0.6rem;border-radius:6px;'>🧪 {t('demo_mode_badge')}</span>"
        f"</div>"
        f"<h2 style='margin:0.45rem 0 0.25rem 0;color:#0F172A;font-size:1.35rem;font-weight:800;'>{t('demo_page_title')}</h2>"
        f"<p style='margin:0 0 0.35rem 0;color:#334155;font-size:0.88rem;line-height:1.45;'>{t('demo_page_subtitle')}</p>"
        f"<p style='margin:0;color:#78350F;font-size:0.78rem;font-weight:600;'>🔒 {t('demo_isolation_note')}</p>"
        f"</div>"
    )

    # --- A. Demonstration Status & One-Time Audio Activation ---
    if prefs["muted"]:
        voice_status_text = t("demo_voice_muted")
        voice_bg, voice_fg = "#F1F5F9", "#475569"
    elif not prefs["voice_enabled"]:
        voice_status_text = t("demo_voice_disabled")
        voice_bg, voice_fg = "#F1F5F9", "#475569"
    elif unlocked:
        voice_status_text = t("demo_voice_ready")
        voice_bg, voice_fg = "#ECFDF5", "#065F46"
    else:
        voice_status_text = t("demo_voice_waiting")
        voice_bg, voice_fg = "#EFF6FF", "#1E40AF"

    last_eval = st.session_state.get("_vo_demo_last_eval")
    active_preset_key = st.session_state.get("_vo_demo_active_preset", "normal")
    active_preset_lbl = t(DEMO_PRESETS.get(active_preset_key, DEMO_PRESETS["normal"])["label_key"])
    last_eval_time = last_eval["evaluated_at"] if last_eval else t("demo_status_never")

    with st.container(border=True):
        st.markdown(f"**{t('demo_status_hdr')}**")
        s1, s2, s3 = st.columns(3, gap="small")
        with s1:
            st.metric(t("demo_status_active_scenario"), active_preset_lbl)
        with s2:
            st.metric(t("demo_status_last_eval"), last_eval_time)
        with s3:
            st.html(
                f"<div role='status' aria-live='polite' style='background:{voice_bg};color:{voice_fg};"
                f"border-radius:8px;padding:0.55rem 0.75rem;font-size:0.8rem;font-weight:600;'>"
                f"<div style='font-size:0.7rem;text-transform:uppercase;opacity:0.85;margin-bottom:0.15rem;'>{t('demo_status_voice')}</div>"
                f"{voice_status_text}</div>"
            )

        if not unlocked and not prefs["muted"] and prefs["voice_enabled"]:
            if st.button(t("demo_enable_voice_btn"), key="btn_demo_enable_voice", type="secondary"):
                st.session_state["_audio_user_unlocked"] = True
                st.session_state["_audio_pending_action"] = "unlock_audio"
                st.rerun()

        st.html("<div id='vo-audio-strip-status' role='status' aria-live='polite'></div>")

    # --- B. Scenario Presets (Populate Controls Only) ---
    with st.container(border=True):
        st.markdown(f"**{t('demo_presets_hdr')}**")
        p_cols = st.columns(5, gap="small")
        for idx, (pkey, pdata) in enumerate(DEMO_PRESETS.items()):
            with p_cols[idx]:
                if st.button(t(pdata["label_key"]), key=f"btn_demo_preset_{pkey}", width="stretch"):
                    _apply_preset_to_inputs(pkey)
                    st.rerun()

    # --- C. Hospital Scenario Controls & Apply Scenario ---
    inp = st.session_state["_vo_demo_inputs"]
    with st.container(border=True):
        st.markdown(f"**{t('demo_controls_hdr')}**")
        c1, c2, c3 = st.columns(3, gap="medium")
        with c1:
            dept = st.selectbox(
                t("demo_lbl_dept"),
                options=DEMO_DEPARTMENTS,
                key="demo_inp_dept",
            )
            total_beds = st.number_input(t("demo_lbl_total_beds"), min_value=1, max_value=500, step=1, key="demo_inp_total_beds")
            occupied_beds = st.number_input(t("demo_lbl_occupied_beds"), min_value=0, max_value=500, step=1, key="demo_inp_occupied_beds")
        with c2:
            req_nurses = st.number_input(t("demo_lbl_req_nurses"), min_value=1, max_value=200, step=1, key="demo_inp_req_nurses")
            avail_nurses = st.number_input(t("demo_lbl_avail_nurses"), min_value=0, max_value=200, step=1, key="demo_inp_avail_nurses")
            base_arr = st.number_input(t("demo_lbl_base_arrivals"), min_value=1.0, max_value=200.0, step=1.0, key="demo_inp_base_arrivals")
        with c3:
            proj_arr = st.number_input(t("demo_lbl_proj_arrivals"), min_value=0.0, max_value=300.0, step=1.0, key="demo_inp_proj_arrivals")
            item_name = st.text_input(t("demo_lbl_item_name"), key="demo_inp_item_name")
            s_c1, s_c2 = st.columns(2, gap="small")
            with s_c1:
                closing_stock = st.number_input(t("demo_lbl_closing_stock"), min_value=0, max_value=10000, step=5, key="demo_inp_closing_stock")
            with s_c2:
                reorder_lvl = st.number_input(t("demo_lbl_reorder_level"), min_value=0, max_value=5000, step=5, key="demo_inp_reorder_level")

        act1, act2 = st.columns([2.2, 1.4], vertical_alignment="center", gap="small")
        with act1:
            apply_clicked = st.button(t("demo_apply_btn"), key="btn_demo_apply_scenario", type="primary", width="stretch")
        with act2:
            confirm_reset = st.checkbox(t("demo_reset_confirm"), key="demo_chk_confirm_reset")
            reset_clicked = st.button(t("demo_reset_btn"), key="btn_demo_reset", type="secondary", width="stretch", disabled=not confirm_reset)

        if reset_clicked and confirm_reset:
            _reset_demo_session()
            st.session_state["_vo_demo_reset_notice"] = True
            st.rerun()

        if st.session_state.pop("_vo_demo_reset_notice", None):
            st.success(t("demo_reset_done"))

        if apply_clicked:
            current_payload = {
                "department": dept,
                "total_beds": int(total_beds),
                "occupied_beds": int(occupied_beds),
                "required_nurses": int(req_nurses),
                "available_nurses": int(avail_nurses),
                "baseline_arrivals": float(base_arr),
                "projected_arrivals": float(proj_arr),
                "critical_item_id": inp.get("critical_item_id", "DEMO-MSK-N95"),
                "critical_item_name": item_name,
                "closing_stock": int(closing_stock),
                "reorder_level": int(reorder_lvl),
            }
            seq = int(st.session_state.get("_vo_demo_seq", 0)) + 1
            st.session_state["_vo_demo_seq"] = seq
            eval_res = evaluate_demo_scenario(
                scenario=current_payload,
                previous_scenario=st.session_state.get("_vo_demo_prev_scenario"),
                active_fingerprints=st.session_state.get("_vo_demo_active_fps"),
                seq=seq,
                scenario_name=active_preset_lbl,
            )
            if not eval_res["ok"]:
                st.error(t("demo_invalid_input", errors="; ".join(eval_res["errors"])))
            else:
                st.session_state["_vo_demo_inputs"] = deepcopy(eval_res["scenario"])
                st.session_state["_vo_demo_prev_scenario"] = deepcopy(eval_res["scenario"])
                st.session_state["_vo_demo_active_fps"] = set(eval_res["active_fingerprints"])
                st.session_state["_vo_demo_last_eval"] = eval_res
                st.session_state["_vo_demo_alerts"] = list(eval_res["evaluated_alerts"])

                if prefs["muted"] or not prefs["voice_enabled"]:
                    voice_hist_status = t("demo_notif_muted")
                else:
                    voice_hist_status = t("demo_notif_queued")

                for new_a in reversed(eval_res["new_alerts"]):
                    loc_t, loc_d, sev_l, _ = localize_alert(new_a)
                    st.session_state["_vo_demo_history"].insert(0, {
                        "alert_id": new_a["alert_id"],
                        "title": loc_t,
                        "severity": sev_l,
                        "raw_severity": new_a["severity"],
                        "department": new_a.get("resource", dept),
                        "description": loc_d,
                        "scenario": active_preset_lbl,
                        "timestamp": eval_res["evaluated_at"],
                        "voice_status": voice_hist_status,
                    })
                st.session_state["_audio_user_unlocked"] = True
                st.rerun()

    # --- D. Before & After Evaluation Results ---
    last_eval = st.session_state.get("_vo_demo_last_eval")
    if last_eval:
        with st.container(border=True):
            st.markdown(f"**{t('demo_results_hdr')}**")
            st.caption(
                t(
                    "demo_cause_line",
                    count=len(last_eval["evaluated_alerts"]),
                    new_count=len(last_eval["new_alerts"]),
                )
            )
            changes = last_eval.get("changes") or []
            if changes:
                st.markdown(f"**{t('demo_changes_hdr')}**")
                ch_cols = st.columns(min(4, len(changes)), gap="small")
                for idx, ch in enumerate(changes):
                    with ch_cols[idx % len(ch_cols)]:
                        st.markdown(
                            f"<div style='background:#F8FAFC;border:1px solid #E2E8F0;border-radius:8px;padding:0.45rem 0.65rem;font-size:0.8rem;'>"
                            f"<div style='color:#64748B;font-weight:600;'>{t(ch['label_key'])}</div>"
                            f"<div style='color:#0F172A;font-weight:700;'>{ch['before']} → {ch['after']}</div>"
                            f"</div>",
                            unsafe_allow_html=True,
                        )
            else:
                st.info(t("demo_no_param_changes"))

            new_alerts = last_eval.get("new_alerts") or []
            if not new_alerts:
                st.success(t("demo_no_alerts"))
            else:
                st.markdown(f"**{t('demo_new_alerts_hdr')}**")
                for a in new_alerts:
                    sev = str(a.get("severity", SEVERITY_WARNING)).upper()
                    sty = SEVERITY_STYLE.get(sev, SEVERITY_STYLE[SEVERITY_WARNING])
                    loc_t, loc_d, sev_l, _ = localize_alert(a)
                    notif_badge = t("demo_notif_muted") if (prefs["muted"] or not prefs["voice_enabled"]) else t("demo_notif_queued")
                    st.html(
                        f"<div role='alert' aria-live='assertive' style='background:{sty['bg']};border:1.5px solid {sty['border']};"
                        f"border-radius:10px;padding:0.7rem 0.9rem;margin-bottom:0.5rem;'>"
                        f"<div style='display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:0.4rem;'>"
                        f"<span style='background:{sty['border']};color:#FFFFFF;font-size:0.7rem;font-weight:800;padding:0.15rem 0.5rem;border-radius:6px;'>{sty['icon']} {sev_l}</span>"
                        f"<span style='font-size:0.74rem;font-weight:700;color:#1E293B;'>{a.get('resource', '')} · {notif_badge}</span>"
                        f"</div>"
                        f"<div style='font-weight:700;color:#0F172A;font-size:0.92rem;margin-top:0.35rem;'>{loc_t}</div>"
                        f"<div style='color:#334155;font-size:0.82rem;margin-top:0.15rem;'>{loc_d}</div>"
                        f"</div>"
                    )
                if not prefs["muted"] and prefs["voice_enabled"]:
                    st.caption(f"ℹ️ {t('demo_notif_blocked_hint')}")

    # --- E. Isolated Demonstration Alert History ---
    with st.container(border=True):
        st.markdown(f"**{t('demo_history_hdr')}**")
        hist: List[Dict[str, Any]] = st.session_state.get("_vo_demo_history") or []
        if not hist:
            st.info(t("demo_history_empty"))
        else:
            df_hist = pd.DataFrame([
                {
                    t("demo_col_title"): row["title"],
                    t("demo_col_severity"): row["severity"],
                    t("demo_col_dept"): row["department"],
                    t("demo_col_desc"): row["description"],
                    t("demo_col_scenario"): row["scenario"],
                    t("demo_col_time"): row["timestamp"],
                    t("demo_col_voice"): row["voice_status"],
                }
                for row in hist
            ])
            st.dataframe(df_hist, width="stretch", hide_index=True)

    render_footer()
