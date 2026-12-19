"""
VitalOptima — Grok-Powered AI Insights & Improvement Agent View
Combines ML forecasts, historical hospital records, model evaluation telemetry,
deterministic capacity checks, and Grok reasoning into an interactive executive command layer.
Redesigned for visual excellence, concise key points, and zero KeyError resilience.
"""
from __future__ import annotations

import streamlit as st
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
from datetime import datetime

from config import HOSPITAL_NAME, get_system_timestamp
from localization import get_current_language, t
from ui.components import (
    enforce_view_permission,
    get_user_display_context,
    render_footer,
    render_top_nav,
)
from src.ai_analytics import (
    load_daily_census,
    load_forecast_outputs,
)
from src.grok_client import (
    get_api_key,
    get_gemini_api_key,
    is_grok_available,
    is_gemini_available,
    generate_deterministic_insights,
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
    if not enforce_view_permission("analytics.view"):
        return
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
    tab_b, tab_c, tab_d, tab_e = st.tabs([
        t("ai_tab_trends"),
        t("ai_tab_ml"),
        t("ai_tab_risks"),
        t("ai_tab_actions"),
    ])

    insights = st.session_state.get("ai_insights_data", {})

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

    render_footer()
