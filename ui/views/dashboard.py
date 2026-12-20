
"""
VitalOptima Hospital Command Center Dashboard View
Pixel-accurate, zero-gap recreation of the target hospital operations dashboard.
"""

import streamlit as st

from config import (
    HOSPITAL_NAME, ADMIN_INITIALS, ADMIN_USER,
    get_system_timestamp, get_greeting,
    GENERAL_BEDS_TOTAL, GENERAL_BEDS_OCCUPIED,
    GENERAL_BEDS_AVAILABLE, GENERAL_BEDS_RATE,
    ICU_BEDS_TOTAL, ICU_BEDS_OCCUPIED,
    ICU_BEDS_AVAILABLE, ICU_BEDS_RATE,
    OR_TOTAL, OR_OPERATIONAL, OR_AVAILABLE_SLOTS, OR_RATE
)
from services.resource_service import get_live_staffing_metrics

from ui.components import (
    render_top_nav, render_welcome_header, render_kpi_card_compact,
    create_predicted_vs_actual_chart, render_before_after_cards, create_optimization_impact_chart,
    render_recent_forecasts_table, render_footer, enforce_view_permission, format_safe_ui_error
)

from datetime import timedelta
from config import get_ist_now
from db.database import log_decision
from services.auth_service import get_current_user
from services.admission_service import get_live_bed_metrics
from ui.bed_board import render_bed_board
from ui.surge_book import render_surge_book
from localization import t


@st.dialog("🚨 Hospital Incident Alerts & Active Constraints", width="large")
def show_all_alerts_dialog():
    st.html("""
    <div style="font-size: 0.85rem; color: #64748B; margin-bottom: 0.75rem;">
        Current real-time constraint telemetry detected across acute clinical services.
    </div>
    """)

    alerts = [
        {"icon": "🔴", "severity": "High", "time": "02:47 IST", "title": "ICU capacity constraint", "desc": "ICU beds at 85% utilization across Medical and Surgical critical care."},
        {"icon": "🟠", "severity": "Medium", "time": "01:19 IST", "title": "ED staff shortage", "desc": "Only 5 registered nurses available in triage (required acuity minimum: 8)."},
        {"icon": "🟠", "severity": "Medium", "time": "23:54 IST", "title": "General bed shortage", "desc": "5 inpatient beds temporarily offline due to terminal cleaning & maintenance."},
        {"icon": "🟠", "severity": "Medium", "time": "21:30 IST", "title": "Pediatric ward occupancy high", "desc": "Pediatric inpatient census reached 24/30 beds (80% saturation)."},
        {"icon": "🟡", "severity": "Low", "time": "19:15 IST", "title": "Operating Theater turnover backlog", "desc": "PACU step-down delay delaying surgical block start times by 25 mins."},
        {"icon": "🔴", "severity": "High", "time": "18:40 IST", "title": "N95 Respirator low stock trigger", "desc": "Closing stock reached reorder threshold (30 boxes remaining)."}
    ]

    for a in alerts:
        sev_color = "#DC2626" if a["severity"] == "High" else ("#D97706" if a["severity"] == "Medium" else "#2563EB")
        sev_bg = "#FEE2E2" if a["severity"] == "High" else ("#FEF3C7" if a["severity"] == "Medium" else "#EFF6FF")

        st.html(f"""
        <div style="background: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 8px; padding: 0.65rem 0.85rem; margin-bottom: 0.5rem; display: flex; justify-content: space-between; align-items: flex-start; flex-wrap: wrap; gap: 0.45rem;">
            <div style="display: flex; gap: 0.6rem; align-items: flex-start; flex: 1 1 190px; min-width: 0;">
                <span style="font-size: 1rem; flex-shrink: 0;">{a['icon']}</span>
                <div style="min-width: 0; overflow-wrap: anywhere;">
                    <div style="font-size: 0.84rem; font-weight: 700; color: #0F172A;">{a['title']}</div>
                    <div style="font-size: 0.74rem; color: #64748B;">{a['desc']}</div>
                </div>
            </div>
            <div style="text-align: right; flex-shrink: 0;">
                <span style="font-size: 0.7rem; font-weight: 700; background: {sev_bg}; color: {sev_color}; padding: 2px 7px; border-radius: 4px;">{a['severity']}</span>
                <div style="font-size: 0.7rem; color: #94A3B8; margin-top: 2px;">{a['time']}</div>
            </div>
        </div>
        """)

    st.html("<hr style='margin: 0.75rem 0;' />")

    c1, c2 = st.columns(2)

    with c1:
        if st.button(t("open_res_mgmt_btn"), key="dlg_btn_res_mgmt", width="stretch", type="primary"):
            st.session_state["current_page"] = "Resource Management"
            st.rerun()

    with c2:
        if st.button(t("search_alerts_ai_btn"), key="dlg_btn_db_search", width="stretch"):
            st.session_state["current_page"] = "Historical Data & Records"
            st.session_state["last_nlp_query"] = "List all active high severity hospital alerts"
            st.rerun()


@st.dialog("✨ AI Recommendation Clinical & Operational Details", width="large")
def show_recommendation_details_dialog():
    st.html("""
    <div style="font-size: 0.85rem; color: #64748B; margin-bottom: 0.75rem;">
        Algorithmic decision support rationale computed by VitalOptima Linear Programming Optimizer.
    </div>
    """)

    st.html("""
    <div style="background: #F8FAFC; border-left: 4px solid #10B981; padding: 0.85rem 1rem; border-radius: 6px; margin-bottom: 0.75rem;">
        <div style="font-size: 0.92rem; font-weight: 700; color: #0F172A; margin-bottom: 0.2rem;">
            Proposal: Reallocate 4 Registered Nurses from Surgery Float Pool to Emergency Department
        </div>
        <div style="font-size: 0.78rem; color: #475569;">
            Duration: Next 6 hours (covering peak triage influx window 14:00 - 20:00 IST).
        </div>
    </div>
    """)

    k1, k2, k3 = st.columns(3)

    with k1:
        st.metric(t("expected_improvement"), "+18%", "Throughput gain")

    with k2:
        st.metric(t("ed_boarding_queue"), "-42 Min", "Wait reduction")

    with k3:
        st.metric(t("surgery_buffer_impact"), "0 Overtime", "Block preserved")

    st.html("""
    <div style="margin-top: 0.75rem;">
        <h5 style="font-size: 0.85rem; font-weight: 700; color: #0F172A; margin-bottom: 0.35rem;">📋 Acuity & Roster Breakdown</h5>
        <ul style="font-size: 0.78rem; color: #334155; line-height: 1.5; padding-left: 1.2rem;">
            <li><b>ED Triage Acuity:</b> Predicted 20% surge (+12 patients/hr) demands 8 nurses; currently only 5 available. Deficit: <b>-3 RNs</b>.</li>
            <li><b>Surgical Suites Census:</b> Elective surgeries concluding early with 4 nurses available in float pool without breaching operating room coverage minimums.</li>
            <li><b>Nurse-to-Patient Ratio:</b> Rebalancing maintains safe clinical ratios (1:4 in ED and 1:2 in ICU/Post-op holding).</li>
        </ul>
    </div>
    """)

    st.html("<hr style='margin: 0.75rem 0;' />")

    c1, c2 = st.columns(2)

    with c1:
        if st.button(t("open_opt_view_btn"), key="dlg_btn_goto_opt", width="stretch", type="primary"):
            st.session_state["current_page"] = "Optimization"
            st.rerun()

    with c2:
        if st.button(t("open_decision_log_btn"), key="dlg_btn_goto_declog", width="stretch"):
            st.session_state["current_page"] = "Decision Log"
            st.rerun()


def render_interactive_active_alerts():
    now = get_ist_now()
    t_icu = (now - timedelta(minutes=17)).strftime("%H:%M")
    t_staff = (now - timedelta(hours=1, minutes=45)).strftime("%H:%M")
    t_bed = (now - timedelta(hours=3, minutes=10)).strftime("%H:%M")

    with st.container(border=True, key="panel_active_alerts"):
        hdr1, hdr2 = st.columns([2.2, 1.3], gap="small")

        with hdr1:
            st.html('<div class="panel-title" style="font-size: 0.88rem; margin: 0; padding-top: 2px; white-space: normal; overflow-wrap: anywhere;"><span style="color:#EF4444;">🚨</span> Active Alerts</div>')

        with hdr2:
            if st.button(t("view_all_arrow"), key="btn_view_all_alerts_link", type="tertiary"):
                from services.auth_service import get_current_user
                from ui.alert_center import show_alert_center_dialog
                u = get_current_user()
                show_alert_center_dialog(user_role=u.get("role") if u else "ADMIN")

        st.html(f"""
        <div style="display: flex; flex-direction: column; gap: 0.45rem; margin-top: 0.15rem;">
            <div style="display: flex; justify-content: space-between; align-items: flex-start; padding-bottom: 0.35rem; border-bottom: 1px solid #F1F5F9;">
                <div style="display: flex; gap: 0.45rem; align-items: flex-start;">
                    <span style="color: #EF4444; font-size: 0.8rem; margin-top: 1px;">🔴</span>
                    <div>
                        <div style="font-size: 0.78rem; font-weight: 700; color: #1E293B;">ICU capacity constraint</div>
                        <div style="font-size: 0.7rem; color: #64748B;">ICU beds at 85% utilization</div>
                    </div>
                </div>
                <div style="display: flex; align-items: center; gap: 0.4rem;">
                    <span style="font-size: 0.69rem; color: #94A3B8;">{t_icu}</span>
                    <span style="font-size: 0.67rem; font-weight: 700; background: #FEE2E2; color: #DC2626; padding: 0.1rem 0.35rem; border-radius: 4px;">High</span>
                </div>
            </div>

            <div style="display: flex; justify-content: space-between; align-items: flex-start; padding-bottom: 0.35rem; border-bottom: 1px solid #F1F5F9;">
                <div style="display: flex; gap: 0.45rem; align-items: flex-start;">
                    <span style="color: #F59E0B; font-size: 0.8rem; margin-top: 1px;">🟠</span>
                    <div>
                        <div style="font-size: 0.78rem; font-weight: 700; color: #1E293B;">ED staff shortage</div>
                        <div style="font-size: 0.7rem; color: #64748B;">Only 5 staff available (required 8)</div>
                    </div>
                </div>
                <div style="display: flex; align-items: center; gap: 0.4rem;">
                    <span style="font-size: 0.69rem; color: #94A3B8;">{t_staff}</span>
                    <span style="font-size: 0.67rem; font-weight: 700; background: #FEF3C7; color: #D97706; padding: 0.1rem 0.35rem; border-radius: 4px;">Medium</span>
                </div>
            </div>

            <div style="display: flex; justify-content: space-between; align-items: flex-start;">
                <div style="display: flex; gap: 0.45rem; align-items: flex-start;">
                    <span style="color: #F59E0B; font-size: 0.8rem; margin-top: 1px;">🟠</span>
                    <div>
                        <div style="font-size: 0.78rem; font-weight: 700; color: #1E293B;">General bed shortage</div>
                        <div style="font-size: 0.7rem; color: #64748B;">5 beds expected to be unavailable</div>
                    </div>
                </div>
                <div style="display: flex; align-items: center; gap: 0.4rem;">
                    <span style="font-size: 0.69rem; color: #94A3B8;">{t_bed}</span>
                    <span style="font-size: 0.67rem; font-weight: 700; background: #FEF3C7; color: #D97706; padding: 0.1rem 0.35rem; border-radius: 4px;">Medium</span>
                </div>
            </div>
        </div>
        """)


def render_interactive_ai_recommendation():
    with st.container(border=True, key="panel_ai_recommendation"):
        hdr1, hdr2 = st.columns([2.2, 1.3], gap="small")

        with hdr1:
            st.html('<div class="panel-title" style="font-size: 0.88rem; margin: 0; padding-top: 2px; white-space: normal; overflow-wrap: anywhere;"><span style="color:#10B981;">✨</span> AI Recommendation</div>')

        with hdr2:
            if st.button("Details →", key="btn_view_rec_details_link", type="tertiary"):
                show_recommendation_details_dialog()

        rec_status = st.session_state.get("rec_decision_status")

        if rec_status:
            badge_html = f"""
            <div style="display: flex; justify-content: space-between; align-items: center; margin-bottom: 0.45rem;">
                <span style="display: inline-block; background: #DCFCE7; color: #15803D; font-size: 0.68rem; font-weight: 700; padding: 0.12rem 0.5rem; border-radius: 20px; border: 1px solid #BBF7D0;">
                    Expected improvement: 18%
                </span>
                <span style="background: #EFF6FF; color: #1E40AF; font-size: 0.68rem; font-weight: 700; padding: 0.12rem 0.45rem; border-radius: 4px; border: 1px solid #BFDBFE;">
                    {rec_status}
                </span>
            </div>
            """
        else:
            badge_html = """
            <div style="display: inline-block; background: #DCFCE7; color: #15803D; font-size: 0.68rem; font-weight: 700; padding: 0.15rem 0.5rem; border-radius: 20px; border: 1px solid #BBF7D0; margin-bottom: 0.5rem;">
                Expected improvement: 18%
            </div>
            """

        st.html(f"""
        <div style="font-size: 0.82rem; font-weight: 700; color: #0F172A; margin-top: 0.1rem; margin-bottom: 0.2rem;">
            Reallocate 4 nurses from Surgery to ED (next 6 hours)
        </div>
        <div style="font-size: 0.71rem; color: #64748B; margin-bottom: 0.35rem; line-height: 1.35;">
            Based on forecasted 20% increase in ED arrivals and current staff availability.
        </div>
        {badge_html}
        """)

        b1, b2, b3, b4 = st.columns([1.25, 0.85, 0.95, 0.95], gap="small")

        with b1:
            if st.button("Acknowledge", key="btn_rec_act_ack"):
                u = get_current_user()
                actor_label = f"{u.get('full_name', ADMIN_USER)} ({u.get('username', ADMIN_INITIALS)})" if u else f"{ADMIN_USER} ({ADMIN_INITIALS})"
                try:
                    log_decision(
                        category="Staffing Optimization",
                        recommendation="Reallocate 4 nurses from Surgery to ED (next 6 hours)",
                        decision="Acknowledged",
                        administrator=actor_label,
                        rationale="Reviewed emergency arrival forecast (+20%) and acknowledged reallocation mandate.",
                        actor_user=u,
                    )
                    st.session_state["rec_decision_status"] = f"Acknowledged ({get_ist_now().strftime('%H:%M')})"
                    st.toast("✅ Recommendation acknowledged and logged to audit trail.")
                    st.rerun()
                except Exception as exc:
                    st.error(format_safe_ui_error(exc))

        with b2:
            if st.button("Assign", key="btn_rec_act_assign"):
                u = get_current_user()
                actor_label = f"{u.get('full_name', ADMIN_USER)} ({u.get('username', ADMIN_INITIALS)})" if u else f"{ADMIN_USER} ({ADMIN_INITIALS})"
                try:
                    log_decision(
                        category="Staffing Optimization",
                        recommendation="Reallocate 4 nurses from Surgery to ED (next 6 hours)",
                        decision="Assigned",
                        modified_details="Assigned 4 Surgery nurses to ED triage coverage",
                        administrator=actor_label,
                        rationale="Shift roster modified to dispatch float nurses to ED.",
                        actor_user=u,
                    )
                    st.session_state["rec_decision_status"] = f"Assigned ({get_ist_now().strftime('%H:%M')})"
                    st.toast("📋 4 Surgery nurses assigned to ED charge nurse.")
                    st.rerun()
                except Exception as exc:
                    st.error(format_safe_ui_error(exc))

        with b3:
            if st.button("Approve", key="btn_rec_act_approve"):
                u = get_current_user()
                actor_label = f"{u.get('full_name', ADMIN_USER)} ({u.get('username', ADMIN_INITIALS)})" if u else f"{ADMIN_USER} ({ADMIN_INITIALS})"
                try:
                    log_decision(
                        category="Staffing Optimization",
                        recommendation="Reallocate 4 nurses from Surgery to ED (next 6 hours)",
                        decision="Approved",
                        administrator=actor_label,
                        rationale="Approved nurse reallocation to absorb forecasted +20% arrival influx.",
                        actor_user=u,
                    )
                    st.session_state["rec_decision_status"] = f"Approved ({get_ist_now().strftime('%H:%M')})"
                    st.toast("🚀 Recommendation Approved! Roster committed.")
                    st.rerun()
                except Exception as exc:
                    st.error(format_safe_ui_error(exc))

        with b4:
            if st.button("Resolve", key="btn_rec_act_resolve"):
                u = get_current_user()
                actor_label = f"{u.get('full_name', ADMIN_USER)} ({u.get('username', ADMIN_INITIALS)})" if u else f"{ADMIN_USER} ({ADMIN_INITIALS})"
                try:
                    log_decision(
                        category="Staffing Optimization",
                        recommendation="Reallocate 4 nurses from Surgery to ED (next 6 hours)",
                        decision="Resolved",
                        administrator=actor_label,
                        rationale="Action completed. Shift coverage satisfied.",
                        actor_user=u,
                    )
                    st.session_state["rec_decision_status"] = f"Resolved ({get_ist_now().strftime('%H:%M')})"
                    st.toast("✅ Action Resolved. Staffing constraint cleared.")
                    st.rerun()
                except Exception as exc:
                    st.error(format_safe_ui_error(exc))


def render_interactive_whatif_simulator_card():
    with st.container(border=True, key="panel_whatif_simulator"):
        hdr1, hdr2 = st.columns([2.2, 1.3], gap="small")

        with hdr1:
            st.html('<div class="panel-title" style="font-size: 0.88rem; margin: 0; padding-top: 2px; white-space: normal; overflow-wrap: anywhere;"><span style="color:#2563EB;">🔬</span> What-if Simulator</div>')

        with hdr2:
            if st.button("Simulate →", key="btn_run_sim_trigger_link", type="tertiary"):
                st.session_state["current_page"] = "What-if Simulator"
                st.rerun()

        if st.button("🚨  +20% Emergency Arrivals  ›\nSee impact on resources and shortages", key="sim_trigger_card_ed", help="Simulate +20% surge in emergency patient arrivals"):
            st.session_state["current_page"] = "What-if Simulator"
            st.session_state["sim_active_query"] = "What happens if there is a 20% patient surge from an emergency influx?"
            st.rerun()

        if st.button("⚠️  ICU Capacity Reduction  ›\nSimulate temporary loss of ICU beds", key="sim_trigger_card_icu", help="Simulate temporary loss of ICU beds"):
            st.session_state["current_page"] = "What-if Simulator"
            st.session_state["sim_active_query"] = "What if HVAC contamination shuts down 50% of ICU beds with a 20% patient influx?"
            st.rerun()

        if st.button("👥  Staff Shortage  ›\nModel reduced staff availability", key="sim_trigger_card_staff", help="Simulate 35% clinical staff absenteeism"):
            st.session_state["current_page"] = "What-if Simulator"
            st.session_state["sim_active_query"] = "Simulate a severe respiratory outbreak causing 35% staff absenteeism and 40% surge"
            st.rerun()


@st.fragment(run_every="15s")
def render_live_dashboard_kpis():
    """
    Authoritative KPI rendering that queries database metrics.
    Auto-refreshes inside a Streamlit fragment every 15s with fragment-scoped manual refresh.
    """

    metrics = get_live_bed_metrics()

    gen_occ = metrics.get("general_occupied", GENERAL_BEDS_OCCUPIED)
    gen_tot = metrics.get("general_total", GENERAL_BEDS_TOTAL)
    gen_rate = metrics.get("general_rate", GENERAL_BEDS_RATE)
    gen_avail = metrics.get("general_available", GENERAL_BEDS_AVAILABLE)

    icu_occ = metrics.get("icu_occupied", ICU_BEDS_OCCUPIED)
    icu_tot = metrics.get("icu_total", ICU_BEDS_TOTAL)
    icu_rate = metrics.get("icu_rate", ICU_BEDS_RATE)
    icu_avail = metrics.get("icu_available", ICU_BEDS_AVAILABLE)

    or_occ = metrics.get("or_occupied", OR_OPERATIONAL)
    or_tot = metrics.get("or_total", OR_TOTAL)
    or_rate = metrics.get("or_rate", OR_RATE)
    or_avail = metrics.get("or_available", OR_AVAILABLE_SLOTS)

    sync_v = metrics.get("sync_version", 1)
    sync_time = metrics.get("last_updated", "")

    col_status_info, col_status_action = st.columns([5, 1])

    with col_status_info:
        st.html(f"""
        <div style="display: flex; align-items: center; gap: 0.4rem; background: #F8FAFC; border: 1px solid #E2E8F0; padding: 0.38rem 0.75rem; border-radius: 6px; margin-bottom: 0.65rem; font-size: 0.75rem; color: #475569;">
            <span style="color: #10B981; font-size: 0.85rem;">●</span>
            <b>Live Operational Metrics:</b> Synced with Hospital DB (Cycle #{sync_v} • Auto-refresh: 15s • Updated: {sync_time or 'Just now'})
        </div>
        """)

    with col_status_action:
        if st.button("🔄 Refresh", key="kpi_manual_refresh", help="Re-sync bed counts from database", width="stretch"):
            try:
                st.rerun(scope="fragment")
            except Exception:
                st.rerun()

    k1, k2, k3, k4 = st.columns(4)

    with k1:
        st.html(render_kpi_card_compact(
            "🛏️", t("general_beds"),
            gen_occ, gen_tot, t("occupied"),
            gen_rate, "#3B82F6",
            gen_avail, t("available"), "#10B981"
        ))

    with k2:
        st.html(render_kpi_card_compact(
            "🫀", t("icu_beds"),
            icu_occ, icu_tot, t("occupied"),
            icu_rate, "#8B5CF6",
            icu_avail, t("available"), "#10B981"
        ))

    with k3:
        staff_live = get_live_staffing_metrics()
        st.html(render_kpi_card_compact(
            "👥", t("staff_available"),
            staff_live["available"], staff_live["total"], t("available"),
            staff_live["rate"], "#10B981",
            staff_live["off_duty"], t("off_day"), "#3B82F6"
        ))

    with k4:
        st.html(render_kpi_card_compact(
            "🩺", t("operating_suites"),
            or_occ, or_tot, t("occupied"),
            or_rate, "#06B6D4",
            or_avail, t("available"), "#10B981"
        ))


@st.fragment(run_every="15s")
def _render_live_bed_board_fragment():
    render_bed_board(
        compact=True,
        show_expand=True,
    )


def render_quick_actions():
    """Quick Actions panel used in the lower dashboard row."""

    with st.container(border=True, key="panel_quick_actions"):
        st.html("""
        <div class="panel-header" style="margin-bottom: 0.35rem;">
            <div class="panel-title" style="font-size: 0.88rem;">
                <span style="color:#F59E0B;">⚡</span> Quick Actions
            </div>
        </div>
        """)

        qa1, qa2 = st.columns(2)

        with qa1:
            if st.button(f"📈 {t('nav_demand_forecast')}", width="stretch", key="qa_run_forecast"):
                st.session_state["current_page"] = "Demand Forecasting"
                st.rerun()

            if st.button(f"🎛️ {t('nav_simulator')}", width="stretch", key="qa_simulator"):
                st.session_state["current_page"] = "What-if Simulator"
                st.rerun()

        with qa2:
            if st.button(f"⚙️ {t('nav_optimization')}", width="stretch", key="qa_optimize"):
                st.session_state["current_page"] = "Optimization"
                st.rerun()

            if st.button(f"📋 {t('nav_decision_log')}", width="stretch", key="qa_decision_log"):
                st.session_state["current_page"] = "Decision Log"
                st.rerun()


def render_ai_helper_tip():
    """Existing dashboard AI helper tip."""

    st.html("""
    <div style="background: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 10px; padding: 0.65rem 0.85rem; display: flex; align-items: center; justify-content: space-between; gap: 0.65rem; box-shadow: 0 1px 3px rgba(0,0,0,0.02); margin-bottom: 0.65rem;">
        <div style="display: flex; align-items: center; gap: 0.5rem;">
            <span style="font-size: 1.1rem; color: #3B82F6;">💡</span>
            <span style="font-size: 0.72rem; color: #475569; line-height: 1.35;">Using real-time data and predictive analytics to help you make better decisions.</span>
        </div>
        <div style="width: 24px; height: 24px; border-radius: 50%; background: #EFF6FF; display: flex; align-items: center; justify-content: center; flex-shrink: 0; color: #2563EB; font-size: 0.75rem;">
            💙
        </div>
    </div>
    """)


def show_dashboard():
    # Enforce authorization (never fall back to unauthenticated default identity)
    user = enforce_view_permission("analytics.view")
    if not user:
        return

    user_name = user.get("full_name", ADMIN_USER)
    user_initials = user.get("username", ADMIN_INITIALS)[:2].upper()

    # 1. Top Navigation Bar
    render_top_nav(
        HOSPITAL_NAME,
        get_system_timestamp(),
        user_initials,
        user_name
    )

    # 2. Dynamic Greeting and Hospital Exterior Header
    greeting_title, greeting_subtitle = get_greeting(user_name)

    render_welcome_header(
        None,
        title=greeting_title,
        subtitle=greeting_subtitle
    )

    from ui.alert_center import render_critical_alert_banner
    render_critical_alert_banner(user_role=user.get("role") if user else "ADMIN")

    # 3. Live KPI Cards
    render_live_dashboard_kpis()

    # 4. Main Dashboard Grid (tight adjacent columns)
    col_main_left, col_main_right = st.columns(
        [6.4, 3.6],
        gap="small"
    )

    with col_main_left:
        # Chart 1: Predicted vs Actual Arrivals
        with st.container(border=True, key="panel_arrivals_chart"):
            st.html("""
            <div class="panel-header" style="display: block; margin-bottom: 0.25rem;">
                <div class="panel-title" style="font-size: 0.90rem;">
                    <span style="color:#2563EB;">📈</span>
                    Predicted vs Actual Patient Arrivals
                </div>
                <div style="font-size: 0.72rem; color: #64748B; margin-top: 0.1rem;">
                    Hourly emergency arrival volume with 95% forecast confidence interval
                </div>
            </div>
            """)

            fig_arr = create_predicted_vs_actual_chart()

            st.plotly_chart(
                fig_arr,
                width="stretch",
                config={"displayModeBar": False}
            )

        # Panel 2: Before vs After Optimization
        with st.container(border=True, key="panel_opt_comparison"):
            st.html("""
            <div class="panel-header" style="display: block; margin-bottom: 0.35rem;">
                <div class="panel-title" style="font-size: 0.90rem;">
                    <span style="color:#2563EB;">🔄</span>
                    Before vs After Optimization
                </div>
                <div class="panel-subtitle" style="font-size: 0.72rem; color: #64748B; margin-top: 0.1rem;">
                    Comparative allocation efficiency and resource impact
                </div>
            </div>
            """)

            opt_c1, opt_c2 = st.columns([1.15, 1.0], gap="small")

            with opt_c1:
                st.html(render_before_after_cards())

            with opt_c2:
                st.html('<div style="font-size:0.76rem; font-weight:700; color:#0F172A; margin-bottom:0.15rem;">Optimization Impact</div>')

                fig_opt = create_optimization_impact_chart()

                st.plotly_chart(
                    fig_opt,
                    width="stretch",
                    config={"displayModeBar": False}
                )

        # Panel 3: Live Bed Management (directly under Before vs After Optimization)
        with st.container(border=True, key="panel_live_bed_board"):
            _render_live_bed_board_fragment()

    # RIGHT COLUMN:
    # AI Recommendation -> What-if Simulator -> Quick Actions
    with col_main_right:

        # Card 1: AI Recommendation
        render_interactive_ai_recommendation()

        # Card 3: What-if Simulator
        render_interactive_whatif_simulator_card()

        # Card 4: Quick Actions
        render_quick_actions()

        # Card 5: Recent Forecasts
        st.html(render_recent_forecasts_table())

        # Card 6: Operational Surge Book
        with st.container(border=True, key="panel_operational_surge_book"):
            render_surge_book(compact=True, user=user)

    # 7. Admin Governance & Security Summary Strip
    if user and user.get("role") == "ADMIN":
        try:
            from services.auth_service import get_all_users, get_recent_audit_logs

            _users = get_all_users(actor_user=user)
            _active_u = sum(1 for _u in _users if _u.get("is_active", 1))
            _logs = get_recent_audit_logs(limit=100, actor_user=user)
            _denied_cnt = sum(1 for _l in _logs if str(_l.get("status", "")).upper() != "SUCCESS")
            _role_counts = {}
            for _u in _users:
                _r = str(_u.get("role") or "UNKNOWN")
                _role_counts[_r] = _role_counts.get(_r, 0) + 1
            _role_summary = ", ".join(f"{rk}: {rv}" for rk, rv in sorted(_role_counts.items()))

            with st.expander("🛡️ Multi-Role Governance & Security Summary (Admin)", expanded=False):
                g1, g2, g3, g4 = st.columns(4)
                with g1:
                    st.metric("Registered Users", len(_users))
                with g2:
                    st.metric("Active Accounts", _active_u)
                with g3:
                    st.metric("Recent Security Events", len(_logs))
                with g4:
                    st.metric("Denied / Alert Events", _denied_cnt, delta="Audit Protected", delta_color="inverse" if _denied_cnt else "normal")
                st.caption(f"Role distribution: {_role_summary} · Manage users and verify SHA-256 hash chain under **Settings ⚙️**.")
        except Exception:
            pass

    # 8. AI Helper Tip
    render_ai_helper_tip()

    # 9. Footer
    render_footer()
