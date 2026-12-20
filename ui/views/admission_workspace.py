"""
VitalOptima Admission Officer Workspace View
Dedicated workspace for Patient Registration, Real-Time Bed Allocation, Active Roster Management,
Department Capacity Visualization, and Officer Preferences matching the Admin dashboard design.
"""
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from config import HOSPITAL_NAME, get_greeting, get_system_timestamp, utc_now
from localization import SUPPORTED_LANGUAGES, get_current_language, set_current_language, t
from services.admission_service import (
    create_patient_admission,
    discharge_patient,
    get_active_admissions,
    get_all_departments,
    get_available_beds_for_department,
    get_designated_isolation_beds,
    get_live_bed_metrics,
    recommend_bed_assignment,
    transfer_patient,
)
from services.auth_service import get_current_user, has_permission, logout_user
from ui.components import (
    escape_html,
    format_safe_ui_error,
    render_footer,
    render_kpi_card_compact,
    render_top_nav,
)
from ui.navigation import ADMISSION_REGISTER_PAGE

_OFFICER_LANG_LABELS = {
    "en": "English",
    "te": "తెలుగు (Telugu)",
    "hi": "हिन्दी (Hindi)",
}


def _render_officer_header_and_kpis(user: dict, depts_info: list[dict], active_count: int):
    """Render Admin-aligned welcome header, live telemetry bar, and 4 compact KPI cards."""
    full_name = user.get("full_name") or "Admission Officer"
    greeting_title, _ = get_greeting(full_name)

    st.markdown(
        f"""
        <div class="welcome-header-container" style="display: flex; justify-content: space-between; align-items: center; background: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 12px; padding: 0.75rem 1.25rem; margin-bottom: 0.65rem; width: 100%; box-sizing: border-box;">
            <div>
                <div style="color: #3B82F6; font-size: 0.76rem; font-weight: 700; text-transform: uppercase; letter-spacing: 0.05em; margin-bottom: 0.15rem;">{escape_html(t('adm_control_center'))}</div>
                <h1 style="font-size: 1.35rem; font-weight: 800; color: #0F172A; margin: 0; letter-spacing: -0.02em;">{escape_html(greeting_title)}</h1>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    metrics = get_live_bed_metrics()
    sync_v = metrics.get("sync_version", 1)
    sync_time = metrics.get("last_updated", "")

    col_status_info, col_status_action = st.columns([5, 1])
    with col_status_info:
        st.html(
            f"""
            <div style="display: flex; align-items: center; gap: 0.4rem; background: #F8FAFC; border: 1px solid #E2E8F0; padding: 0.38rem 0.75rem; border-radius: 6px; margin-bottom: 0.65rem; font-size: 0.75rem; color: #475569;">
                <span style="color: #10B981; font-size: 0.85rem;">●</span>
                <b>{escape_html(t('adm_live_telemetry_hdr'))}</b> Synced with Hospital DB (Cycle #{sync_v} • Auto-refresh: 15s • Updated: {escape_html(sync_time or 'Just now')})
            </div>
            """
        )
    with col_status_action:
        if st.button("🔄 Refresh", key="adm_manual_refresh", help="Re-sync bed counts from database", width="stretch"):
            try:
                st.rerun(scope="fragment")
            except Exception:
                st.rerun()

    gen_occ = int(metrics.get("general_occupied", 0))
    gen_tot = int(metrics.get("general_total", 0))
    gen_rate = metrics.get("general_rate", 0)
    gen_avail = int(metrics.get("general_available", 0))

    icu_occ = int(metrics.get("icu_occupied", 0))
    icu_tot = int(metrics.get("icu_total", 0))
    icu_rate = metrics.get("icu_rate", 0)
    icu_avail = int(metrics.get("icu_available", 0))

    ed_rows = [d for d in depts_info if str(d.get("department", "")).startswith("ED ")]
    ed_tot = sum(int(d.get("total_capacity", 0)) for d in ed_rows)
    ed_occ = sum(int(d.get("occupied_capacity", 0)) for d in ed_rows)
    ed_avail = sum(int(d.get("available_capacity", 0)) for d in ed_rows)
    ed_rate = round((ed_occ / ed_tot * 100), 1) if ed_tot > 0 else 0.0

    total_inpatient_cap = max(1, gen_tot + icu_tot)
    roster_pct = round(min(100.0, (active_count / total_inpatient_cap) * 100), 1)
    total_free_beds = gen_avail + icu_avail

    k1, k2, k3, k4 = st.columns(4)
    with k1:
        st.html(
            render_kpi_card_compact(
                "🛏️",
                t("general_beds"),
                gen_occ,
                gen_tot,
                t("occupied"),
                gen_rate,
                "#3B82F6",
                gen_avail,
                t("available"),
                "#10B981",
            )
        )
    with k2:
        st.html(
            render_kpi_card_compact(
                "🫀",
                t("icu_beds"),
                icu_occ,
                icu_tot,
                t("occupied"),
                icu_rate,
                "#8B5CF6",
                icu_avail,
                t("available"),
                "#10B981",
            )
        )
    with k3:
        st.html(
            render_kpi_card_compact(
                "🚨",
                "ED & Trauma Beds",
                ed_occ,
                ed_tot,
                t("occupied"),
                ed_rate,
                "#06B6D4",
                ed_avail,
                t("available"),
                "#10B981",
            )
        )
    with k4:
        st.html(
            render_kpi_card_compact(
                "📋",
                t("adm_current_roster"),
                active_count,
                gen_tot + icu_tot,
                "Admitted",
                roster_pct,
                "#10B981",
                total_free_beds,
                t("available"),
                "#10B981",
            )
        )

    st.markdown("<div style='height: 0.55rem;'></div>", unsafe_allow_html=True)


def _render_ward_donut(dept_name: str, occ_c: int, av_c: int, unav_c: int):
    """Render a clean compact Plotly donut chart for selected department bed status."""
    fig = go.Figure(
        data=[
            go.Pie(
                labels=["Occupied", "Available", "Offline / Cleaning"],
                values=[max(0, occ_c), max(0, av_c), max(0, unav_c)],
                hole=0.64,
                marker=dict(colors=["#3B82F6", "#10B981", "#CBD5E1"], line=dict(color="#FFFFFF", width=2)),
                textinfo="value",
                textfont=dict(size=12, color="#0F172A"),
                hovertemplate="%{label}: %{value} beds (%{percent})<extra></extra>",
                sort=False,
            )
        ]
    )
    fig.update_layout(
        height=205,
        margin=dict(l=6, r=6, t=8, b=8),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        showlegend=True,
        legend=dict(orientation="h", yanchor="bottom", y=-0.18, xanchor="center", x=0.5, font=dict(size=11)),
        annotations=[
            dict(
                text=f"<b>{occ_c + av_c + unav_c}</b><br><span style='font-size:10px;color:#64748B'>{dept_name[:14]}</span>",
                x=0.5,
                y=0.5,
                font=dict(size=15, color="#0F172A"),
                showarrow=False,
            )
        ],
    )
    st.plotly_chart(fig, width="stretch", config={"displayModeBar": False})


def _render_registration_section(user: dict, depts_info: list[dict]):
    dept_names = [d["department"] for d in depts_info if d.get("total_capacity", 0) > 0]
    if not dept_names:
        dept_names = ["Medicine", "Surgery", "Orthopedics", "Pediatrics", "Obstetrics", "Medical ICU", "Surgical ICU"]

    col_f1, col_f2 = st.columns([1.32, 1.0], gap="medium")

    with col_f1:
        with st.container(border=True):
            st.markdown(
                f"<div style='font-size: 0.96rem; font-weight: 800; color: #0F172A; margin-bottom: 0.5rem;'>{escape_html(t('adm_form_title'))}</div>",
                unsafe_allow_html=True,
            )

            p_c1, p_c2 = st.columns(2)
            with p_c1:
                default_mrn = f"PAT-{int(utc_now().timestamp()) % 100000:05d}"
                in_patient_id = st.text_input(t("adm_patient_id_lbl"), value=default_mrn, key="adm_in_patient_id")
            with p_c2:
                in_patient_name = st.text_input(
                    t("adm_patient_name_lbl"),
                    placeholder=t("adm_patient_name_ph"),
                    key="adm_in_patient_name",
                )

            p_c3, p_c4 = st.columns(2)
            with p_c3:
                in_age = st.number_input(t("adm_age"), min_value=0, max_value=120, value=45, step=1, key="adm_in_age")
            with p_c4:
                in_gender = st.selectbox(t("adm_gender"), ["Male", "Female", "Other"], key="adm_in_gender")

            a_c1, a_c2, a_c3 = st.columns(3)
            with a_c1:
                sel_dept = st.selectbox(t("adm_dept_lbl"), dept_names, key="admit_sel_dept")
            with a_c2:
                sel_type = st.selectbox(t("adm_class_lbl"), ["Emergency", "Elective", "Urgent", "Transfer"], key="admit_sel_type")
            with a_c3:
                sel_isolation = st.selectbox(
                    t("isolation_rule"),
                    ["isolation_standard", "isolation_contact", "isolation_airborne"],
                    format_func=t,
                    key="admit_sel_isolation",
                )

            iso_required = sel_isolation != "isolation_standard"
            isolation_type = "airborne" if sel_isolation == "isolation_airborne" else "contact"
            bed_rec = recommend_bed_assignment(
                sel_dept, sel_type, isolation_required=iso_required, isolation_type=isolation_type
            )
            if bed_rec.get("recommended"):
                rec_dept = bed_rec["department"]
                rec_bed = bed_rec["bed_number"]
                rec_tag = t("adm_rec_overflow") if bed_rec.get("is_overflow") else t("adm_rec_primary")
                st.info(t("adm_rec_banner", tag=rec_tag, bed=rec_bed, dept=rec_dept))
                effective_dept = rec_dept
            else:
                st.warning(t("isolation_no_bed") if iso_required else f"⚠️ **Capacity Notice:** {bed_rec.get('reason')}")
                effective_dept = sel_dept

            available_beds = get_available_beds_for_department(effective_dept)
            if iso_required:
                designated = get_designated_isolation_beds(isolation_type)
                available_beds = [bed for bed in available_beds if bed.upper() in designated]
            bed_options = [t("adm_none_holding")] + available_beds
            default_bed_idx = 1 if available_beds else 0
            if bed_rec.get("recommended") and bed_rec.get("bed_number") in available_beds:
                default_bed_idx = bed_options.index(bed_rec["bed_number"])

            sel_bed_choice = st.selectbox(
                t("adm_assigned_bed_lbl", dept=effective_dept, count=len(available_beds)),
                bed_options,
                index=default_bed_idx,
                key="admit_sel_bed",
            )
            allocated_bed = None if sel_bed_choice == bed_options[0] else sel_bed_choice

            in_notes = st.text_area(
                t("adm_notes_lbl"),
                placeholder=t("adm_notes_ph"),
                height=78,
                key="adm_in_notes",
            )

            if st.button(t("adm_confirm_btn"), type="primary", width="stretch", key="adm_submit_btn"):
                if not in_patient_name.strip():
                    st.error(t("adm_name_req"))
                elif not in_patient_id.strip():
                    st.error(t("adm_id_req"))
                else:
                    try:
                        res = create_patient_admission(
                            patient_id=in_patient_id,
                            patient_name=in_patient_name,
                            department=effective_dept,
                            admission_type=sel_type,
                            age=int(in_age),
                            gender=in_gender,
                            bed_number=allocated_bed,
                            clinical_notes=in_notes,
                            actor_user=user,
                            isolation_required=iso_required,
                            isolation_type=isolation_type if iso_required else None,
                        )
                        st.success(t("adm_recorded_ok", admission_id=res["admission_id"]))
                        st.info(t("adm_assigned_info", department=res["department"], bed=res["bed_number"] or t("adm_general_holding")))
                        st.toast(f"Admission #{res['admission_id']} saved to database!")
                        st.rerun()
                    except Exception as e:
                        st.error(t("adm_failed", err=format_safe_ui_error(e)))

    with col_f2:
        with st.container(border=True):
            st.markdown(
                f"<div style='font-size: 0.96rem; font-weight: 800; color: #0F172A; margin-bottom: 0.55rem;'>{escape_html(t('adm_realtime_avail', dept=sel_dept))}</div>",
                unsafe_allow_html=True,
            )

            cur_dept_info = next((d for d in depts_info if d["department"].lower() == sel_dept.lower()), None)
            if cur_dept_info:
                tot_c = int(cur_dept_info.get("total_capacity", 0))
                occ_c = int(cur_dept_info.get("occupied_capacity", 0))
                av_c = int(cur_dept_info.get("available_capacity", 0))
                unav_c = int(cur_dept_info.get("unavailable_capacity", 0))
                rate_c = round(occ_c / tot_c * 100, 1) if tot_c > 0 else 0.0

                w1, w2 = st.columns(2)
                with w1:
                    st.html(
                        render_kpi_card_compact(
                            "🛏️",
                            "Ward Occupancy",
                            occ_c,
                            tot_c,
                            t("beds_unit"),
                            rate_c,
                            "#3B82F6",
                            av_c,
                            t("available"),
                            "#10B981",
                        )
                    )
                with w2:
                    avail_pct = round(av_c / tot_c * 100, 1) if tot_c > 0 else 0.0
                    st.html(
                        render_kpi_card_compact(
                            "✅",
                            "Ready for Intake",
                            av_c,
                            tot_c,
                            t("beds_unit"),
                            avail_pct,
                            "#10B981",
                            unav_c,
                            "Offline",
                            "#94A3B8",
                        )
                    )

                _render_ward_donut(sel_dept, occ_c, av_c, unav_c)

                bed_pills = ", ".join(available_beds[:6]) if available_beds else "None"
                if len(available_beds) > 6:
                    bed_pills += f" (+{len(available_beds) - 6} more)"
                st.caption(f"**Open beds in {effective_dept}:** {bed_pills}")


def _render_roster_section(user: dict, depts_info: list[dict], active_admissions: list[dict]):
    st.markdown(
        "<div style='font-size: 1.02rem; font-weight: 800; color: #0F172A; margin-bottom: 0.45rem;'>Active Inpatient Roster</div>",
        unsafe_allow_html=True,
    )

    if flash_roster := st.session_state.pop("_roster_fhir_flash", None):
        st.info(flash_roster)
    if warn_roster := st.session_state.pop("_roster_fhir_warn", None):
        st.warning(warn_roster)

    f_col1, f_col2, f_col3 = st.columns([1.4, 2.2, 1.0], vertical_alignment="bottom")
    with f_col1:
        all_dept_filters = ["All Departments"] + sorted({a["department"] for a in active_admissions})
        chosen_dept = st.selectbox(t("adm_filter_dept"), all_dept_filters, key="roster_filter_dept")
    with f_col2:
        search_query = st.text_input(t("adm_search_patient"), placeholder=t("adm_search_ph"), key="roster_search_input")
    with f_col3:
        if st.button("🔄 Sync FHIR", key="roster_sync_fhir_btn", width="stretch"):
            from services.fhir_sync_service import process_fhir_sync_queue, sync_incoming_encounters

            in_res = sync_incoming_encounters(actor_user=user)
            out_res = process_fhir_sync_queue(ignore_backoff=False, include_untracked_local=True)
            if in_res.get("success"):
                msg = f"FHIR Sync: {in_res['imported']} admitted, {in_res['discharged']} discharged, {out_res['synced']} outbound synced."
                st.session_state["_roster_fhir_flash"] = msg
                st.toast(msg)
            else:
                st.session_state["_roster_fhir_warn"] = (
                    f"FHIR sync notice: {'; '.join(in_res.get('errors') or ['Server unreachable'])}"
                )
            st.rerun()

    filtered_roster = active_admissions
    if chosen_dept != "All Departments":
        filtered_roster = [a for a in filtered_roster if a["department"] == chosen_dept]
    if search_query.strip():
        sq = search_query.strip().lower()
        filtered_roster = [
            a
            for a in filtered_roster
            if sq in str(a.get("patient_name", "")).lower()
            or sq in str(a.get("patient_id", "")).lower()
            or sq in str(a.get("bed_number", "")).lower()
            or sq in str(a.get("admission_id", "")).lower()
        ]

    if not filtered_roster:
        st.info(t("adm_no_active"))
        return

    def _fmt_sync(val: str) -> str:
        s = str(val or "PENDING").upper()
        if s == "SYNCED":
            return "SYNCED"
        if s == "FAILED":
            return "SYNC FAILED"
        return "SYNC PENDING"

    roster_df = pd.DataFrame(
        [
            {
                "Admission ID": a["admission_id"],
                "Patient ID": a["patient_id"],
                "Patient Name": a["patient_name"],
                "Age/Sex": f"{a.get('age', '-')} / {a.get('gender', '-')}",
                "Department": a["department"],
                "Bed Assigned": a.get("bed_number") or "Unassigned",
                "Source": str(a.get("data_source") or "LOCAL").upper(),
                "Sync Status": _fmt_sync(a.get("fhir_sync_status")),
                "Admission Type": a["admission_type"],
                "Admitted At": a["admitted_at"],
            }
            for a in filtered_roster
        ]
    )
    st.dataframe(roster_df, width="stretch", hide_index=True)

    st.markdown("<div style='height: 0.45rem;'></div>", unsafe_allow_html=True)
    act_col1, act_col2 = st.columns(2, gap="medium")

    with act_col1:
        with st.container(border=True):
            st.markdown(f"<div style='font-size: 0.9rem; font-weight: 700; color: #0F172A; margin-bottom: 0.35rem;'>{escape_html(t('adm_transfer_hdr'))}</div>", unsafe_allow_html=True)
            transfer_options = {
                f"{a['admission_id']} — {a['patient_name']} ({a['department']} | {a.get('bed_number', 'None')})": a
                for a in filtered_roster
            }
            transfer_label = st.selectbox(t("adm_sel_transfer"), list(transfer_options.keys()), key="transfer_sel_patient")
            selected_transfer = transfer_options.get(transfer_label)
            dept_names = [d["department"] for d in depts_info if d.get("total_capacity", 0) > 0]
            td_col1, td_col2 = st.columns(2)
            with td_col1:
                transfer_dept = st.selectbox(t("adm_dest_dept"), dept_names, key="transfer_destination_department")
            transfer_beds = get_available_beds_for_department(transfer_dept)
            with td_col2:
                transfer_bed = st.selectbox(t("adm_dest_bed"), transfer_beds, key="transfer_destination_bed") if transfer_beds else None
            transfer_notes = st.text_input(t("adm_transfer_notes"), placeholder="Clinical reason...", key="transfer_notes")
            if st.button(t("adm_process_transfer"), type="secondary", width="stretch", key="process_patient_transfer"):
                if not selected_transfer:
                    st.error(t("adm_sel_transfer_err"))
                elif not transfer_bed:
                    st.error(t("adm_no_dest_beds"))
                else:
                    try:
                        transfer_result = transfer_patient(
                            admission_id=selected_transfer["admission_id"],
                            target_department=transfer_dept,
                            target_bed_number=transfer_bed,
                            transfer_notes=transfer_notes,
                            actor_user=user,
                        )
                        st.success(f"✅ {transfer_result['patient_name']} transferred to {transfer_result['department']} / {transfer_result['bed_number']}.")
                        st.rerun()
                    except Exception as ex:
                        st.error(f"❌ Transfer Failed: {format_safe_ui_error(ex)}")

    with act_col2:
        with st.container(border=True):
            st.markdown(f"<div style='font-size: 0.9rem; font-weight: 700; color: #0F172A; margin-bottom: 0.35rem;'>{escape_html(t('adm_discharge_hdr'))}</div>", unsafe_allow_html=True)
            discharge_options = {
                f"{a['admission_id']} — {a['patient_name']} ({a['department']} | {a.get('bed_number', 'None')})": a["admission_id"]
                for a in filtered_roster
            }
            selected_patient_label = st.selectbox(t("adm_sel_discharge"), list(discharge_options.keys()), key="discharge_sel_patient")
            target_admission_id = discharge_options.get(selected_patient_label)
            discharge_notes = st.text_input(t("adm_discharge_notes"), placeholder="Discharged stable, follow-up scheduled...", key="discharge_notes_input")
            if st.button(t("adm_discharge_btn"), type="primary", width="stretch", key="btn_process_discharge"):
                if not target_admission_id:
                    st.error(t("adm_sel_discharge_err"))
                else:
                    try:
                        dis_res = discharge_patient(
                            admission_id=target_admission_id,
                            discharge_notes=discharge_notes,
                            actor_user=user,
                        )
                        st.success(f"✅ **{dis_res['patient_name']}** discharged; Bed **{dis_res['released_bed'] or 'N/A'}** released.")
                        st.toast("Discharge recorded. Operational metrics synchronized.")
                        st.rerun()
                    except Exception as ex:
                        st.error(f"❌ Discharge Failed: {format_safe_ui_error(ex)}")


def _render_capacity_matrix(dept_matrix: list[dict]):
    st.markdown(
        f"<div style='font-size: 1.02rem; font-weight: 800; color: #0F172A; margin-bottom: 0.55rem;'>{escape_html(t('adm_matrix_hdr'))}</div>",
        unsafe_allow_html=True,
    )

    if not dept_matrix:
        st.info("No department capacity records available.")
        return

    chart_df = pd.DataFrame(dept_matrix).sort_values(by="occupied_capacity", ascending=True)
    with st.container(border=True):
        st.markdown(
            "<div style='font-size: 0.88rem; font-weight: 700; color: #0F172A; margin-bottom: 0.25rem;'>Departmental Bed Allocation Overview</div>",
            unsafe_allow_html=True,
        )
        fig = go.Figure()
        fig.add_trace(go.Bar(y=chart_df["department"], x=chart_df["occupied_capacity"], name="Occupied", orientation="h", marker_color="#3B82F6"))
        fig.add_trace(go.Bar(y=chart_df["department"], x=chart_df["available_capacity"], name="Available", orientation="h", marker_color="#10B981"))
        fig.add_trace(go.Bar(y=chart_df["department"], x=chart_df["unavailable_capacity"], name="Offline / Maint", orientation="h", marker_color="#CBD5E1"))
        fig.update_layout(
            barmode="stack",
            height=max(280, len(chart_df) * 26 + 50),
            margin=dict(l=10, r=15, t=10, b=10),
            paper_bgcolor="rgba(0,0,0,0)",
            plot_bgcolor="rgba(0,0,0,0)",
            legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1.0),
            xaxis=dict(title="Beds", gridcolor="#F1F5F9"),
            yaxis=dict(title="", automargin=True),
        )
        st.plotly_chart(fig, width="stretch", config={"displayModeBar": False})

    matrix_df = pd.DataFrame(
        [
            {
                "Resource Code": d["resource_id"],
                "Department": d["department"],
                "Resource Type": d["resource_type"],
                "Total Capacity": d["total_capacity"],
                "Occupied": d["occupied_capacity"],
                "Available": d["available_capacity"],
                "Offline / Maint": d["unavailable_capacity"],
                "Occupancy Rate": f"{round((d['occupied_capacity'] / d['total_capacity'] * 100), 1)}%" if d["total_capacity"] > 0 else "0.0%",
            }
            for d in dept_matrix
        ]
    )
    st.dataframe(matrix_df, width="stretch", hide_index=True)


def _render_officer_settings(user: dict):
    """Officer-scoped preferences view matching Admin Settings layout without admin-only or audio clutter."""
    hdr_col, back_col, signout_col = st.columns([4.4, 1.35, 1.15], vertical_alignment="center")
    with hdr_col:
        st.markdown(
            f"""
            <div style="margin-bottom: 0.85rem;">
                <div style="display: flex; align-items: center; gap: 0.5rem;">
                    <h2 style="font-weight: 800; color: #0F172A; margin: 0; font-size: 1.65rem;">⚙️ {escape_html(t('adm_settings_title'))}</h2>
                    <span style="background: #ECFDF5; color: #047857; font-size: 0.74rem; font-weight: 700; padding: 0.2rem 0.6rem; border-radius: 6px; border: 1px solid #A7F3D0;">
                        {escape_html(user.get('role', 'ADMISSION_OFFICER'))}
                    </span>
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )
    with back_col:
        if st.button("← Admissions", key="btn_officer_back_adm", width="stretch", type="secondary"):
            st.session_state["current_page"] = ADMISSION_REGISTER_PAGE
            st.rerun()
    with signout_col:
        if st.button(t("sign_out"), key="btn_officer_settings_signout", width="stretch", type="primary"):
            logout_user()
            st.rerun()

    cur_lang = get_current_language()
    with st.container(border=True):
        st.markdown(
            f"""
            <div style="margin-bottom: 0.45rem;">
                <div style="font-size: 1.02rem; font-weight: 700; color: #0F172A;">🌐 {escape_html(t('set_lang_prefs_hdr'))}</div>
            </div>
            """,
            unsafe_allow_html=True,
        )
        l_col1, l_col2 = st.columns([3.2, 1.3], vertical_alignment="center")
        with l_col1:
            selected_lang_code = st.radio(
                t("language_label"),
                options=list(SUPPORTED_LANGUAGES),
                index=list(SUPPORTED_LANGUAGES).index(cur_lang),
                format_func=lambda code: _OFFICER_LANG_LABELS.get(code, code),
                horizontal=True,
                key="officer_settings_language_radio",
                label_visibility="collapsed",
            )
        with l_col2:
            if st.button(t("set_apply_lang_btn"), type="primary", width="stretch", key="btn_officer_save_language"):
                if selected_lang_code != cur_lang:
                    set_current_language(selected_lang_code, persist=True)
                    st.session_state["officer_lang_saved_notice"] = selected_lang_code
                    st.rerun()
                else:
                    st.info(t("set_lang_already_active"))
        if st.session_state.pop("officer_lang_saved_notice", None):
            st.success(t("set_lang_saved_ok"))

    with st.container(border=True):
        st.markdown(
            "<div style='font-size: 1.02rem; font-weight: 700; color: #0F172A; margin-bottom: 0.4rem;'>👤 Active Session & Quick Controls</div>",
            unsafe_allow_html=True,
        )
        s_c1, s_c2, s_c3 = st.columns(3)
        with s_c1:
            st.caption(f"**User:** `{user.get('username', '-')}`")
            st.caption(f"**Full Name:** {user.get('full_name', '-')}")
        with s_c2:
            st.caption(f"**Role:** `{user.get('role', 'ADMISSION_OFFICER')}`")
            st.caption(f"**Department:** {user.get('department', 'Central Admissions & Triage')}")
        with s_c3:
            if st.button(t("adm_refresh_telemetry_btn"), key="btn_officer_refresh_cache", width="stretch", type="secondary"):
                from services.admission_service import invalidate_caches
                invalidate_caches()
                st.success(t("adm_telemetry_refreshed"))


@st.fragment(run_every="15s")
def _render_officer_telemetry_fragment(user: dict) -> None:
    """Scoped auto-refreshing telemetry strip so occupancy stays current without full-page reruns."""
    depts_fresh = get_all_departments()
    active_fresh = get_active_admissions(actor_user=user)
    _render_officer_header_and_kpis(user, depts_fresh, len(active_fresh))


def render_live_admission_workspace(user: dict, section="register"):
    if section == "settings":
        _render_officer_settings(user)
        return

    _render_officer_telemetry_fragment(user)
    depts_info = get_all_departments()
    active_admissions = get_active_admissions(actor_user=user)

    if section == "register":
        _render_registration_section(user, depts_info)
    elif section == "roster":
        _render_roster_section(user, depts_info, active_admissions)
    elif section == "matrix":
        _render_capacity_matrix(depts_info)
    else:
        raise ValueError(f"Unknown admission section: {section}")


def show_admission_workspace(section="register"):
    """Main entrypoint for the Admission Officer Workspace view."""
    user = get_current_user()
    if not user:
        st.error(t("adm_auth_req"))
        return

    if not has_permission(user, "admissions.view"):
        st.error(t("adm_access_denied"))
        return

    render_top_nav(
        HOSPITAL_NAME,
        get_system_timestamp(),
        user.get("username", "AD")[:2].upper(),
        user.get("full_name", "Admission Officer"),
        show_notifications=False,
        show_shift=False,
    )

    render_live_admission_workspace(user, section=section)
    render_footer()
