"""
VitalOptima R2 UI Panel — 7-Day Nurse Roster Optimization (OR-Tools CP-SAT)
Generates rule-compliant 7-day schedules, runs an independent 7-rule auditor,
and provides interactive What-If staff count impact analysis.
"""
from __future__ import annotations

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from models.nurse_roster import (
    DEFAULT_STAFF_COUNTS,
    DEPT_NURSE_RATIOS,
    NurseRosterOptimizer,
    load_7day_forecast_demand,
    run_staff_what_if,
    sweep_staff_counts,
)


@st.cache_data(show_spinner=False)
def _cached_sweep(icu: int, ed: int, gw: int, float_n: int, surge: float) -> pd.DataFrame:
    return sweep_staff_counts(
        base_staff_counts={"ICU": icu, "Emergency": ed, "General Ward": gw},
        deltas=(-24, -18, -12, -6, 0, 6, 12),
        float_nurses=float_n,
        surge_multiplier=surge,
        time_limit_seconds=5.0,
    )


def _style_shift_cell(val: object) -> str:
    s = str(val)
    if s.startswith("Morning"):
        return "background-color: #DBEAFE; color: #1E40AF; font-weight: 600;"
    if s.startswith("Evening"):
        return "background-color: #FEF3C7; color: #92400E; font-weight: 600;"
    if s.startswith("Night"):
        return "background-color: #EDE9FE; color: #5B21B6; font-weight: 600;"
    if s == "OFF":
        return "background-color: #F8FAFC; color: #94A3B8;"
    return ""


def render_r2_rostering_panel() -> None:
    st.markdown("""
    <div style="background: #F8FAFC; border: 1px solid #E2E8F0; border-radius: 12px; padding: 1.1rem 1.35rem; margin-bottom: 1rem;">
        <h3 style="color: #0F172A; font-weight: 800; font-size: 1.2rem; margin: 0 0 0.25rem 0;">
            👩‍⚕️ 7-Day Nurse Roster Optimization (Google OR-Tools CP-SAT)
        </h3>
        <p style="color: #64748B; font-size: 0.88rem; margin: 0; line-height: 1.45;">
            Generates a 7-day, 3-shift schedule enforcing nurse-to-patient acuity ratios (ICU 1:1, ED 1:3, General Ward 1:5),
            &ge; 11h rest between shifts, &le; 40h/week, &ge; 2 days off, &le; 3 consecutive nights, and department certifications —
            audited independently of the solver.
        </p>
    </div>
    """, unsafe_allow_html=True)

    # Controls
    c1, c2, c3, c4, c5 = st.columns([1, 1, 1, 1, 1.2])
    with c1:
        icu_n = st.number_input("ICU Nurses (1:1)", min_value=5, max_value=60, value=DEFAULT_STAFF_COUNTS["ICU"], key="nr_icu")
    with c2:
        ed_n = st.number_input("ED Nurses (1:3)", min_value=5, max_value=60, value=DEFAULT_STAFF_COUNTS["Emergency"], key="nr_ed")
    with c3:
        gw_n = st.number_input("Ward Nurses (1:5)", min_value=5, max_value=60, value=DEFAULT_STAFF_COUNTS["General Ward"], key="nr_gw")
    with c4:
        float_n = st.number_input("Float Nurses", min_value=0, max_value=20, value=0, key="nr_float")
    with c5:
        surge = st.select_slider(
            "Demand Surge",
            options=[0.85, 1.0, 1.15, 1.3],
            value=1.0,
            format_func=lambda x: f"{int(x * 100)}%" + (" (Baseline)" if x == 1.0 else ""),
            key="nr_surge",
        )

    staff_counts = {"ICU": int(icu_n), "Emergency": int(ed_n), "General Ward": int(gw_n)}
    fc_demand = load_7day_forecast_demand()
    use_fc = st.checkbox(
        f"Drive shift demand from 7-day forecast ({fc_demand['source']}; "
        f"Morning {fc_demand['shift_shares']['Morning']*100:.0f}% / "
        f"Evening {fc_demand['shift_shares']['Evening']*100:.0f}% / "
        f"Night {fc_demand['shift_shares']['Night']*100:.0f}% via DIURNAL_WEIGHTS_24H)",
        value=True,
        key="nr_use_forecast",
    )
    fc_arrivals = fc_demand["daily_ed_arrivals"] if use_fc else None
    fc_start = fc_demand["start_date"] if use_fc else None

    # Solve current configuration
    with st.spinner("Solving 7-day nurse roster with OR-Tools CP-SAT..."):
        opt = NurseRosterOptimizer(time_limit_seconds=6.0)
        res = opt.solve(
            staff_counts=staff_counts,
            float_nurses=int(float_n),
            surge_multiplier=float(surge),
            start_date=fc_start,
            forecast_daily_arrivals=fc_arrivals,
        )

    aud = res["audit"]

    # KPI Row
    m1, m2, m3, m4 = st.columns(4)
    with m1:
        st.metric(
            "Solver Status",
            res["status"],
            delta=f"{res['solve_time_ms']:.0f} ms | CP-SAT",
        )
    with m2:
        st.metric(
            "Rule Violations (Total)",
            aud["total_violations"],
            delta="ZERO VIOLATIONS" if aud["zero_violations"] else f"{aud['labor_rule_violations']} labor | {aud['ratio_shortfall_slots']} ratio",
            delta_color="normal" if aud["zero_violations"] else "inverse",
        )
    with m3:
        st.metric(
            "Shift Ratio Coverage",
            f"{aud['nurse_shift_coverage_pct']:.1f}%",
            delta=f"{aud['slots_compliant']}/{aud['total_slots']} slots OK",
            delta_color="normal" if aud["ratio_shortfall_slots"] == 0 else "inverse",
        )
    with m4:
        st.metric(
            "Avg Weekly Hours / Nurse",
            f"{aud['avg_weekly_hours']:.1f}h",
            delta=f"{aud['utilization_pct']:.1f}% of 40h cap",
        )

    # Rule Audit Panel
    st.markdown("#### Independent Rule Check Audit (Zero Solver Trust)")
    checks_df = pd.DataFrame(aud["rule_checks"])
    st.dataframe(checks_df, width="stretch", hide_index=True)

    # Generated 7-day Roster Table
    sub_tab_roster, sub_tab_cov, sub_tab_whatif = st.tabs([
        "📅 Generated 7-Day Roster",
        "📊 Shift Coverage & Ratios",
        "🎛️ What-If Staff Count Impact",
    ])

    with sub_tab_roster:
        dept_filter = st.selectbox(
            "Filter by Department:",
            options=["All Departments"] + list(DEPT_NURSE_RATIOS.keys()) + (["Float Pool"] if float_n > 0 else []),
            key="nr_dept_filter",
        )
        rdf = res["roster_df"].copy()
        if dept_filter != "All Departments" and not rdf.empty:
            rdf = rdf[rdf["Department"] == dept_filter]

        day_cols = res["day_labels"]
        styled = rdf.style.map(_style_shift_cell, subset=day_cols) if not rdf.empty and day_cols else rdf
        st.dataframe(styled, width="stretch", hide_index=True, height=380)
        st.download_button(
            "⬇️ Download 7-Day Roster CSV",
            data=res["roster_df"].to_csv(index=False).encode("utf-8"),
            file_name="vitaloptima_7day_nurse_roster.csv",
            mime="text/csv",
            key="nr_download_csv",
        )

    with sub_tab_cov:
        cdf = res["coverage_df"]
        st.dataframe(cdf, width="stretch", hide_index=True, height=360)

        # Bar chart comparing required vs assigned nurse-shifts by department
        agg = cdf.groupby("Department", as_index=False)[["Required", "Assigned", "Shortfall"]].sum()
        fig_cov = go.Figure()
        fig_cov.add_trace(go.Bar(x=agg["Department"], y=agg["Required"], name="Required Nurse-Shifts", marker_color="#94A3B8"))
        fig_cov.add_trace(go.Bar(x=agg["Department"], y=agg["Assigned"], name="Assigned Nurse-Shifts", marker_color="#2563EB"))
        if (agg["Shortfall"] > 0).any():
            fig_cov.add_trace(go.Bar(x=agg["Department"], y=agg["Shortfall"], name="Shortfall", marker_color="#DC2626"))
        fig_cov.update_layout(
            barmode="group", height=280, margin=dict(l=30, r=20, t=20, b=30),
            paper_bgcolor="#FFFFFF", plot_bgcolor="#FFFFFF",
            yaxis=dict(title="7-Day Nurse-Shifts", gridcolor="#F1F5F9"),
            legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1.0),
        )
        st.plotly_chart(fig_cov, width="stretch", config={"displayModeBar": False})

    with sub_tab_whatif:
        st.markdown("#### What-If: Adjust Total Staff Count & Measure Coverage Impact")
        delta_staff = st.slider(
            "Change Total Nurse Headcount (relative to current settings):",
            min_value=-24,
            max_value=12,
            value=-12,
            step=2,
            key="nr_whatif_delta",
        )
        with st.spinner("Comparing baseline vs adjusted staffing via CP-SAT..."):
            wi = run_staff_what_if(
                base_staff_counts=staff_counts,
                staff_delta=int(delta_staff),
                float_nurses=int(float_n),
                surge_multiplier=float(surge),
                forecast_daily_arrivals=fc_arrivals,
                time_limit_seconds=5.0,
            )

        w1, w2, w3, w4, w5 = st.columns(5)
        with w1:
            st.metric("Previous Staff Count", wi["baseline"]["total_nurses"])
        with w2:
            st.metric("New Staff Count", wi["adjusted"]["total_nurses"], delta=f"{wi['delta_nurses']:+d} nurses")
        with w3:
            st.metric("Previous Coverage", f"{wi['baseline']['audit']['nurse_shift_coverage_pct']:.1f}%")
        with w4:
            st.metric(
                "New Coverage",
                f"{wi['adjusted']['audit']['nurse_shift_coverage_pct']:.1f}%",
                delta=f"{wi['delta_coverage_pp']:+.1f} pp",
                delta_color="normal" if wi["delta_coverage_pp"] >= 0 else "inverse",
            )
        with w5:
            uncov = wi["adjusted"]["audit"]["total_nurse_shortfall"]
            strict_feas = "FEASIBLE" if uncov == 0 else "INFEASIBLE (Hard Ratio)"
            st.metric(
                "Uncovered Positions",
                uncov,
                delta=f"{wi['adjusted']['status']} | {strict_feas}",
                delta_color="inverse" if uncov > 0 else "normal",
            )

        st.dataframe(wi["department_impact"], width="stretch", hide_index=True)

        # Sensitivity sweep curve
        st.markdown("##### Staff Count vs Coverage % & Shortfall Curve (CP-SAT Sweep)")
        sweep_df = _cached_sweep(int(icu_n), int(ed_n), int(gw_n), int(float_n), float(surge))
        fig_sw = go.Figure()
        fig_sw.add_trace(go.Scatter(
            x=sweep_df["Total Nurses"], y=sweep_df["Coverage (%)"],
            mode="lines+markers", name="Nurse-Shift Coverage (%)",
            line=dict(color="#2563EB", width=2.5), marker=dict(size=8),
        ))
        fig_sw.add_trace(go.Scatter(
            x=sweep_df["Total Nurses"], y=sweep_df["Slot Compliance (%)"],
            mode="lines+markers", name="Slots Meeting Ratio (%)",
            line=dict(color="#10B981", width=2.2, dash="dash"), marker=dict(size=7),
        ))
        fig_sw.add_vline(
            x=wi["adjusted"]["total_nurses"], line_dash="dot", line_color="#DC2626",
            annotation_text=f"What-If ({wi['adjusted']['total_nurses']})", annotation_position="top right",
        )
        fig_sw.add_hline(y=100, line_dash="dot", line_color="#94A3B8")
        fig_sw.update_layout(
            height=300, margin=dict(l=40, r=20, t=25, b=35),
            paper_bgcolor="#FFFFFF", plot_bgcolor="#FFFFFF",
            xaxis=dict(title="Total Certified Nurses", gridcolor="#F1F5F9"),
            yaxis=dict(title="Coverage / Compliance (%)", range=[0, 108], gridcolor="#F1F5F9"),
            legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1.0),
        )
        st.plotly_chart(fig_sw, width="stretch", config={"displayModeBar": False})
        st.dataframe(sweep_df, width="stretch", hide_index=True)
