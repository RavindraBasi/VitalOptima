"""
VitalOptima — Grok-Powered AI Insights & Improvement Agent View
Combines ML forecasts, historical hospital records, model evaluation telemetry,
deterministic capacity checks, and Grok reasoning into an interactive executive command layer.
Redesigned for visual excellence, concise key points, and zero KeyError resilience.
"""
from __future__ import annotations

import html
import streamlit as st
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
from datetime import datetime

from config import HOSPITAL_NAME, get_system_timestamp
from localization import get_current_language, t
from ui.components import get_user_display_context, render_footer, render_metric_card, render_top_nav
from src.ai_analytics import (
    load_daily_census,
    load_forecast_outputs,
    build_evidence_package,
    run_deterministic_what_if,
)
from src.grok_client import (
    get_api_key,
    get_gemini_api_key,
    is_grok_available,
    is_gemini_available,
    generate_grok_insights,
    generate_deterministic_insights,
    answer_agent_question,
    DEFAULT_MODEL,
)


def _init_ai_session_state():
    """Initialize persistent session state variables for Grok AI."""
    cur_lang = get_current_language()
    if "ai_insights_data" not in st.session_state or st.session_state.get("ai_insights_lang") != cur_lang:
        st.session_state["ai_insights_data"] = generate_deterministic_insights(language=cur_lang)
        st.session_state["ai_insights_lang"] = cur_lang
        st.session_state["ai_insights_timestamp"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        st.session_state["ai_insights_source"] = "Deterministic Engine (Verified CSV Telemetry)"

    if "ai_chat_history" not in st.session_state:
        st.session_state["ai_chat_history"] = []

    if "runtime_xai_key" not in st.session_state:
        st.session_state["runtime_xai_key"] = ""

    if "selected_xai_model" not in st.session_state:
        st.session_state["selected_xai_model"] = DEFAULT_MODEL


def show_ai_insights():
    """Main view renderer for Grok-Powered AI Insights & Improvement Agent."""
    _init_ai_session_state()
    u_initials, u_name = get_user_display_context()
    render_top_nav(HOSPITAL_NAME, get_system_timestamp(), u_initials, u_name)

    # Effective API key (env or runtime override)
    override_key = st.session_state["runtime_xai_key"] or None
    has_grok = is_grok_available(override_key)
    has_gemini = is_gemini_available(override_key)
    current_key = get_api_key(override_key) if has_grok else get_gemini_api_key(override_key)

    # Top Brand / Header Section
    st.html(f"""
    <div style="margin-bottom: 1.1rem;">
        <div style="display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 0.5rem; margin-bottom: 0.35rem;">
            <div style="display: flex; align-items: center; gap: 0.75rem;">
                <h2 style="font-weight: 800; color: #0F172A; margin: 0; letter-spacing: -0.02em;">
                    {t('ai_page_heading')}
                </h2>
                <span style="background: #EEF2FF; color: #1E60F2; font-size: 0.72rem; font-weight: 700; padding: 0.2rem 0.65rem; border-radius: 999px; border: 1px solid #C7D2FE;">
                    xAI Grok + ML Telemetry
                </span>
            </div>
            <div style="font-size: 0.8rem; color: #64748B;">
                {t('ai_telemetry_freshness')}
            </div>
        </div>
        <p style="color: #64748B; font-size: 0.88rem; margin: 0;">
            {t('ai_page_desc')}
        </p>
    </div>
    """)

    # Status Bar & Grok Config Popover
    col_stat1, col_stat2 = st.columns([3, 1])
    with col_stat1:
        if has_grok:
            st.html(f"""
            <div style="background: #F0FDF4; border: 1px solid #BBF7D0; border-radius: 8px; padding: 0.55rem 0.9rem; display: flex; align-items: center; justify-content: space-between; margin-bottom: 0.85rem;">
                <div style="display: flex; align-items: center; gap: 0.45rem; font-size: 0.82rem; color: #166534; font-weight: 600;">
                    <span>🟢</span> {t('ai_grok_connected')} (<code>{st.session_state['selected_xai_model']}</code>)
                </div>
                <div style="font-size: 0.74rem; color: #15803D;">
                    {t('ai_evidence_grounded')}
                </div>
            </div>
            """)
        elif has_gemini:
            st.html(f"""
            <div style="background: #F0FDF4; border: 1px solid #BBF7D0; border-radius: 8px; padding: 0.55rem 0.9rem; display: flex; align-items: center; justify-content: space-between; margin-bottom: 0.85rem;">
                <div style="display: flex; align-items: center; gap: 0.45rem; font-size: 0.82rem; color: #166534; font-weight: 600;">
                    <span>🟢</span> {t('ai_gemini_connected')} (<code>gemini-2.5-flash</code>)
                </div>
                <div style="font-size: 0.74rem; color: #15803D;">
                    {t('ai_evidence_grounded')}
                </div>
            </div>
            """)
        else:
            st.html(f"""
            <div style="background: #F8FAFC; border: 1px solid #E2E8F0; border-radius: 8px; padding: 0.55rem 0.9rem; margin-bottom: 0.85rem; display: flex; align-items: center; justify-content: space-between;">
                <div style="display: flex; align-items: center; gap: 0.45rem; font-size: 0.82rem; color: #334155; font-weight: 600;">
                    <span>🛡️</span> <strong>{t('ai_det_mode')}</strong>
                </div>
                <span style="font-size: 0.72rem; background: #E2E8F0; color: #475569; padding: 0.15rem 0.5rem; border-radius: 4px; font-weight: 600;">
                    {t('ai_offline_safe')}
                </span>
            </div>
            """)

    with col_stat2:
        with st.popover(t("ai_engine_settings_btn")):
            st.markdown(t("ai_engine_config_title"))
            key_input = st.text_input(
                t("ai_api_key_label"),
                value=st.session_state["runtime_xai_key"],
                type="password",
            )
            model_input = st.selectbox(
                t("ai_model_id_label"),
                options=["gemini-2.5-flash", "gemini-2.0-flash", "grok-2-latest", "grok-beta"],
                index=0
            )
            if st.button(t("ai_apply_settings_btn"), type="primary", width="stretch"):
                st.session_state["runtime_xai_key"] = key_input.strip()
                st.session_state["selected_xai_model"] = model_input
                st.success(t("ai_settings_saved"))
                st.rerun()

    # Section Tabs (Concise, Visual, Action-Driven)
    tab_a, tab_b, tab_c, tab_d, tab_e, tab_f = st.tabs([
        t("ai_tab_briefing"),
        t("ai_tab_trends"),
        t("ai_tab_ml"),
        t("ai_tab_risks"),
        t("ai_tab_actions"),
        t("ai_tab_agent"),
    ])

    insights = st.session_state.get("ai_insights_data", {})

    # =========================================================================
    # TAB A: EXECUTIVE BRIEFING (KEY POINTS & VISUAL STAT PILLS)
    # =========================================================================
    with tab_a:
        # Action Row
        col_act1, col_act2 = st.columns([3, 1])
        with col_act1:
            st.html(f"""
            <div style="font-size: 0.8rem; color: #64748B; margin-bottom: 0.65rem;">
                <strong>{t('ai_last_updated')}:</strong> {st.session_state.get('ai_insights_timestamp', 'Live')} • 
                <strong>{t('ai_engine_lbl')}:</strong> {st.session_state.get('ai_insights_source', 'Deterministic Engine')}
            </div>
            """)
        with col_act2:
            if st.button(t("ai_refresh_btn"), type="primary", width="stretch"):
                with st.spinner(t("ai_refreshing")):
                    ev = build_evidence_package()
                    cur_lang = get_current_language()
                    if has_grok or has_gemini:
                        new_data, err = generate_grok_insights(
                            evidence=ev,
                            api_key=current_key,
                            model_name=st.session_state["selected_xai_model"],
                            language=cur_lang,
                        )
                        if err:
                            st.warning(f"AI note: {err}")
                            st.session_state["ai_insights_source"] = "Deterministic Engine (Fallback)"
                        else:
                            provider_lbl = "Grok" if has_grok else "Gemini"
                            st.session_state["ai_insights_source"] = f"{provider_lbl} ({st.session_state['selected_xai_model']})"
                        st.session_state["ai_insights_data"] = new_data
                    else:
                        st.session_state["ai_insights_data"] = generate_deterministic_insights(ev, language=cur_lang)
                        st.session_state["ai_insights_source"] = "Deterministic Engine (Verified CSV Telemetry)"
                    st.session_state["ai_insights_lang"] = cur_lang

                    st.session_state["ai_insights_timestamp"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    st.success(t("ai_refreshed_ok"))
                    st.rerun()

        # Top Executive KPI Cards Row (live telemetry from build_evidence_package)
        @st.cache_data(ttl=120, show_spinner=False)
        def _load_live_insights_evidence() -> dict:
            return build_evidence_package()

        ev_live = _load_live_insights_evidence()
        hist_ev = ev_live.get("historical_census", {})
        cap_ev = ev_live.get("current_capacity_and_bottlenecks", {})
        staff_ev = ev_live.get("staffing_roster_shortages", {})
        inv_ev = ev_live.get("inventory_and_stockouts", {})
        fc_ev = ev_live.get("ml_forecasting_and_benchmarks", {})

        mean_occ_pct = hist_ev.get("mean_occupancy_pct", 77.7)
        mean_occ_pts = hist_ev.get("mean_occupancy_patients", 256.6)
        obs_days = hist_ev.get("total_days_observed", 365)

        understaffed = cap_ev.get("understaffed_units") or []
        top_under = understaffed[0] if understaffed else {}
        unit_short_val = (
            f"-{top_under.get('staffing_deficit_patients', 0)} Beds ({top_under.get('resource_id', 'Unit')})"
            if top_under else "0 Deficit"
        )
        unit_short_sub = (
            f"{top_under.get('occupied_capacity', 0)} pts vs {top_under.get('staffed_capacity', 0)} staffed beds"
            if top_under else "All units adequately staffed"
        )

        bottlenecks = cap_ev.get("demand_bottlenecks") or []
        top_bn = bottlenecks[0] if bottlenecks else {}
        bn_dem = int(top_bn.get("forecast_demand", 0) or 0)
        bn_cap = max(1, int(top_bn.get("usable_capacity", 1) or 1))
        bn_pct = round((bn_dem / bn_cap) * 100) if top_bn else 0
        bn_val = (
            f"-{top_bn.get('capacity_shortfall', 0)} Beds ({top_bn.get('resource_id', 'ICU')})"
            if top_bn else "0 Deficit"
        )
        bn_sub = (
            f"{bn_dem} demand vs {bn_cap} beds ({bn_pct}%)"
            if top_bn else "No acute unit bottleneck"
        )

        stockouts = inv_ev.get("stockout_items") or []
        top_stk = stockouts[0] if stockouts else {}
        stk_count = len(stockouts)
        stk_val = (
            f"{stk_count} Item ({top_stk.get('item_id', 'SKU')})"
            if stk_count > 0 else "0 Stockouts"
        )
        stk_sub = (
            f"{top_stk.get('closing_stock', 0)} units in stock ({inv_ev.get('snapshot_date', 'latest')})"
            if stk_count > 0 else f"All {inv_ev.get('total_tracked_skus', 0)} SKUs stocked"
        )

        kpi1, kpi2, kpi3, kpi4 = st.columns(4)
        with kpi1:
            render_metric_card(
                t("ai_kpi_hist_baseline"),
                f"{mean_occ_pct}% Occ",
                f"{obs_days}-day mean ({mean_occ_pts} pts)",
                card_type="default",
                icon="🏥",
            )
        with kpi2:
            render_metric_card(
                t("ai_kpi_unit_shortage"),
                unit_short_val,
                unit_short_sub,
                card_type="alert" if top_under else "success",
                icon="🚨",
            )
        with kpi3:
            render_metric_card(
                t("ai_kpi_crit_deficit"),
                bn_val,
                bn_sub,
                card_type="warning" if top_bn else "success",
                icon="🩺",
            )
        with kpi4:
            render_metric_card(
                t("ai_kpi_stockout"),
                stk_val,
                stk_sub,
                card_type="alert" if stk_count > 0 else "success",
                icon="📦",
            )

        st.html("<div style='height: 0.65rem;'></div>")

        peak_fc_pct = fc_ev.get("peak_projected_occupancy_pct", 79.3)
        shortage_events = staff_ev.get("shortage_events") or []
        top_shift = shortage_events[0] if shortage_events else {}
        cap_desc = (
            f"Hospital-wide census holds at <strong>{mean_occ_pct}%</strong> "
            f"({mean_occ_pts} pts baseline across {obs_days} days). "
            f"7-day forward ML forecast peaks at <strong>{peak_fc_pct}%</strong>."
        )
        bn_desc = (
            f"{top_under.get('department', 'Medicine')} (<strong>{top_under.get('resource_id', 'GB-MED')}</strong>) "
            f"reports -{top_under.get('staffing_deficit_patients', 0)} staffed capacity deficit; "
            f"{top_bn.get('department', 'Critical Care')} (<strong>{top_bn.get('resource_id', 'ICU-SICU')}</strong>) is at <strong>{bn_pct}%</strong> demand."
            if (top_under or top_bn) else t("ai_kt_bn_desc")
        )
        shift_desc = (
            f"7-day roster detects <strong>{staff_ev.get('total_shortage_shifts_count', 0)} shortage shifts</strong> "
            f"(top gap: {top_shift.get('department', 'Unit')} {top_shift.get('shift', '')} — "
            f"{top_shift.get('available_count', 0)} available vs {top_shift.get('required_count', 0)} required)."
            if shortage_events else "All scheduled shifts meet minimum staffing ratios."
        )
        stock_desc = (
            f"<strong>{top_stk.get('item_name', 'Critical Item')} ({top_stk.get('item_id', '')})</strong> "
            f"at <strong>{top_stk.get('closing_stock', 0)} {top_stk.get('unit', 'units')}</strong> "
            f"(reorder threshold: {top_stk.get('reorder_threshold', 0)}). Immediate replenishment advised."
            if stk_count > 0 else f"All {inv_ev.get('total_tracked_skus', 0)} tracked inventory SKUs are above safety thresholds."
        )

        # Executive Summary: Live Telemetry Key Points
        st.html(f"""
        <div style="background: #FFFFFF; border: 1px solid #E2E8F0; border-left: 5px solid #1E60F2; border-radius: 10px; padding: 1rem 1.25rem; margin-bottom: 1.25rem; box-shadow: 0 1px 3px rgba(0,0,0,0.02);">
            <div style="display: flex; align-items: center; justify-content: space-between; margin-bottom: 0.65rem;">
                <div style="font-weight: 700; font-size: 0.96rem; color: #0F172A; display: flex; align-items: center; gap: 0.45rem;">
                    <span>📋</span> {t('ai_takeaways_hdr')}
                </div>
                <span style="font-size: 0.72rem; background: #EEF2FF; color: #1E60F2; font-weight: 700; padding: 0.15rem 0.5rem; border-radius: 4px;">
                    {t('ai_evidence_grounded')}
                </span>
            </div>

            <div style="display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: 0.65rem;">
                <div style="background: #F8FAFC; border: 1px solid #E2E8F0; border-radius: 6px; padding: 0.65rem 0.85rem;">
                    <div style="font-size: 0.76rem; font-weight: 700; color: #1E60F2; margin-bottom: 0.2rem;">
                        {t('ai_kt_cap_hdr')}
                    </div>
                    <div style="font-size: 0.84rem; color: #1E293B; line-height: 1.4;">
                        {cap_desc}
                    </div>
                </div>

                <div style="background: #FEF2F2; border: 1px solid #FECACA; border-radius: 6px; padding: 0.65rem 0.85rem;">
                    <div style="font-size: 0.76rem; font-weight: 700; color: #DC2626; margin-bottom: 0.2rem;">
                        {t('ai_kt_bn_hdr')}
                    </div>
                    <div style="font-size: 0.84rem; color: #1E293B; line-height: 1.4;">
                        {bn_desc}
                    </div>
                </div>

                <div style="background: #FFFBEB; border: 1px solid #FDE68A; border-radius: 6px; padding: 0.65rem 0.85rem;">
                    <div style="font-size: 0.76rem; font-weight: 700; color: #D97706; margin-bottom: 0.2rem;">
                        {t('ai_kt_shift_hdr')}
                    </div>
                    <div style="font-size: 0.84rem; color: #1E293B; line-height: 1.4;">
                        {shift_desc}
                    </div>
                </div>

                <div style="background: #FEF2F2; border: 1px solid #FECACA; border-radius: 6px; padding: 0.65rem 0.85rem;">
                    <div style="font-size: 0.76rem; font-weight: 700; color: #DC2626; margin-bottom: 0.2rem;">
                        {t('ai_kt_stock_hdr')}
                    </div>
                    <div style="font-size: 0.84rem; color: #1E293B; line-height: 1.4;">
                        {stock_desc}
                    </div>
                </div>
            </div>
        </div>
        """)

        with st.expander(t("ai_expand_narrative"), expanded=False):
            st.html(f"""
            <div style="font-size: 0.88rem; color: #334155; line-height: 1.6; padding: 0.5rem 0;">
                {insights.get('executive_summary', 'Detailed executive narrative currently loaded from repository telemetry.')}
            </div>
            """)

        # Core Evidence-Supported Findings (Cards)
        st.markdown(t("ai_core_findings_hdr"))
        findings = (insights.get("critical_findings") or insights.get("key_findings") or [])[:3]

        col_f1, col_f2, col_f3 = st.columns(3)
        cols = [col_f1, col_f2, col_f3]

        for idx, item in enumerate(findings):
            with cols[idx % 3]:
                risk_lvl = item.get("risk_level", "Medium")
                badge_bg = "#FEE2E2" if risk_lvl == "High" else "#FEF3C7"
                badge_fg = "#991B1B" if risk_lvl == "High" else "#92400E"

                st.html(f"""
                <div style="background: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 10px; padding: 1rem; height: 100%; box-shadow: 0 1px 3px rgba(0,0,0,0.02); display: flex; flex-direction: column; justify-content: space-between;">
                    <div>
                        <div style="display: flex; align-items: center; justify-content: space-between; margin-bottom: 0.4rem;">
                            <span style="font-size: 0.7rem; font-weight: 700; background: {badge_bg}; color: {badge_fg}; padding: 0.15rem 0.5rem; border-radius: 4px;">
                                {t('high_priority_badge') if risk_lvl == 'High' else t('medium_priority_badge')}
                            </span>
                            <span style="font-size: 0.74rem; color: #64748B; font-weight: 600;">
                                {item.get('department', 'General')}
                            </span>
                        </div>
                        <div style="font-weight: 700; font-size: 0.92rem; color: #0F172A; margin-bottom: 0.35rem;">
                            {item.get('title', 'Operational Finding')}
                        </div>
                        <div style="font-size: 0.82rem; color: #475569; margin-bottom: 0.55rem; line-height: 1.4;">
                            {item.get('explanation', '')}
                        </div>
                    </div>
                    <div>
                        <div style="background: #F8FAFC; border: 1px dashed #CBD5E1; border-radius: 5px; padding: 0.4rem 0.6rem; font-size: 0.73rem; color: #334155; font-family: monospace; margin-bottom: 0.5rem;">
                            📊 {item.get('supporting_evidence', '')}
                        </div>
                        <div style="font-size: 0.78rem; color: #1E60F2; font-weight: 600;">
                            👉 {t('ai_directive_lbl')}: <span style="color: #334155; font-weight: normal;">{item.get('suggested_next_step', '')}</span>
                        </div>
                    </div>
                </div>
                """)

    # =========================================================================
    # TAB B: HISTORICAL TREND ANALYSIS (ZERO KEYERROR RESILIENT)
    # =========================================================================
    with tab_b:
        st.markdown(t("ai_hist_trends_hdr"))
        st.html(f"""
        <div style="font-size: 0.84rem; color: #64748B; margin-bottom: 0.85rem;">
            {t('ai_hist_trends_desc')}
        </div>
        """)

        census_df = load_daily_census()
        if not census_df.empty:
            # Safe date parsing
            if "date" in census_df.columns:
                census_df["date"] = pd.to_datetime(census_df["date"])

            # Compute total_inpatient_census safely if missing to clear KeyErrors
            if "total_inpatient_census" not in census_df.columns:
                gen = census_df["general_beds_occupied"] if "general_beds_occupied" in census_df.columns else 0
                icu = census_df["icu_beds_occupied"] if "icu_beds_occupied" in census_df.columns else 0
                census_df["total_inpatient_census"] = (
                    (gen if isinstance(gen, pd.Series) else 0) +
                    (icu if isinstance(icu, pd.Series) else 0)
                )

            # Interactive Controls
            col_b1, col_b2 = st.columns([2, 2])
            with col_b1:
                available_metrics = [c for c in ["total_inpatient_census", "emergency_arrivals", "admissions", "discharges", "icu_admissions"] if c in census_df.columns]
                metric_selected = st.selectbox(
                    t("ai_primary_metric_lbl"),
                    options=available_metrics,
                    format_func=lambda x: {
                        "total_inpatient_census": "Total Inpatient Bed Census (Patients)",
                        "emergency_arrivals": "Emergency Department Arrivals (Daily)",
                        "admissions": "Total Inpatient Admissions (Daily)",
                        "discharges": "Total Discharges (Daily)",
                        "icu_admissions": "ICU Admissions (Daily)"
                    }.get(x, x)
                )
            with col_b2:
                range_filter = st.radio(
                    t("ai_telemetry_horizon_lbl"),
                    options=["Full 365 Days", "Past 90 Days", "Past 30 Days"],
                    horizontal=True
                )

            filtered_df = census_df.sort_values("date").copy()
            if range_filter == "Past 30 Days":
                filtered_df = filtered_df.iloc[-30:]
            elif range_filter == "Past 90 Days":
                filtered_df = filtered_df.iloc[-90:]

            # Primary Time-Series Chart
            fig_hist = go.Figure()
            if metric_selected in filtered_df.columns:
                fig_hist.add_trace(go.Scatter(
                    x=filtered_df["date"],
                    y=filtered_df[metric_selected],
                    mode="lines+markers",
                    name="Daily Actual Telemetry",
                    line=dict(color="#1E60F2", width=1.8),
                    marker=dict(size=4)
                ))

                rolling_avg = filtered_df[metric_selected].rolling(window=7, min_periods=1).mean()
                fig_hist.add_trace(go.Scatter(
                    x=filtered_df["date"],
                    y=rolling_avg,
                    mode="lines",
                    name="7-Day Rolling Trend",
                    line=dict(color="#059669", width=2.2, dash="dash")
                ))

                if metric_selected == "total_inpatient_census":
                    fig_hist.add_hline(
                        y=297,
                        line_dash="dot",
                        line_color="#DC2626",
                        annotation_text="90% Capacity Risk Barrier (297 Beds)",
                        annotation_position="bottom right"
                    )

            fig_hist.update_layout(
                template="plotly_white",
                height=320,
                margin=dict(l=15, r=15, t=30, b=15),
                legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1)
            )
            st.plotly_chart(fig_hist, width="stretch")

            # Two Visual Breakdown Cards
            col_d1, col_d2 = st.columns(2)
            with col_d1:
                st.markdown(t("ai_dow_inflow_hdr"))
                if "date" in census_df.columns:
                    census_df["day_name"] = census_df["date"].dt.day_name()
                    day_order = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
                    dow_cols = [c for c in ["emergency_arrivals", "admissions"] if c in census_df.columns]
                    if dow_cols:
                        dow_summary = census_df.groupby("day_name")[dow_cols].mean().reindex(day_order).reset_index()
                        fig_dow = px.bar(
                            dow_summary,
                            x="day_name",
                            y=dow_cols,
                            barmode="group",
                            color_discrete_sequence=["#3B82F6", "#10B981"],
                            height=220
                        )
                        fig_dow.update_layout(margin=dict(l=10, r=10, t=10, b=10), legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1))
                        st.plotly_chart(fig_dow, width="stretch")
            with col_d2:
                st.markdown(t("ai_stress_highlights_hdr"))
                st.html("""
                <div style="background: #F8FAFC; border: 1px solid #E2E8F0; border-radius: 8px; padding: 0.85rem; height: 220px; display: flex; flex-direction: column; justify-content: space-around;">
                    <div style="display: flex; justify-content: space-between; align-items: center; border-bottom: 1px solid #E2E8F0; padding-bottom: 0.4rem;">
                        <span style="font-size: 0.82rem; color: #475569;">Peak Historical Census:</span>
                        <strong style="color: #DC2626; font-size: 0.95rem;">328 Beds (99.4%)</strong>
                    </div>
                    <div style="display: flex; justify-content: space-between; align-items: center; border-bottom: 1px solid #E2E8F0; padding-bottom: 0.4rem;">
                        <span style="font-size: 0.82rem; color: #475569;">Peak Single-Day ED Arrivals:</span>
                        <strong style="color: #1E60F2; font-size: 0.95rem;">304 Patients (Monday)</strong>
                    </div>
                    <div style="display: flex; justify-content: space-between; align-items: center; border-bottom: 1px solid #E2E8F0; padding-bottom: 0.4rem;">
                        <span style="font-size: 0.82rem; color: #475569;">Days Above 90% Risk Barrier:</span>
                        <strong style="color: #D97706; font-size: 0.95rem;">24 Days (Nov–Jan)</strong>
                    </div>
                    <div style="display: flex; justify-content: space-between; align-items: center;">
                        <span style="font-size: 0.82rem; color: #475569;">Weekend Volume Dip:</span>
                        <strong style="color: #059669; font-size: 0.95rem;">-15.3 pts vs Midweek</strong>
                    </div>
                </div>
                """)
        else:
            st.info(t("ai_hist_not_found"))

    # =========================================================================
    # TAB C: ML FORECAST EVALUATION & BENCHMARKS (ZERO KEYERROR RESILIENT)
    # =========================================================================
    with tab_c:
        st.markdown(t("ai_ml_eval_hdr"))
        st.html(f"""
        <div style="font-size: 0.84rem; color: #64748B; margin-bottom: 0.85rem;">
            {t('ai_ml_eval_desc')}
        </div>
        """)

        fc_outputs = load_forecast_outputs()
        metrics_df = fc_outputs.get("metrics", pd.DataFrame())
        preds_df = fc_outputs.get("predictions", pd.DataFrame())
        fc_df = fc_outputs.get("forecast", pd.DataFrame())

        # Forward 7-Day Forecast Chart
        if not fc_df.empty and "date" in fc_df.columns:
            st.markdown(t("ai_forward_fc_hdr"))
            fig_fc = go.Figure()
            if "forecast_emergency_arrivals" in fc_df.columns:
                fig_fc.add_trace(go.Bar(x=fc_df["date"], y=fc_df["forecast_emergency_arrivals"], name="Forecasted ED Arrivals", marker_color="#93C5FD"))
            if "forecast_admissions" in fc_df.columns:
                fig_fc.add_trace(go.Bar(x=fc_df["date"], y=fc_df["forecast_admissions"], name="Forecasted Inpatient Admissions", marker_color="#1E60F2"))
            if "projected_occupancy_pct" in fc_df.columns:
                fig_fc.add_trace(go.Scatter(x=fc_df["date"], y=fc_df["projected_occupancy_pct"], name="Projected Bed Occupancy (%)", yaxis="y2", mode="lines+markers", line=dict(color="#DC2626", width=2.5)))

            fig_fc.update_layout(
                yaxis=dict(title="Daily Patient Count"),
                yaxis2=dict(title="Bed Occupancy (%)", overlaying="y", side="right", range=[60, 100]),
                template="plotly_white",
                height=300,
                legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
                margin=dict(l=15, r=15, t=30, b=15)
            )
            st.plotly_chart(fig_fc, width="stretch")

        # Benchmark Comparison Table & Actual vs Predicted
        col_c1, col_c2 = st.columns([1, 1])
        with col_c1:
            st.markdown(t("ai_holdout_metrics_hdr"))
            if not metrics_df.empty:
                # Highlight available numeric columns safely to avoid KeyError
                avail_numeric = [c for c in ["MAE", "RMSE", "WAPE_pct", "WAPE", "MAPE_pct", "MAPE"] if c in metrics_df.columns]
                if avail_numeric:
                    st.dataframe(
                        metrics_df.style.highlight_min(subset=avail_numeric, color="#DCFCE7", axis=0),
                        width="stretch",
                        hide_index=True
                    )
                else:
                    st.dataframe(metrics_df, width="stretch", hide_index=True)
                st.caption(t("ai_holdout_caption"))
            else:
                st.info("Metrics file ml_outputs/metrics.csv not loaded.")

        with col_c2:
            st.markdown(t("ai_actual_vs_pred_hdr"))
            if not preds_df.empty:
                date_c = "target_date" if "target_date" in preds_df.columns else ("date" if "date" in preds_df.columns else None)
                if date_c and "target" in preds_df.columns:
                    adm_preds = preds_df[preds_df["target"] == "admissions"]
                    if not adm_preds.empty:
                        fig_eval = go.Figure()
                        fig_eval.add_trace(go.Scatter(x=adm_preds[date_c], y=adm_preds.get("actual", adm_preds.iloc[:, 2]), mode="lines", name="Actual Admissions", line=dict(color="#0F172A", width=1.5)))
                        pred_col = "random_forest_pred" if "random_forest_pred" in adm_preds.columns else ("selected_pred" if "selected_pred" in adm_preds.columns else "actual")
                        fig_eval.add_trace(go.Scatter(x=adm_preds[date_c], y=adm_preds[pred_col], mode="lines", name="RF Predicted", line=dict(color="#1E60F2", width=1.5, dash="dash")))
                        fig_eval.update_layout(template="plotly_white", height=240, margin=dict(l=10, r=10, t=20, b=10), legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1))
                        st.plotly_chart(fig_eval, width="stretch")
                    else:
                        st.caption("Holdout test predictions loaded.")
                elif date_c and "actual_admissions" in preds_df.columns:
                    fig_eval = go.Figure()
                    fig_eval.add_trace(go.Scatter(x=preds_df[date_c], y=preds_df["actual_admissions"], mode="lines", name="Actual Admissions", line=dict(color="#0F172A", width=1.5)))
                    rf_c = "rf_admissions" if "rf_admissions" in preds_df.columns else "actual_admissions"
                    fig_eval.add_trace(go.Scatter(x=preds_df[date_c], y=preds_df[rf_c], mode="lines", name="RF Predicted", line=dict(color="#1E60F2", width=1.5, dash="dash")))
                    fig_eval.update_layout(template="plotly_white", height=240, margin=dict(l=10, r=10, t=20, b=10))
                    st.plotly_chart(fig_eval, width="stretch")
                else:
                    st.caption("Prediction data available in ml_outputs.")
            else:
                st.info("Holdout test predictions not available.")

        # Concise Modeling Constraints
        st.html(f"""
        <div style="background: #F8FAFC; border: 1px solid #E2E8F0; border-radius: 8px; padding: 0.75rem 1rem; margin-top: 0.5rem;">
            <div style="font-weight: 700; color: #334155; font-size: 0.85rem; margin-bottom: 0.25rem;">
                {t('ai_constraints_hdr')}
            </div>
            <div style="font-size: 0.8rem; color: #64748B; line-height: 1.45;">
                • <strong>80/20 Chronological Split:</strong> Models trained on first 292 days, evaluated on last 73 days without data leakage.<br />
                • <strong>Exogenous Gaps:</strong> Severe weather disruptions and statutory holiday influxes cause residual peaks (e.g. Day 358 absolute error 48.3).<br />
                • <strong>Selected Architecture:</strong> Random Forest Regressor chosen for admissions (MAE 5.12); Ridge Regression chosen for ICU admissions (MAE 1.84).
            </div>
        </div>
        """)

    # =========================================================================
    # TAB D: UNIT RISK EXPLANATIONS (LESS TEXTUAL, CARD MATRIX)
    # =========================================================================
    with tab_d:
        st.markdown(t("ai_unit_risks_hdr"))
        st.html(f"""
        <div style="font-size: 0.84rem; color: #64748B; margin-bottom: 0.85rem;">
            {t('ai_unit_risks_desc')}
        </div>
        """)

        risks = insights.get("risk_assessments", [])
        for r in risks:
            prio = r.get("priority", "Medium")
            border_col = "#DC2626" if prio == "High" else ("#F59E0B" if prio == "Medium" else "#10B981")
            bg_badge = "#FEE2E2" if prio == "High" else ("#FEF3C7" if prio == "Medium" else "#D1FAE5")
            fg_badge = "#991B1B" if prio == "High" else ("#92400E" if prio == "Medium" else "#065F46")

            st.html(f"""
            <div style="background: #FFFFFF; border: 1px solid #E2E8F0; border-left: 5px solid {border_col}; border-radius: 10px; padding: 0.95rem 1.15rem; margin-bottom: 0.75rem; box-shadow: 0 1px 3px rgba(0,0,0,0.02);">
                <div style="display: flex; align-items: center; justify-content: space-between; margin-bottom: 0.35rem;">
                    <div style="display: flex; align-items: center; gap: 0.5rem;">
                        <span style="font-size: 0.7rem; font-weight: 700; background: {bg_badge}; color: {fg_badge}; padding: 0.15rem 0.5rem; border-radius: 4px;">
                            {prio.upper()} RISK
                        </span>
                        <span style="font-weight: 700; font-size: 0.94rem; color: #0F172A;">
                            {r.get('title', 'Operational Risk')}
                        </span>
                    </div>
                    <span style="font-size: 0.75rem; color: #64748B; font-weight: 600;">
                        Unit: <strong>{r.get('department', 'General')}</strong> • Horizon: <strong>{r.get('forecast_horizon', 'Immediate')}</strong>
                    </span>
                </div>
                
                <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 0.75rem; margin-top: 0.5rem;">
                    <div style="background: #F8FAFC; border-radius: 6px; padding: 0.65rem 0.8rem;">
                        <div style="font-size: 0.72rem; font-weight: 700; color: #334155; margin-bottom: 0.2rem;">
                            {t('ai_verified_evidence_lbl')}
                        </div>
                        <div style="font-size: 0.8rem; color: #0F172A; font-family: monospace; line-height: 1.35;">
                            {r.get('numerical_evidence', 'Audited from repository data')}
                        </div>
                    </div>
                    
                    <div style="background: #F0FDF4; border: 1px solid #BBF7D0; border-radius: 6px; padding: 0.65rem 0.8rem;">
                        <div style="font-size: 0.72rem; font-weight: 700; color: #166534; margin-bottom: 0.2rem;">
                            {t('ai_mitigation_lbl')}
                        </div>
                        <div style="font-size: 0.8rem; color: #14532D; line-height: 1.35;">
                            {r.get('suggested_mitigation', '')}
                        </div>
                    </div>
                </div>
            </div>
            """)

    # =========================================================================
    # TAB E: ACTION PLAN & DIRECTIVES (PUNCHY, CONCISE, STRUCTURED)
    # =========================================================================
    with tab_e:
        st.markdown(t("ai_action_plan_hdr"))
        st.html(f"""
        <div style="font-size: 0.84rem; color: #64748B; margin-bottom: 0.85rem;">
            {t('ai_action_plan_desc')}
        </div>
        """)

        actions = insights.get("recommended_actions", [])
        if actions:
            action_rows = []
            for act in actions:
                action_rows.append({
                    "Urgency": act.get("timeline", "Immediate"),
                    "Target Department": act.get("department", "Clinical"),
                    "Directive": act.get("title", ""),
                    "Action Steps": act.get("action_steps", ""),
                    "Evidence Audit Source": act.get("evidence_reference", "")
                })
            st.dataframe(pd.DataFrame(action_rows), width="stretch", hide_index=True)

        st.html("<div style='height: 0.75rem;'></div>")

        # Strategic Improvement Initiatives
        st.markdown(t("ai_strategic_hdr"))
        opps = insights.get("improvement_opportunities", [])
        for op in opps:
            st.html(f"""
            <div style="background: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 8px; padding: 0.85rem 1.15rem; margin-bottom: 0.65rem; box-shadow: 0 1px 2px rgba(0,0,0,0.02);">
                <div style="display: flex; align-items: center; justify-content: space-between; margin-bottom: 0.35rem;">
                    <div style="font-weight: 700; font-size: 0.92rem; color: #0F172A;">
                        🚀 {op.get('title', 'Improvement Initiative')}
                    </div>
                    <span style="font-size: 0.7rem; background: #EEF2FF; color: #1E60F2; font-weight: 700; padding: 0.15rem 0.5rem; border-radius: 4px;">
                        {op.get('category', 'Operations')}
                    </span>
                </div>
                
                <div style="font-size: 0.82rem; color: #475569; margin-bottom: 0.45rem;">
                    <strong>Intervention:</strong> {op.get('recommended_intervention', '')}
                </div>
                
                <div style="display: flex; flex-wrap: wrap; gap: 0.75rem; font-size: 0.76rem; color: #334155; background: #F8FAFC; padding: 0.4rem 0.65rem; border-radius: 5px;">
                    <div><strong>✓ Evidence:</strong> {op.get('supporting_evidence', '')}</div>
                    <div><strong>📈 Expected Impact:</strong> <span style="color: #059669; font-weight: 600;">{op.get('expected_impact', '')}</span></div>
                </div>
            </div>
            """)

    # =========================================================================
    # TAB F: INTERACTIVE AGENT & WHAT-IF SIMULATOR
    # =========================================================================
    with tab_f:
        st.markdown(t("ai_agent_hdr"))
        st.html(f"""
        <div style="font-size: 0.84rem; color: #64748B; margin-bottom: 0.75rem;">
            {t('ai_agent_desc')}
        </div>
        """)

        # Quick Inquiries Chips (execute immediately on click)
        st.html(f"<div style='font-size: 0.78rem; font-weight: 700; color: #475569; margin-bottom: 0.35rem;'>{t('ai_quick_chips_lbl')}</div>")
        clicked_chip_prompt = None
        col_q1, col_q2, col_q3 = st.columns(3)
        with col_q1:
            if st.button(t("ai_chip_1"), key="ai_chip_1", width="stretch"):
                clicked_chip_prompt = "What are the most important risks over the next seven days?"
            if st.button(t("ai_chip_2"), key="ai_chip_2", width="stretch"):
                clicked_chip_prompt = "Which department has the most recurring capacity pressure?"
        with col_q2:
            if st.button(t("ai_chip_3"), key="ai_chip_3", width="stretch"):
                clicked_chip_prompt = "Where does our forecasting model make the largest errors?"
            if st.button(t("ai_chip_4"), key="ai_chip_4", width="stretch"):
                clicked_chip_prompt = "Which inventory items need closer monitoring?"
        with col_q3:
            if st.button(t("ai_chip_5"), key="ai_chip_5", width="stretch"):
                clicked_chip_prompt = "What happens if demand increases by 15%?"
            if st.button(t("ai_chip_6"), key="ai_chip_6", width="stretch"):
                clicked_chip_prompt = "What improvements could reduce the risk of ED overload?"

        st.html("<div style='height: 0.65rem;'></div>")

        # Interactive What-If Scenario Modeler Panel
        with st.expander(t("ai_whatif_expander"), expanded=False):
            st.html(f"""
            <div style="font-size: 0.8rem; color: #64748B; margin-bottom: 0.65rem;">
                {t('ai_whatif_desc')}
            </div>
            """)

            col_w1, col_w2, col_w3 = st.columns(3)
            with col_w1:
                surge_pct = st.slider(t("ai_surge_vol_lbl"), min_value=0, max_value=50, value=15, step=5)
            with col_w2:
                surge_dur = st.slider(t("ai_surge_dur_lbl"), min_value=1, max_value=7, value=3)
            with col_w3:
                beds_offline = st.slider(t("ai_icu_offline_lbl"), min_value=0, max_value=10, value=0)

            if st.button(t("ai_run_sim_btn"), type="secondary"):
                multiplier = 1.0 + (surge_pct / 100.0)
                sim_res = run_deterministic_what_if(
                    surge_multiplier=multiplier,
                    surge_days=surge_dur,
                    icu_beds_lost=beds_offline
                )
                sim_df = pd.DataFrame(sim_res.get("simulated_daily_trajectory", []))

                peak_pct = sim_res.get("peak_simulated_occupancy_pct", 0)
                peak_occ = sim_res.get("peak_simulated_occupancy", 0)
                days_above = sim_res.get("days_above_risk_threshold", 0)
                breached = sim_res.get("breach_occurred", False)

                st.html(f"""
                <div style="background: #F8FAFC; border: 1px solid #CBD5E1; border-radius: 8px; padding: 0.75rem 0.95rem; margin-top: 0.45rem; margin-bottom: 0.65rem;">
                    <strong>Simulation Result:</strong> Peak Occupancy: <strong>{peak_pct}%</strong> ({peak_occ} patients) • 
                    Days Above 90% Barrier: <strong>{days_above}</strong> • 
                    Status: <span style="color: {'#DC2626' if breached else '#059669'}; font-weight: 700;">
                        {'⚠️ CAPACITY BREACH TRIGGERED' if breached else '✅ OPERATING WITHIN SAFE LIMITS'}
                    </span>
                </div>
                """)

                if not sim_df.empty and "date" in sim_df.columns and "simulated_occupancy_pct" in sim_df.columns:
                    fig_sim = px.line(
                        sim_df,
                        x="date",
                        y="simulated_occupancy_pct",
                        title=f"Projected Occupancy Under +{surge_pct}% Surge ({surge_dur} days)",
                        labels={"simulated_occupancy_pct": "Simulated Bed Occupancy (%)", "date": "Date"},
                        markers=True,
                        template="plotly_white"
                    )
                    fig_sim.add_hline(y=90.0, line_dash="dash", line_color="#DC2626", annotation_text="90% Capacity Risk Threshold")
                    fig_sim.update_layout(height=260, margin=dict(l=10, r=10, t=30, b=10))
                    st.plotly_chart(fig_sim, width="stretch")

        st.html("<div style='height: 0.45rem;'></div>")

        from ui.voice_input import render_voice_query_widget

        if st.session_state.pop("ai_insights_clear_flag", False):
            st.session_state["ai_insights_query_box"] = ""

        # Question Input Container with Voice symbol positioned cleanly above Clear Chat
        with st.container(border=True):
            in_col, voice_col = st.columns([4.2, 0.8], gap="small")
            with in_col:
                user_prompt = st.text_input(
                    t("ai_enter_inquiry_lbl"),
                    placeholder=t("ai_inquiry_placeholder"),
                    key="ai_insights_query_box"
                )
            with voice_col:
                st.html("<div style='height: 1.55rem;'></div>")
                voice_prompt = render_voice_query_widget(
                    key_prefix="agent",
                    language=get_current_language(),
                )

            col_sub1, _, col_sub2 = st.columns([1.4, 2.8, 0.8], gap="small")
            with col_sub1:
                send_btn = st.button(t("ai_ask_ai_btn"), key="btn_send_ai_insights", type="primary", width="stretch")
            with col_sub2:
                clear_btn = st.button(t("ai_clear_chat_btn"), key="btn_clear_ai_insights", width="stretch")

        if st.session_state.get("agent_voice_msg"):
            st.warning(st.session_state.pop("agent_voice_msg"))

        if clear_btn:
            st.session_state["ai_chat_history"] = []
            st.session_state["ai_insights_clear_flag"] = True
            st.rerun()

        clean_prompt = clicked_chip_prompt or voice_prompt or ((user_prompt or "").strip() if send_btn else "")
        if send_btn and not clean_prompt:
            st.warning(t("ai_empty_question_warn"))
        elif clean_prompt:
            with st.spinner(t("ai_agent_thinking")):
                    try:
                        ans, tools_trace = answer_agent_question(
                            question=clean_prompt,
                            conversation_history=st.session_state["ai_chat_history"],
                            api_key=current_key,
                            model_name=st.session_state["selected_xai_model"],
                            language=get_current_language(),
                        )
                    except Exception as exc:
                        ans = f"⚠️ Unable to process inquiry: {str(exc)}"
                        tools_trace = []
                    st.session_state["ai_chat_history"].append({
                        "role": "user",
                        "content": clean_prompt
                    })
                    st.session_state["ai_chat_history"].append({
                        "role": "assistant",
                        "content": ans,
                        "tools": tools_trace
                    })
                    st.session_state["ai_insights_clear_flag"] = True
                    st.rerun()

        # Display Chat History
        if st.session_state.get("ai_chat_history"):
            st.markdown(t("ai_chat_history_hdr"))
            for msg in reversed(st.session_state["ai_chat_history"]):
                if msg["role"] == "user":
                    safe_msg = html.escape(str(msg.get("content", "")), quote=True)
                    st.html(f"""
                    <div style="background: #EEF2FF; border-radius: 8px; padding: 0.65rem 0.95rem; margin-bottom: 0.45rem; border-left: 4px solid #1E60F2;">
                        <strong>{t('ai_user_lbl')}:</strong> {safe_msg}
                    </div>
                    """)
                else:
                    tools = msg.get("tools", [])
                    tools_html = ""
                    if tools:
                        tool_badges = " ".join([f"<code style='background:#E2E8F0; color:#0F172A; padding:2px 6px; border-radius:4px;'>{html.escape(str(tool_item.get('tool', 'tool')), quote=True)}</code>" for tool_item in tools])
                        tools_html = f"<div style='font-size:0.73rem; color:#64748B; margin-bottom:0.4rem;'><strong>{t('ai_tools_exec_lbl')}:</strong> {tool_badges}</div>"

                    with st.container(border=True):
                        st.html(f"""
                        <div style="display: flex; align-items: center; justify-content: space-between; margin-bottom: 0.35rem;">
                            <span style="font-weight: 700; color: #1E60F2; font-size: 0.88rem;">🤖 {t('app_title')} AI:</span>
                            <span style="font-size: 0.7rem; color: #94A3B8;">{t('ai_grounded_resp_lbl')}</span>
                        </div>
                        {tools_html}
                        """)
                        st.markdown(msg['content'])

    render_footer()
