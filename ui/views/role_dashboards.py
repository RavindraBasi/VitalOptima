"""
VitalOptima Role-Specific Dashboards & Operational Views (R4 + R2)
Provides least-privilege, domain-tailored clinical & operational workspaces for:
  - DOCTOR: Scoped admissions, ward beds, occupancy, demand/surge forecasts, staffing availability
  - NURSE: Personal 7-day duty roster, ward bed availability, department-scoped patient status
  - HOSPITAL_OPERATIONS_MANAGER: Hospital-wide aggregated occupancy, demand forecasts, What-If staffing simulator
  - Non-admin preferences view (Language + Session + Sign Out)
"""
from __future__ import annotations

import json
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from config import HOSPITAL_NAME, get_system_timestamp
from db.postgres import load_staffing_roster_dataset
from localization import SUPPORTED_LANGUAGES, get_current_language, set_current_language, t
from models.forecaster import DemandForecaster
from models.nurse_roster import (
    DEFAULT_STAFF_COUNTS,
    get_nurse_personal_roster,
    load_7day_forecast_demand,
    load_active_policy,
    load_staff_pool_from_db,
    run_audited_what_if,
    sweep_staff_counts,
)
from services.admission_service import (
    get_active_admissions,
    get_all_departments,
    get_live_bed_metrics,
    get_operational_admission_summary,
)
from services.auth_service import logout_user
from services.bed_board_service import get_bed_board_data
from services.resource_service import get_live_staffing_metrics
from ui.components import (
    enforce_view_permission,
    escape_html,
    get_user_display_context,
    render_footer,
    render_kpi_card_compact,
    render_top_nav,
)

_LANG_LABELS = {
    "en": "English",
    "te": "తెలుగు (Telugu)",
    "hi": "हिन्दी (Hindi)",
}


def _render_department_capacity_chart(depts_info: list[dict], title: str = "Departmental Bed Occupancy") -> None:
    if not depts_info:
        st.info("No department capacity telemetry available.")
        return
    df = pd.DataFrame(depts_info).sort_values(by="occupied_capacity", ascending=True)
    fig = go.Figure()
    fig.add_trace(go.Bar(y=df["department"], x=df["occupied_capacity"], name="Occupied", orientation="h", marker_color="#3B82F6"))
    fig.add_trace(go.Bar(y=df["department"], x=df["available_capacity"], name="Available", orientation="h", marker_color="#10B981"))
    fig.add_trace(go.Bar(y=df["department"], x=df["unavailable_capacity"], name="Offline / Maint", orientation="h", marker_color="#CBD5E1"))
    fig.update_layout(
        title=dict(text=title, font=dict(size=13, color="#0F172A")),
        barmode="stack",
        height=max(260, len(df) * 24 + 56),
        margin=dict(l=10, r=14, t=38, b=14),
        paper_bgcolor="#FFFFFF",
        plot_bgcolor="#FFFFFF",
        xaxis=dict(title="Beds", gridcolor="#F1F5F9", automargin=True),
        yaxis=dict(title="", automargin=True),
        legend=dict(orientation="h", yanchor="bottom", y=1.01, xanchor="right", x=1.0),
    )
    st.plotly_chart(fig, width="stretch", config={"responsive": True, "displayModeBar": False})


def show_doctor_dashboard() -> None:
    """Clinical command view scoped for DOCTOR (and ADMIN preview)."""
    user = enforce_view_permission("admissions.view")
    if not user:
        return
    u_initials, u_name = get_user_display_context()
    render_top_nav(HOSPITAL_NAME, get_system_timestamp(), u_initials, u_name)

    st.markdown(
        f"""
        <div style="background:#FFFFFF;border:1px solid #E2E8F0;border-radius:12px;padding:0.85rem 1.25rem;margin-bottom:0.75rem;">
            <div style="color:#2563EB;font-size:0.74rem;font-weight:700;text-transform:uppercase;letter-spacing:0.05em;">
                Doctor Clinical Operations Workspace
            </div>
            <h2 style="font-weight:800;font-size:1.45rem;color:#0F172A;margin:0.15rem 0 0.2rem 0;">
                🩺 Clinical Status, Bed Availability &amp; Surge Readiness
            </h2>
            <p style="color:#64748B;font-size:0.84rem;margin:0;">
                Scoped view for <b>{escape_html(u_name)}</b> ({escape_html(user.get('department', 'Medical Staff'))}). User administration, security logs, and roster edits remain restricted to Administrators.
            </p>
        </div>
        """,
        unsafe_allow_html=True,
    )

    bed_metrics = get_live_bed_metrics()
    admissions = get_active_admissions(actor_user=user)
    staff_metrics = get_live_staffing_metrics()
    fc = DemandForecaster()
    _, fc_24 = fc.get_24h_forecast(surge_multiplier=1.0)
    horizon_df = fc.forecast_multi_day_horizon(7)

    k1, k2, k3, k4 = st.columns(4)
    with k1:
        st.html(render_kpi_card_compact("🛏️", "General Beds", int(bed_metrics["general_occupied"]), int(bed_metrics["general_total"]), "Occupied", bed_metrics["general_rate"], "#3B82F6", int(bed_metrics["general_available"]), "Available", "#10B981"))
    with k2:
        st.html(render_kpi_card_compact("🫀", "ICU Beds", int(bed_metrics["icu_occupied"]), int(bed_metrics["icu_total"]), "Occupied", bed_metrics["icu_rate"], "#8B5CF6", int(bed_metrics["icu_available"]), "Available", "#10B981"))
    with k3:
        st.html(render_kpi_card_compact("🩺", "Permitted Active Admissions", len(admissions), max(1, int(bed_metrics["general_occupied"]) + int(bed_metrics["icu_occupied"])), "Inpatients", round(100 * len(admissions) / max(1, int(bed_metrics["general_occupied"])), 1), "#06B6D4", int(staff_metrics["available"]), "Staff Ready", "#10B981"))
    with k4:
        st.html(render_kpi_card_compact("📈", "24h Forecast ED Peak", int(fc_24["peak_value"]), 100, "Arrivals/hr", round(min(100.0, float(fc_24["peak_value"])), 1), "#F59E0B", int(horizon_df["predicted_arrivals"].iloc[0]) if not horizon_df.empty else 0, "Next Day ED", "#2563EB"))

    st.markdown("<div style='height:0.5rem;'></div>", unsafe_allow_html=True)
    tab_clin, tab_fc = st.tabs([
        "🩺 Permitted Patient Admissions & Beds",
        "📈 Daily Admission Forecasts & Staffing Availability",
    ])

    with tab_clin:
        st.info("Privacy Guard: Patient identifiers are masked (`***-XXX`) and cross-unit clinical notes are restricted by Doctor RBAC scope.")
        depts_all = sorted({a["department"] for a in admissions})
        sel_dept = st.selectbox("Filter Department", ["All Departments"] + depts_all, key="doc_adm_dept_flt")
        shown = admissions if sel_dept == "All Departments" else [a for a in admissions if a["department"] == sel_dept]
        if shown:
            adm_df = pd.DataFrame([
                {
                    "Admission ID": a.get("admission_id"),
                    "Masked Patient ID": a.get("patient_id"),
                    "Patient Name": a.get("patient_name"),
                    "Age/Sex": f"{a.get('age', '-')} / {a.get('gender', '-')}",
                    "Department": a.get("department"),
                    "Bed": a.get("bed_number") or "Unassigned",
                    "Status": a.get("status"),
                    "Type": a.get("admission_type"),
                    "Clinical Scope Note": a.get("clinical_notes"),
                    "Admitted At": a.get("admitted_at"),
                }
                for a in shown
            ])
            st.dataframe(adm_df, width="stretch", hide_index=True)
        else:
            st.info("No active admissions match this filter.")

        _render_department_capacity_chart(get_all_departments(), title="Live Hospital Bed Availability Across Units")
        with st.expander("🛏️ Unit Bed Board Snapshot (Read-Only)", expanded=False):
            beds = get_bed_board_data(actor_user=user)
            if beds:
                st.dataframe(pd.DataFrame(beds)[["bed_number", "department", "status"]].head(80), width="stretch", hide_index=True)

    with tab_fc:
        if not horizon_df.empty:
            st.markdown("##### 7-Day Daily ED & Admission Demand Forecast (with 90% Split Conformal Intervals)")
            st.dataframe(horizon_df, width="stretch", hide_index=True)
        st.markdown("##### Clinical Shift Staffing Availability (Read-Only)")
        roster_df = load_staffing_roster_dataset()
        if not roster_df.empty:
            st.dataframe(roster_df.head(24), width="stretch", hide_index=True)
        else:
            st.caption(f"Live clinical staff available: **{staff_metrics['available']}** / {staff_metrics['total']} ({staff_metrics['rate']}%).")

    render_footer()


def show_nurse_dashboard() -> None:
    """Ward-scoped clinical status & personal 7-day duty roster dashboard for NURSE."""
    user = enforce_view_permission("roster.view_own")
    if not user:
        return
    u_initials, u_name = get_user_display_context()
    render_top_nav(HOSPITAL_NAME, get_system_timestamp(), u_initials, u_name)

    personal = get_nurse_personal_roster(actor_user=user)
    assigned_dept = personal.get("department", "ICU")

    st.markdown(
        f"""
        <div style="background:#FFFFFF;border:1px solid #E2E8F0;border-radius:12px;padding:0.85rem 1.25rem;margin-bottom:0.75rem;">
            <div style="color:#0D9488;font-size:0.74rem;font-weight:700;text-transform:uppercase;letter-spacing:0.05em;">
                Nurse Duty Roster &amp; Ward Workspace
            </div>
            <h2 style="font-weight:800;font-size:1.45rem;color:#0F172A;margin:0.15rem 0 0.2rem 0;">
                👩‍⚕️ Assigned 7-Day Duty Schedule &amp; Ward Occupancy
            </h2>
            <p style="color:#64748B;font-size:0.84rem;margin:0;">
                Nurse: <b>{escape_html(u_name)}</b> · Assigned Unit: <b>{escape_html(assigned_dept)}</b> · Roster Status: <b>{escape_html(str(personal.get('roster_status')))}</b>
            </p>
        </div>
        """,
        unsafe_allow_html=True,
    )

    slot = personal.get("assigned_slot") or {}
    c1, c2, c3, c4 = st.columns(4)
    with c1:
        st.metric("Assigned Roster ID", str(slot.get("Staff ID", "Assigned")))
    with c2:
        st.metric("Scheduled Hours (7d)", f"{slot.get('Scheduled Hours', 0)}h")
    with c3:
        st.metric("Night Shifts / OFF Days", f"{slot.get('Night Shifts', 0)} / {slot.get('OFF Days', 0)}")
    with c4:
        st.metric("Department Unit", assigned_dept, delta=str(personal.get("roster_status", "ACTIVE"))[:24])

    tab_my_roster, tab_ward = st.tabs([
        "📅 My 7-Day Duty Roster & Department Coverage",
        "🛏️ Ward Bed Availability & Assigned Patient Status",
    ])

    with tab_my_roster:
        if slot:
            day_cols = personal.get("day_labels") or [k for k in slot if "(" in str(k) or "Mon" in str(k)]
            shown_cols = [c for c in ["Staff ID", "Department", "Employment Type", *day_cols, "Scheduled Hours", "Night Shifts", "OFF Days"] if c in slot]
            st.markdown("##### Personal Weekly Shift Assignment (Read-Only)")
            st.dataframe(pd.DataFrame([{k: slot.get(k) for k in shown_cols}]), width="stretch", hide_index=True)
            st.caption(f"Approved By: `{personal.get('approved_by')}` · Approved At: `{personal.get('approved_at')}`")
        else:
            st.info("No shift assignments currently assigned to your nurse slot.")

        cov_rows = personal.get("department_coverage") or []
        if cov_rows:
            st.markdown(f"##### {assigned_dept} Shift Staffing Coverage (7 Days)")
            st.dataframe(pd.DataFrame(cov_rows), width="stretch", hide_index=True, height=300)

    with tab_ward:
        st.info("Confidentiality Safeguard: Admissions are filtered to your assigned unit with masked patient identifiers and redacted clinical notes.")
        ward_admissions = get_active_admissions(actor_user=user)
        if ward_admissions:
            st.dataframe(pd.DataFrame(ward_admissions), width="stretch", hide_index=True)
        else:
            st.info(f"No active admitted patients currently scoped to your unit ({escape_html(str(user.get('department', 'ICU')))}).")

        beds = get_bed_board_data(actor_user=user)
        ward_beds = [b for b in beds if assigned_dept.lower() in str(b.get("department", "")).lower()] or beds[:40]
        if ward_beds:
            st.markdown("##### Ward Bed Availability")
            st.dataframe(pd.DataFrame(ward_beds)[["bed_number", "department", "status"]], width="stretch", hide_index=True, height=260)

    render_footer()


def show_operations_manager_dashboard() -> None:
    """Hospital-wide aggregated operational analytics workspace for HOSPITAL_OPERATIONS_MANAGER."""
    user = enforce_view_permission("whatif.run")
    if not user:
        return
    u_initials, u_name = get_user_display_context()
    render_top_nav(HOSPITAL_NAME, get_system_timestamp(), u_initials, u_name)

    st.markdown(
        f"""
        <div style="background:#FFFFFF;border:1px solid #E2E8F0;border-radius:12px;padding:0.85rem 1.25rem;margin-bottom:0.75rem;">
            <div style="color:#7C3AED;font-size:0.74rem;font-weight:700;text-transform:uppercase;letter-spacing:0.05em;">
                Hospital Operations Management Command
            </div>
            <h2 style="font-weight:800;font-size:1.45rem;color:#0F172A;margin:0.15rem 0 0.2rem 0;">
                📊 Hospital-Wide Operational Analytics &amp; Resource Utilization
            </h2>
            <p style="color:#64748B;font-size:0.84rem;margin:0;">
                Aggregated operational telemetry for <b>{escape_html(u_name)}</b>. Patient-level PII, authentication controls, and security audit logs remain strictly restricted.
            </p>
        </div>
        """,
        unsafe_allow_html=True,
    )

    bed_metrics = get_live_bed_metrics()
    staff_metrics = get_live_staffing_metrics()
    adm_summary = get_operational_admission_summary(actor_user=user)
    fc = DemandForecaster()
    _, fc_24 = fc.get_24h_forecast(surge_multiplier=1.0)

    k1, k2, k3, k4 = st.columns(4)
    with k1:
        st.html(render_kpi_card_compact("🛏️", "General Beds", int(bed_metrics["general_occupied"]), int(bed_metrics["general_total"]), "Occupied", bed_metrics["general_rate"], "#3B82F6", int(bed_metrics["general_available"]), "Available", "#10B981"))
    with k2:
        st.html(render_kpi_card_compact("🫀", "ICU Beds", int(bed_metrics["icu_occupied"]), int(bed_metrics["icu_total"]), "Occupied", bed_metrics["icu_rate"], "#8B5CF6", int(bed_metrics["icu_available"]), "Available", "#10B981"))
    with k3:
        st.html(render_kpi_card_compact("👩‍⚕️", "Clinical Staffing", int(staff_metrics["available"]), int(staff_metrics["total"]), "Available", staff_metrics["rate"], "#10B981", int(staff_metrics["off_duty"]), "Shortfall Gap", "#EF4444"))
    with k4:
        st.html(render_kpi_card_compact("🏥", "Active Aggregated Census", int(adm_summary["total_active_admissions"]), max(1, int(bed_metrics["general_total"])), "Admitted", round(100 * adm_summary["total_active_admissions"] / max(1, int(bed_metrics["general_total"])), 1), "#06B6D4", int(fc_24["peak_value"]), "ED Peak / hr", "#F59E0B"))

    st.markdown("<div style='height:0.5rem;'></div>", unsafe_allow_html=True)
    c_left, c_right = st.columns([1.25, 1.0], gap="medium")
    with c_left:
        _render_department_capacity_chart(get_all_departments(), title="Hospital Bed Capacity & Availability by Department")
    with c_right:
        st.markdown("##### Aggregated Active Admissions by Unit (No Patient PII)")
        by_dept = adm_summary.get("by_department") or []
        if by_dept:
            st.dataframe(pd.DataFrame(by_dept), width="stretch", hide_index=True)
        else:
            st.info("No active aggregated admissions recorded.")

        horizon_df = fc.forecast_multi_day_horizon(7)
        if not horizon_df.empty:
            st.markdown("##### 7-Day Forecast Arrivals Summary")
            st.dataframe(horizon_df[["date", "predicted_arrivals", "lower_90_arrivals", "upper_90_arrivals"]], width="stretch", hide_index=True)

    render_footer()


def show_ops_staffing_view() -> None:
    """Interactive CP-SAT Nurse Roster Coverage & What-If Staffing Simulator for HOSPITAL_OPERATIONS_MANAGER."""
    user = enforce_view_permission("whatif.run")
    if not user:
        return
    u_initials, u_name = get_user_display_context()
    render_top_nav(HOSPITAL_NAME, get_system_timestamp(), u_initials, u_name)

    st.markdown(
        """
        <div style="background:#FFFFFF;border:1px solid #E2E8F0;border-radius:12px;padding:0.85rem 1.25rem;margin-bottom:0.75rem;">
            <div style="color:#7C3AED;font-size:0.74rem;font-weight:700;text-transform:uppercase;letter-spacing:0.05em;">
                OR-Tools CP-SAT Staffing &amp; What-If Simulation
            </div>
            <h2 style="font-weight:800;font-size:1.45rem;color:#0F172A;margin:0.15rem 0 0.2rem 0;">
                👩‍⚕️ Roster Coverage Analysis &amp; Staffing What-If Scenarios
            </h2>
            <p style="color:#64748B;font-size:0.84rem;margin:0;">
                Runs the real OR-Tools CP-SAT optimization solver across configurable nurse counts and surge multipliers. Admin policy editing and final roster approval remain restricted to Administrators.
            </p>
        </div>
        """,
        unsafe_allow_html=True,
    )

    active_policy = load_active_policy()
    _, db_meta = load_staff_pool_from_db()
    db_counts = db_meta.get("department_counts", DEFAULT_STAFF_COUNTS)
    fc_demand = load_7day_forecast_demand()

    c1, c2, c3, c4 = st.columns(4)
    with c1:
        icu_n = st.number_input("ICU Nurses (1:1)", min_value=5, max_value=150, value=int(db_counts["ICU"]), key="ops_icu")
    with c2:
        ed_n = st.number_input("ED Staff (1:3)", min_value=5, max_value=150, value=int(db_counts["Emergency"]), key="ops_ed")
    with c3:
        gw_n = st.number_input("Ward Nurses (1:5)", min_value=5, max_value=200, value=int(db_counts["General Ward"]), key="ops_gw")
    with c4:
        surge = st.select_slider("Demand Surge", options=[0.8, 1.0, 1.2, 1.3], value=1.0, format_func=lambda x: f"{int(x * 100)}%", key="ops_surge")

    staff_counts = {"ICU": int(icu_n), "Emergency": int(ed_n), "General Ward": int(gw_n)}
    total_base = sum(staff_counts.values())
    delta_staff = st.slider(
        "What-If Total Staff Adjustment (Delta Nurses)",
        min_value=-max(24, total_base - 30),
        max_value=20,
        value=-15,
        step=5,
        key="ops_whatif_delta",
    )

    wi = run_audited_what_if(
        base_staff_counts=staff_counts,
        staff_delta=int(delta_staff),
        surge_multiplier=float(surge),
        forecast_daily_arrivals=fc_demand["daily_ed_arrivals"],
        policy=active_policy,
        actor_user=user,
    )

    m1, m2, m3, m4, m5 = st.columns(5)
    with m1:
        st.metric("Baseline Nurses", wi["baseline"]["total_nurses"])
    with m2:
        st.metric("Adjusted Nurses", wi["adjusted"]["total_nurses"], delta=f"{wi['delta_nurses']:+d}")
    with m3:
        st.metric("Baseline Coverage", f"{wi['baseline']['audit']['nurse_shift_coverage_pct']:.1f}%")
    with m4:
        st.metric("Simulated Coverage", f"{wi['adjusted']['audit']['nurse_shift_coverage_pct']:.1f}%", delta=f"{wi['delta_coverage_pp']:+.1f} pp")
    with m5:
        sf = wi["adjusted"]["audit"]["total_nurse_shortfall"]
        st.metric("Shortfall Slots", sf, delta="FEASIBLE" if sf == 0 else "UNDERSTAFFED", delta_color="normal" if sf == 0 else "inverse")

    st.dataframe(wi["department_impact"], width="stretch", hide_index=True)

    if st.toggle("Run Multi-Point Staff Sensitivity Curve (Actual CP-SAT Solves)", value=False, key="ops_sweep_toggle"):
        pol_json = json.dumps(active_policy.to_dict(), sort_keys=True)
        _ = pol_json
        sweep_df = sweep_staff_counts(
            base_staff_counts=staff_counts,
            deltas=(-24, -18, -12, -6, 0, 6, 12),
            surge_multiplier=float(surge),
            time_limit_seconds=1.5,
            policy=active_policy,
        )
        fig = go.Figure()
        fig.add_trace(go.Scatter(x=sweep_df["Total Nurses"], y=sweep_df["Coverage (%)"], mode="lines+markers", name="Coverage (%)", line=dict(color="#2563EB", width=2.5)))
        fig.add_trace(go.Scatter(x=sweep_df["Total Nurses"], y=sweep_df["Slot Compliance (%)"], mode="lines+markers", name="Slot Compliance (%)", line=dict(color="#10B981", width=2.2, dash="dash")))
        fig.update_layout(height=280, margin=dict(l=28, r=12, t=28, b=32), paper_bgcolor="#FFFFFF", plot_bgcolor="#FFFFFF")
        st.plotly_chart(fig, width="stretch", config={"responsive": True, "displayModeBar": False})
        st.dataframe(sweep_df, width="stretch", hide_index=True)

    render_footer()


def show_role_preferences_view(back_page: str) -> None:
    """Clean preferences and Sign Out page for Doctor, Nurse, and Operations Manager roles."""
    from services.auth_service import get_current_user

    user = get_current_user()
    if not user:
        st.error("Authentication required.")
        return

    u_initials, u_name = get_user_display_context()
    render_top_nav(HOSPITAL_NAME, get_system_timestamp(), u_initials, u_name, show_notifications=False, show_shift=False)

    h1, h2, h3 = st.columns([4.4, 1.35, 1.15], vertical_alignment="center")
    with h1:
        st.markdown(
            f"<h2 style='font-weight:800;color:#0F172A;margin:0;'>⚙️ {escape_html(t('adm_settings_title'))} "
            f"<span style='font-size:0.78rem;background:#EFF6FF;color:#1D4ED8;padding:0.2rem 0.6rem;border-radius:6px;'>{escape_html(user.get('role', ''))}</span></h2>",
            unsafe_allow_html=True,
        )
    with h2:
        if st.button("← Back", key="btn_role_pref_back", width="stretch", type="secondary"):
            st.session_state["current_page"] = back_page
            st.rerun()
    with h3:
        if st.button(t("sign_out"), key="btn_role_pref_signout", width="stretch", type="primary"):
            logout_user()
            st.rerun()

    cur_lang = get_current_language()
    with st.container(border=True):
        st.markdown(f"<div style='font-size:1.02rem;font-weight:700;color:#0F172A;margin-bottom:0.45rem;'>🌐 {escape_html(t('set_lang_prefs_hdr'))}</div>", unsafe_allow_html=True)
        l1, l2 = st.columns([3.2, 1.3], vertical_alignment="center")
        with l1:
            selected_lang = st.radio(
                t("language_label"),
                options=list(SUPPORTED_LANGUAGES),
                index=list(SUPPORTED_LANGUAGES).index(cur_lang),
                format_func=lambda code: _LANG_LABELS.get(code, code),
                horizontal=True,
                key="role_settings_lang_radio",
                label_visibility="collapsed",
            )
        with l2:
            if st.button(t("set_apply_lang_btn"), type="primary", width="stretch", key="btn_role_save_lang"):
                if selected_lang != cur_lang:
                    set_current_language(selected_lang, persist=True)
                    st.rerun()

    with st.container(border=True):
        st.markdown("<div style='font-size:1.02rem;font-weight:700;color:#0F172A;margin-bottom:0.35rem;'>👤 Active Session</div>", unsafe_allow_html=True)
        s1, s2 = st.columns(2)
        with s1:
            st.caption(f"**Username:** `{user.get('username', '-')}`")
            st.caption(f"**Full Name:** {user.get('full_name', '-')}")
        with s2:
            st.caption(f"**Role:** `{user.get('role', '-')}`")
            st.caption(f"**Department:** {user.get('department', '-')}")

    render_footer()
