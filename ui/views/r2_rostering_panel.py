"""
VitalOptima R2 UI Panel — 7-Day Nurse Roster Optimization (OR-Tools CP-SAT)
Includes administrator-configurable Workforce Scheduling Policies (persisted in SQLite),
database-grounded staffing (`staffing_roster`), independent verification, and What-If analysis.
"""
from __future__ import annotations

import json
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from models.nurse_roster import (
    DEPT_NURSE_RATIOS,
    EmploymentCategoryPolicy,
    NurseRosterOptimizer,
    WorkforcePolicy,
    approve_nurse_roster,
    get_approved_roster_history,
    load_7day_forecast_demand,
    load_active_policy,
    load_staff_pool_from_db,
    record_roster_generation_audit,
    reset_active_policy,
    run_staff_what_if,
    save_active_policy,
    sweep_staff_counts,
    validate_workforce_policy,
)
from services.auth_service import get_current_user, has_permission
from ui.components import format_safe_ui_error, get_user_display_context
from localization import t, translate_value


@st.cache_data(show_spinner=False)
def _cached_sweep(icu: int, ed: int, gw: int, float_n: int, surge: float, policy_json: str) -> pd.DataFrame:
    pol = WorkforcePolicy.from_dict(json.loads(policy_json))
    return sweep_staff_counts(
        base_staff_counts={"ICU": icu, "Emergency": ed, "General Ward": gw},
        deltas=(-24, -18, -12, -6, 0, 6, 12),
        float_nurses=float_n,
        surge_multiplier=surge,
        time_limit_seconds=1.5,
        policy=pol,
    )


@st.cache_data(show_spinner=False)
def _cached_what_if(
    staff_counts_json: str,
    staff_delta: int,
    float_nurses: int,
    surge_multiplier: float,
    fc_arrivals_json: str,
    policy_json: str,
) -> dict:
    pol = WorkforcePolicy.from_dict(json.loads(policy_json))
    return run_staff_what_if(
        base_staff_counts=json.loads(staff_counts_json),
        staff_delta=int(staff_delta),
        float_nurses=int(float_nurses),
        surge_multiplier=float(surge_multiplier),
        forecast_daily_arrivals=json.loads(fc_arrivals_json),
        time_limit_seconds=2.0,
        policy=pol,
    )


@st.cache_data(show_spinner=False)
def _cached_primary_roster(
    staff_counts_json: str | None,
    float_nurses: int,
    surge_multiplier: float,
    start_date: str | None,
    fc_arrivals_json: str | None,
    policy_json: str,
    op_version: int,
    unavailable_leave_json: str | None = None,
) -> dict:
    pol = WorkforcePolicy.from_dict(json.loads(policy_json))
    opt = NurseRosterOptimizer(time_limit_seconds=6.0)
    return opt.solve(
        staff_counts=json.loads(staff_counts_json) if staff_counts_json else None,
        float_nurses=int(float_nurses),
        surge_multiplier=float(surge_multiplier),
        start_date=start_date,
        forecast_daily_arrivals=json.loads(fc_arrivals_json) if fc_arrivals_json else None,
        use_db_staff=True,
        policy=pol,
        unavailable_nurse_days=json.loads(unavailable_leave_json) if unavailable_leave_json else None,
    )


try:
    from services.admission_service import register_operational_cache
    register_operational_cache(_cached_sweep)
    register_operational_cache(_cached_what_if)
    register_operational_cache(_cached_primary_roster)
except Exception:
    pass


def _style_shift_cell(val: object) -> str:
    s = str(val)
    if "(Care)" in s:
        if s.startswith("Morning"):
            return "background-color: #DBEAFE; color: #1E40AF; font-weight: 600;"
        if s.startswith("Evening"):
            return "background-color: #FEF3C7; color: #92400E; font-weight: 600;"
        if s.startswith("Night"):
            return "background-color: #EDE9FE; color: #5B21B6; font-weight: 600;"
    if "(Standby)" in s:
        return "background-color: #CCFBF1; color: #0F766E; font-weight: 600;"
    if s == "Emergency Reserve":
        return "background-color: #F1F5F9; color: #64748B; font-style: italic;"
    if s == "OFF":
        return "background-color: #F8FAFC; color: #94A3B8;"
    return ""


def _render_policy_config_section(u_name: str) -> WorkforcePolicy:
    """Renders the Workforce Scheduling Policies configuration panel and returns active policy."""
    if "r2_active_policy" not in st.session_state:
        st.session_state["r2_active_policy"] = load_active_policy().to_dict()
        persisted = load_active_policy()
        st.session_state["r2_policy_version"] = persisted.version
        st.session_state["r2_policy_updated_at"] = persisted.updated_at

    cur = WorkforcePolicy.from_dict(st.session_state["r2_active_policy"])
    ver = st.session_state.get("r2_policy_version", 0)
    ver_badge = f"v{ver} (Saved in DB)" if ver else "Default (Unsaved)"

    st.info(
        t(
            "active_policy_banner",
            version=ver_badge,
            target=cur.target_weekly_hours,
            max_h=cur.max_weekly_hours,
            off=cur.min_weekly_off_days,
            consec=cur.max_consecutive_working_days,
            rest=cur.min_rest_hours,
            nights=cur.max_consecutive_nights,
            shift_h=cur.shift_duration_hours,
            bal=cur.workload_balancing_weight,
        )
    )

    with st.expander(t("policy_section_title"), expanded=False):
        p1, p2, p3 = st.columns(3)
        with p1:
            target_hrs = st.number_input(t("target_weekly_hours"), min_value=8, max_value=60, value=cur.target_weekly_hours, step=4, key="pol_target_hrs")
            max_hrs = st.number_input(t("max_weekly_hours"), min_value=8, max_value=72, value=cur.max_weekly_hours, step=4, key="pol_max_hrs")
            min_off = st.number_input(t("min_weekly_off_days"), min_value=0, max_value=6, value=cur.min_weekly_off_days, step=1, key="pol_min_off")
        with p2:
            max_consec_work = st.number_input(t("max_consec_work_days"), min_value=1, max_value=7, value=cur.max_consecutive_working_days, step=1, key="pol_consec_work")
            min_rest = st.number_input(t("min_rest_hours"), min_value=0, max_value=24, value=cur.min_rest_hours, step=1, key="pol_min_rest")
            max_nights = st.number_input(t("max_consec_nights"), min_value=0, max_value=7, value=cur.max_consecutive_nights, step=1, key="pol_max_nights")
        with p3:
            shift_dur = st.number_input(t("shift_duration_hours"), min_value=4, max_value=12, value=cur.shift_duration_hours, step=1, key="pol_shift_dur")
            bal_options = {"Off (0)": 0, "Low (20)": 20, "Balanced (40)": 40, "Strict (80)": 80}
            bal_keys = list(bal_options.keys())
            cur_bal_idx = min(range(len(bal_keys)), key=lambda i: abs(bal_options[bal_keys[i]] - cur.workload_balancing_weight))
            bal_choice = st.selectbox(t("workload_balance_pref"), options=bal_keys, index=cur_bal_idx, key="pol_bal_pref")
            res_pct = st.slider(t("reserve_target_pct"), min_value=0.0, max_value=50.0, value=float(cur.reserve_workforce_pct), step=5.0, key="pol_res_pct")

        st.markdown(f"##### {t('employment_cat_policies')}")
        cat_cols = st.columns(4)
        updated_cats: dict[str, EmploymentCategoryPolicy] = {}
        for idx, cat_name in enumerate(["Full-Time", "Part-Time", "Contract", "Reserve"]):
            cp = cur.category_policies.get(cat_name, EmploymentCategoryPolicy())
            with cat_cols[idx]:
                st.markdown(f"**{cat_name}**")
                c_hrs = st.number_input("Contracted Hrs", min_value=0, max_value=60, value=cp.contracted_weekly_hours, step=4, key=f"cat_{cat_name}_ch")
                c_max = st.number_input("Max Hrs", min_value=4, max_value=72, value=cp.max_weekly_hours, step=4, key=f"cat_{cat_name}_mx")
                c_off = st.number_input("Min OFF Days", min_value=0, max_value=6, value=cp.min_weekly_off_days, step=1, key=f"cat_{cat_name}_of")
                c_pri = st.number_input("Priority (1=High)", min_value=1, max_value=10, value=cp.priority, step=1, key=f"cat_{cat_name}_pr")
                c_res = st.checkbox("Reserve Pool", value=cp.is_reserve, key=f"cat_{cat_name}_rs")
                updated_cats[cat_name] = EmploymentCategoryPolicy(
                    contracted_weekly_hours=int(c_hrs),
                    max_weekly_hours=int(c_max),
                    min_weekly_off_days=int(c_off),
                    priority=int(c_pri),
                    is_reserve=bool(c_res),
                )

        draft = WorkforcePolicy(
            target_weekly_hours=int(target_hrs),
            max_weekly_hours=int(max_hrs),
            min_weekly_off_days=int(min_off),
            max_consecutive_working_days=int(max_consec_work),
            min_rest_hours=int(min_rest),
            max_consecutive_nights=int(max_nights),
            shift_duration_hours=int(shift_dur),
            workload_balancing_weight=int(bal_options[bal_choice]),
            reserve_workforce_pct=float(res_pct),
            category_policies=updated_cats,
        )
        errs = validate_workforce_policy(draft)
        if errs:
            for e in errs:
                st.error(e)

        b1, b2, b3, _ = st.columns([1.3, 1.3, 1.6, 2.0])
        with b1:
            if st.button(t("save_policy_btn"), key="pol_save_btn", disabled=bool(errs), width="stretch"):
                new_ver = save_active_policy(draft, updated_by=u_name)
                st.session_state["r2_active_policy"] = draft.to_dict()
                st.session_state["r2_policy_version"] = new_ver
                st.success(t("policy_saved_msg", version=new_ver))
                st.rerun()
        with b2:
            if st.button(t("reset_policy_btn"), key="pol_reset_btn", width="stretch"):
                def_pol = reset_active_policy(updated_by=u_name)
                st.session_state["r2_active_policy"] = def_pol.to_dict()
                st.session_state["r2_policy_version"] = def_pol.version
                st.info(t("policy_reset_msg"))
                st.rerun()
        with b3:
            if st.button(t("generate_roster_btn"), key="pol_apply_btn", disabled=bool(errs), width="stretch"):
                st.session_state["r2_active_policy"] = draft.to_dict()
                st.rerun()

    return WorkforcePolicy.from_dict(st.session_state["r2_active_policy"])


def render_r2_rostering_panel() -> None:
    _, u_name = get_user_display_context()
    st.markdown(f"""
    <div style="background: #F8FAFC; border: 1px solid #E2E8F0; border-radius: 12px; padding: 1.1rem 1.35rem; margin-bottom: 1rem;">
        <h3 style="color: #0F172A; font-weight: 800; font-size: 1.2rem; margin: 0 0 0.25rem 0;">
            👩‍⚕️ {t("roster_panel_title")}
        </h3>
        <p style="color: #64748B; font-size: 0.88rem; margin: 0; line-height: 1.45;">
            {t("roster_panel_subtitle")}
        </p>
    </div>
    """, unsafe_allow_html=True)

    active_policy = _render_policy_config_section(u_name)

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
            f"- **Schema Note:** `staffing_roster` lacks individual columns "
            f"(`{', '.join(db_meta.get('missing_fields', []))}`); slot-traceable IDs "
            f"(`SR-ICU-001`, `SR-ED-001`, `SR-GW-001`) are derived from DB counts without inventing personal names."
        )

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
            options=[0.7, 0.8, 1.0, 1.2, 1.3],
            value=1.0,
            format_func=lambda x: f"{int(x * 100)}%" + (" (Normal)" if x == 1.0 else ""),
            key="nr_surge",
        )

    staff_counts = {"ICU": int(icu_n), "Emergency": int(ed_n), "General Ward": int(gw_n)}
    try:
        fc_demand = load_7day_forecast_demand()
        fc_error = None
    except (FileNotFoundError, ValueError) as exc:
        fc_error = str(exc)
        fc_demand = load_7day_forecast_demand(strict=False)
    if fc_error:
        st.warning(f"⚠️ Forecast file validation notice: {fc_error}")
    use_fc = st.checkbox(
        t("drive_from_forecast", source=fc_demand["source"]),
        value=not bool(fc_demand.get("is_fallback")),
        key="nr_use_forecast",
    )
    fc_arrivals = fc_demand["daily_ed_arrivals"] if use_fc else None
    fc_start = fc_demand["start_date"] if use_fc else None

    use_exact_db = (
        int(icu_n) == int(db_counts["ICU"])
        and int(ed_n) == int(db_counts["Emergency"])
        and int(gw_n) == int(db_counts["General Ward"])
    )

    unavailable_leave: dict[str, list[int]] = {}
    with st.expander("🗓️ Individual Nurse Leave / Unavailability (Optional Hard Constraint)", expanded=False):
        lv_c1, lv_c2 = st.columns([1.4, 2.0])
        with lv_c1:
            leave_nurse_id = st.text_input("Nurse ID on Leave (e.g. SR-ICU-001)", value="", key="nr_leave_nurse_id").strip()
        with lv_c2:
            leave_days_sel = st.multiselect(
                "Leave Days (0=Day 1 ... 6=Day 7)",
                options=[0, 1, 2, 3, 4, 5, 6],
                format_func=lambda d: f"Day {d + 1}",
                key="nr_leave_days",
            )
        if leave_nurse_id and leave_days_sel:
            unavailable_leave[leave_nurse_id] = [int(d) for d in leave_days_sel]

    actor_user = get_current_user()
    with st.spinner("Solving 7-day nurse roster under active Workforce Scheduling Policies..."):
        from services.admission_service import get_operational_cache_version

        pol_cache_json = json.dumps(active_policy.to_dict(), sort_keys=True)
        res = _cached_primary_roster(
            staff_counts_json=None if use_exact_db else json.dumps(staff_counts, sort_keys=True),
            float_nurses=int(float_n),
            surge_multiplier=float(surge),
            start_date=fc_start,
            fc_arrivals_json=json.dumps(fc_arrivals) if fc_arrivals is not None else None,
            policy_json=pol_cache_json,
            op_version=get_operational_cache_version(),
            unavailable_leave_json=json.dumps(unavailable_leave, sort_keys=True) if unavailable_leave else None,
        )

    gen_sig = f"{icu_n}:{ed_n}:{gw_n}:{float_n}:{surge}:{active_policy.version}:{unavailable_leave}"
    if actor_user and st.session_state.get("_last_roster_audit_sig") != gen_sig:
        record_roster_generation_audit(res, actor_user=actor_user)
        st.session_state["_last_roster_audit_sig"] = gen_sig

    aud = res["audit"]
    ws = res["workforce_summary"]
    try:
        from services.alert_manager import AlertManager
        AlertManager().record_rostering_result(res)
    except Exception:
        pass

    m1, m2, m3, m4, m5, m6 = st.columns(6)
    with m1:
        st.metric(t("solver_status"), res["status"], delta=f"{res['solve_time_ms']:.0f} ms | CP-SAT")
    with m2:
        st.metric(
            t("scheduled_workforce"),
            f"{ws['total_scheduled_workforce']} / {ws['total_available_workforce']}",
        )
    with m3:
        st.metric(
            t("scheduled_hours"),
            f"{ws['total_scheduled_working_hours']}h",
            delta=f"{ws['avg_off_days_scheduled']:.1f} OFF",
        )
    with m4:
        st.metric(
            t("patient_care_assigned"),
            f"{ws['total_patient_care_assigned_hours']}h",
            delta=f"{aud['nurse_shift_coverage_pct']:.1f}% ({ws['unfilled_shifts']} {t('shortage')})",
            delta_color="normal" if aud["ratio_shortfall_slots"] == 0 else "inverse",
        )
    with m5:
        st.metric(
            t("available_standby"),
            f"{ws['total_standby_hours']}h",
            delta=f"{ws['total_standby_shifts']} shifts",
        )
    with m6:
        st.metric(
            t("rule_violations"),
            aud["total_violations"],
            delta=t("zero_violations_badge") if aud["zero_violations"] else f"{aud['labor_rule_violations']} / {aud['ratio_shortfall_slots']}",
            delta_color="normal" if aud["zero_violations"] else "inverse",
        )

    st.markdown(f"#### {t('independent_audit_header')}")
    st.dataframe(pd.DataFrame(aud["rule_checks"]), width="stretch", hide_index=True)

    sub_tab_roster, sub_tab_cov, sub_tab_whatif = st.tabs([
        t("tab_table_a"),
        t("tab_table_b"),
        t("tab_what_if"),
    ])

    with sub_tab_roster:
        f1, f2, f3, f4 = st.columns(4)
        with f1:
            dept_filter = st.selectbox(
                t("filter_department"),
                options=["All Departments"] + list(DEPT_NURSE_RATIOS.keys()) + (["Float Pool"] if float_n > 0 else []),
                format_func=lambda v: t("all_departments") if v == "All Departments" else translate_value(v),
                key="nr_dept_filter",
            )
        with f2:
            staff_query = st.text_input(t("filter_staff"), placeholder="e.g. SR-ICU-001", key="nr_staff_search").strip().lower()
        with f3:
            shift_filter = st.selectbox(
                t("filter_shift"),
                options=["All Shifts", "Morning", "Evening", "Night", "OFF"],
                format_func=lambda v: t("all_shifts") if v == "All Shifts" else translate_value(v),
                key="nr_shift_filter",
            )
        with f4:
            status_filter = st.selectbox(
                t("filter_duty_status"),
                options=[
                    "All Staff",
                    "Patient Care Assigned",
                    "Available / Standby",
                ],
                format_func=lambda v: t("all_staff") if v == "All Staff" else translate_value(v),
                key="nr_assign_filter",
            )

        rdf = res["attendance_df"].copy()
        day_cols = res["day_labels"]

        if dept_filter != "All Departments" and not rdf.empty:
            rdf = rdf[rdf["Department"] == dept_filter]
        if staff_query and not rdf.empty:
            mask = rdf["Staff ID"].str.lower().str.contains(staff_query, na=False) | rdf["Staff Name"].str.lower().str.contains(staff_query, na=False)
            rdf = rdf[mask]
        if shift_filter != "All Shifts" and not rdf.empty and day_cols:
            has_shift = rdf[day_cols].apply(lambda col: col.astype(str).str.startswith(shift_filter)).any(axis=1)
            rdf = rdf[has_shift]
        if status_filter == "Patient Care Assigned" and not rdf.empty:
            rdf = rdf[rdf["Care Shifts"] > 0]
        elif status_filter == "Available / Standby" and not rdf.empty:
            rdf = rdf[rdf["Standby Shifts"] > 0]
        elif status_filter == "Emergency Reserve" and not rdf.empty:
            rdf = rdf[rdf["Shifts"] == 0]

        display_cols = [c for c in ["Staff ID", "Staff Name", "Department", "Employment Type", *day_cols, "Scheduled Hours", "OFF Days", "Care Shifts", "Standby Shifts", "Utilization"] if c in rdf.columns]
        rdf_disp = rdf[display_cols] if not rdf.empty else rdf
        styled = rdf_disp.style.map(_style_shift_cell, subset=day_cols) if not rdf_disp.empty and day_cols else rdf_disp
        st.dataframe(styled, width="stretch", hide_index=True, height=380)

        if res["unassigned_staff_count"] > 0:
            with st.expander(f"ℹ️ Emergency Reserve Pool ({res['unassigned_staff_count']} staff held in Reserve for surges)", expanded=False):
                un_df = res["attendance_df"][res["attendance_df"]["Shifts"] == 0][["Staff ID", "Staff Name", "Department", "Employment Type", "Role"]]
                st.dataframe(un_df, width="stretch", hide_index=True)

        act_dl, act_app, act_hist = st.columns([1.2, 1.4, 2.0], vertical_alignment="center")
        with act_dl:
            st.download_button(
                t("download_roster_csv"),
                data=res["attendance_df"].to_csv(index=False).encode("utf-8"),
                file_name="vitaloptima_7day_nurse_roster.csv",
                mime="text/csv",
                key="nr_download_csv",
                width="stretch",
            )
        with act_app:
            can_approve = bool(actor_user and has_permission(actor_user, "roster.approve"))
            if st.button(
                "✅ Approve & Publish 7-Day Roster",
                key="nr_approve_roster_btn",
                type="primary",
                disabled=not (can_approve and res["audit"].get("labor_rule_violations", 1) == 0),
                width="stretch",
            ):
                try:
                    app_res = approve_nurse_roster(res, actor_user=actor_user)
                    st.success(
                        f"✅ Roster ROSTER-{app_res['roster_id']} approved & published "
                        f"({app_res['coverage_pct']:.1f}% coverage, {app_res['hard_violations']} labor violations)."
                    )
                except Exception as exc_app:
                    st.error(format_safe_ui_error(exc_app))
        with act_hist:
            if not can_approve:
                st.caption("Only Administrators can approve & publish rosters.")

        if actor_user:
            hist_rows = get_approved_roster_history(limit=5, actor_user=actor_user)
            if hist_rows:
                with st.expander(f"📜 Approved Roster History ({len(hist_rows)} snapshots)", expanded=False):
                    st.dataframe(pd.DataFrame(hist_rows), width="stretch", hide_index=True)

    with sub_tab_cov:
        cdf = res["patient_care_df"].copy()
        pc_cols = ["Department", "Date", "Shift", "Time", "Patients", "Ratio", "Required Staff", "Assigned Staff", "Standby Staff", "Shortage", "Coverage (%)", "Status"]
        st.dataframe(cdf[pc_cols], width="stretch", hide_index=True, height=360)

        agg = cdf.groupby("Department", as_index=False)[["Required Staff", "Assigned Staff", "Standby Staff", "Shortage"]].sum()
        fig_cov = go.Figure()
        fig_cov.add_trace(go.Bar(x=agg["Department"], y=agg["Required Staff"], name=t("required_staff"), marker_color="#94A3B8"))
        fig_cov.add_trace(go.Bar(x=agg["Department"], y=agg["Assigned Staff"], name=t("duty_patient_care"), marker_color="#2563EB"))
        fig_cov.add_trace(go.Bar(x=agg["Department"], y=agg["Standby Staff"], name=t("duty_standby"), marker_color="#14B8A6"))
        if (agg["Shortage"] > 0).any():
            fig_cov.add_trace(go.Bar(x=agg["Department"], y=agg["Shortage"], name=t("shortage"), marker_color="#DC2626"))
        fig_cov.update_layout(
            autosize=True,
            barmode="group", height=280, margin=dict(l=32, r=12, t=44, b=36),
            paper_bgcolor="#FFFFFF", plot_bgcolor="#FFFFFF",
            xaxis=dict(automargin=True),
            yaxis=dict(title=t("nurse_shifts_axis"), gridcolor="#F1F5F9", automargin=True),
            legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0.0, font=dict(size=10)),
        )
        st.plotly_chart(fig_cov, width="stretch", config={"responsive": True, "displayModeBar": False})

    with sub_tab_whatif:
        st.markdown(f"#### {t('what_if_header')}")
        total_current = sum(staff_counts.values())
        delta_staff = st.slider(
            t("what_if_slider"),
            min_value=-max(24, total_current - 30),
            max_value=20,
            value=-min(150, max(12, total_current - 65)),
            step=5,
            key="nr_whatif_delta",
        )
        pol_json = json.dumps(active_policy.to_dict(), sort_keys=True)
        with st.spinner("Comparing baseline vs adjusted staffing under active policy..."):
            wi = _cached_what_if(
                staff_counts_json=json.dumps(staff_counts, sort_keys=True),
                staff_delta=int(delta_staff),
                float_nurses=int(float_n),
                surge_multiplier=float(surge),
                fc_arrivals_json=json.dumps(fc_arrivals),
                policy_json=pol_json,
            )

        w1, w2, w3, w4, w5 = st.columns(5)
        with w1:
            st.metric(t("prev_staff_count"), wi["baseline"]["total_nurses"])
        with w2:
            st.metric(t("new_staff_count"), wi["adjusted"]["total_nurses"], delta=f"{wi['delta_nurses']:+d}")
        with w3:
            st.metric(t("prev_coverage"), f"{wi['baseline']['audit']['nurse_shift_coverage_pct']:.1f}%")
        with w4:
            st.metric(
                t("new_coverage"),
                f"{wi['adjusted']['audit']['nurse_shift_coverage_pct']:.1f}%",
                delta=f"{wi['delta_coverage_pp']:+.1f} pp",
                delta_color="normal" if wi["delta_coverage_pp"] >= 0 else "inverse",
            )
        with w5:
            uncov = wi["adjusted"]["audit"]["total_nurse_shortfall"]
            strict_feas = "FEASIBLE" if uncov == 0 else "INFEASIBLE (Hard Ratio)"
            st.metric(
                t("uncovered_positions"),
                uncov,
                delta=f"{wi['adjusted']['status']} | {strict_feas}",
                delta_color="inverse" if uncov > 0 else "normal",
            )

        st.dataframe(wi["department_impact"], width="stretch", hide_index=True)

        st.markdown(f"##### {t('sweep_chart_title')}")
        if st.toggle("Load 7-Point Capacity Sweep", value=False, key="nr_run_sweep"):
            sweep_df = _cached_sweep(int(icu_n), int(ed_n), int(gw_n), int(float_n), float(surge), pol_json)
            fig_sw = go.Figure()
            fig_sw.add_trace(go.Scatter(
                x=sweep_df["Total Nurses"], y=sweep_df["Coverage (%)"],
                mode="lines+markers", name=t("coverage_pct"),
                line=dict(color="#2563EB", width=2.5), marker=dict(size=8),
            ))
            fig_sw.add_trace(go.Scatter(
                x=sweep_df["Total Nurses"], y=sweep_df["Slot Compliance (%)"],
                mode="lines+markers", name=t("coverage_compliance_axis"),
                line=dict(color="#10B981", width=2.2, dash="dash"), marker=dict(size=7),
            ))
            fig_sw.add_vline(
                x=wi["adjusted"]["total_nurses"], line_dash="dot", line_color="#DC2626",
                annotation_text=f"What-If ({wi['adjusted']['total_nurses']})", annotation_position="top right",
            )
            fig_sw.add_hline(y=100, line_dash="dot", line_color="#94A3B8")
            fig_sw.update_layout(
                autosize=True,
                height=300, margin=dict(l=32, r=12, t=44, b=36),
                paper_bgcolor="#FFFFFF", plot_bgcolor="#FFFFFF",
                xaxis=dict(title=t("total_certified_nurses_axis"), gridcolor="#F1F5F9", automargin=True),
                yaxis=dict(title=t("coverage_compliance_axis"), range=[0, 108], gridcolor="#F1F5F9", automargin=True),
                legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0.0, font=dict(size=10)),
            )
            st.plotly_chart(fig_sw, width="stretch", config={"responsive": True, "displayModeBar": False})
            st.dataframe(sweep_df, width="stretch", hide_index=True)
        else:
            st.caption("Enable the toggle above to run the 7-point CP-SAT capacity sweep.")
