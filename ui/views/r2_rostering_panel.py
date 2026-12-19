"""
VitalOptima R2 UI Panel — 7-Day Nurse Roster Optimization (OR-Tools CP-SAT)
Generates rule-compliant 7-day schedules grounded in VitalOptima's existing
`staffing_roster` database table, runs an independent 7-rule auditor,
and provides interactive What-If staff count impact analysis.
"""
from __future__ import annotations

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from models.nurse_roster import (
    DEPT_NURSE_RATIOS,
    NurseRosterOptimizer,
    load_7day_forecast_demand,
    load_staff_pool_from_db,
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
            Generates a 7-day, 3-shift schedule from VitalOptima's existing <code>staffing_roster</code> database table,
            enforcing acuity ratios (ICU 1:1, ED 1:3, General Ward 1:5), &ge; 11h rest, &le; 40h/week, &ge; 2 days off,
            &le; 3 consecutive nights, and role/department eligibility — audited independently of the solver.
        </p>
    </div>
    """, unsafe_allow_html=True)

    # Load actual staff pool metadata from existing database (`staffing_roster` table)
    _, db_meta = load_staff_pool_from_db()
    db_counts = db_meta.get("department_counts", {"ICU": 30, "Emergency": 24, "General Ward": 28})

    with st.expander(
        f"🗄️ Staff Source: `{db_meta.get('table_used', 'staffing_roster')}` "
        f"({db_meta.get('total_eligible_staff', 0)} eligible nursing/ED FTEs from {db_meta.get('records_loaded', 0)} DB rows)",
        expanded=False,
    ):
        st.markdown(
            f"- **Eligible Roles Mapped:** {', '.join(db_meta.get('eligible_roles', []))}\n"
            f"- **Excluded Non-Nurse Roles:** {', '.join(db_meta.get('excluded_roles', []))}\n"
            f"- **DB Labor Rules:** Max `{db_meta.get('max_working_hours', 40)}h`/week · "
            f"Min `{db_meta.get('min_rest_hours', 11)}h` rest between shifts\n"
            f"- **Schema Note:** `staffing_roster` stores shift-level aggregate headcounts and lacks "
            f"individual columns (`{', '.join(db_meta.get('missing_fields', []))}`); slot-traceable IDs "
            f"(`SR-ICU-001`, `SR-ED-001`, `SR-GW-001`) are derived directly from DB counts without inventing personal names."
        )

    # Controls (defaulted to actual DB counts, adjustable for What-If)
    c1, c2, c3, c4, c5 = st.columns([1, 1, 1, 1, 1.2])
    with c1:
        icu_n = st.number_input("ICU Nurses (1:1)", min_value=5, max_value=150, value=int(db_counts["ICU"]), key="nr_icu")
    with c2:
        ed_n = st.number_input("ED Staff (1:3)", min_value=5, max_value=150, value=int(db_counts["Emergency"]), key="nr_ed")
    with c3:
        gw_n = st.number_input("Ward Nurses (1:5)", min_value=5, max_value=200, value=int(db_counts["General Ward"]), key="nr_gw")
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

    use_exact_db = (
        int(icu_n) == int(db_counts["ICU"])
        and int(ed_n) == int(db_counts["Emergency"])
        and int(gw_n) == int(db_counts["General Ward"])
    )

    with st.spinner("Solving 7-day nurse roster with OR-Tools CP-SAT..."):
        opt = NurseRosterOptimizer(time_limit_seconds=6.0)
        res = opt.solve(
            staff_counts=None if use_exact_db else staff_counts,
            float_nurses=int(float_n),
            surge_multiplier=float(surge),
            start_date=fc_start,
            forecast_daily_arrivals=fc_arrivals,
            use_db_staff=True,
        )

    aud = res["audit"]

    # KPI Row
    m1, m2, m3, m4, m5 = st.columns(5)
    with m1:
        st.metric("Solver Status", res["status"], delta=f"{res['solve_time_ms']:.0f} ms | CP-SAT")
    with m2:
        st.metric(
            "Rule Violations",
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
            "Allocated / Total Staff",
            f"{res['allocated_staff_count']} / {res['total_nurses']}",
            delta=f"{res['unassigned_staff_count']} reserve/unassigned",
        )
    with m5:
        st.metric(
            "Avg Weekly Hours",
            f"{aud['avg_weekly_hours']:.1f}h",
            delta=f"{aud['utilization_pct']:.1f}% of 40h cap",
        )

    # Rule Audit Panel
    st.markdown("#### Independent Rule Check Audit (Zero Solver Trust)")
    checks_df = pd.DataFrame(aud["rule_checks"])
    st.dataframe(checks_df, width="stretch", hide_index=True)

    # Tabs: Roster / Shift Coverage / What-If
    sub_tab_roster, sub_tab_cov, sub_tab_whatif = st.tabs([
        "📅 Generated 7-Day Roster",
        "📊 Shift Coverage & Ratios",
        "🎛️ What-If Staff Count Impact",
    ])

    with sub_tab_roster:
        f1, f2, f3, f4 = st.columns(4)
        with f1:
            dept_filter = st.selectbox(
                "Department:",
                options=["All Departments"] + list(DEPT_NURSE_RATIOS.keys()) + (["Float Pool"] if float_n > 0 else []),
                key="nr_dept_filter",
            )
        with f2:
            staff_query = st.text_input("Staff ID / Name:", placeholder="e.g. SR-ICU-001", key="nr_staff_search").strip().lower()
        with f3:
            shift_filter = st.selectbox("Works Shift:", options=["All Shifts", "Morning", "Evening", "Night", "OFF"], key="nr_shift_filter")
        with f4:
            status_filter = st.selectbox("Assignment Status:", options=["All Staff", "Assigned (>0 shifts)", "Unassigned (0 shifts)"], key="nr_assign_filter")

        rdf = res["roster_df"].copy()
        day_cols = res["day_labels"]

        if dept_filter != "All Departments" and not rdf.empty:
            rdf = rdf[rdf["Department"] == dept_filter]
        if staff_query and not rdf.empty:
            mask = rdf["Staff ID"].str.lower().str.contains(staff_query, na=False) | rdf["Staff Name"].str.lower().str.contains(staff_query, na=False)
            rdf = rdf[mask]
        if shift_filter != "All Shifts" and not rdf.empty and day_cols:
            has_shift = rdf[day_cols].apply(lambda col: col.astype(str).str.startswith(shift_filter)).any(axis=1)
            rdf = rdf[has_shift]
        if status_filter == "Assigned (>0 shifts)" and not rdf.empty:
            rdf = rdf[rdf["Shifts"] > 0]
        elif status_filter == "Unassigned (0 shifts)" and not rdf.empty:
            rdf = rdf[rdf["Shifts"] == 0]

        styled = rdf.style.map(_style_shift_cell, subset=day_cols) if not rdf.empty and day_cols else rdf
        st.dataframe(styled, width="stretch", hide_index=True, height=380)

        if res["unassigned_staff_count"] > 0:
            with st.expander(f"ℹ️ Unassigned / Reserve Staff ({res['unassigned_staff_count']} eligible staff with 0 shifts)", expanded=False):
                un_df = res["roster_df"][res["roster_df"]["Shifts"] == 0][["Staff ID", "Staff Name", "Department", "Role"]]
                st.dataframe(un_df, width="stretch", hide_index=True)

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
        st.markdown("#### What-If: Adjust Staff Count & Measure Coverage Impact")
        total_current = sum(staff_counts.values())
        delta_staff = st.slider(
            "Change Total Nurse Headcount (relative to current pool):",
            min_value=-max(24, total_current - 30),
            max_value=20,
            value=-min(150, max(12, total_current - 65)),
            step=5,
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
