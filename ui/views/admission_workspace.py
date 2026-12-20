"""
VitalOptima Admission Officer Workspace View
Dedicated workspace for Patient Registration, Real-Time Bed Allocation, Active Roster Management,
and Safe Patient Discharge with Automatic Synchronization Telemetry.
"""
import streamlit as st
import pandas as pd
from datetime import datetime
from config import HOSPITAL_NAME, get_system_timestamp
from localization import t
from services.auth_service import get_current_user, has_permission
from services.admission_service import (
    get_all_departments, get_available_beds_for_department,
    create_patient_admission, transfer_patient, discharge_patient,
    get_active_admissions, recommend_bed_assignment
)


def _render_registration_section(user: dict):
    st.markdown("""
    <div style="margin-bottom: 0.85rem;">
        <h4 style="margin: 0; color: #0F172A; font-weight: 700; font-size: 1.15rem;">Patient Admission & Bed Allocation Protocol</h4>
        <p style="margin: 0; font-size: 0.8rem; color: #64748B;">
            Collect required patient details, verify live bed availability, and execute atomic admission.
        </p>
    </div>
    """, unsafe_allow_html=True)

    depts_info = get_all_departments()
    dept_names = [d["department"] for d in depts_info if d.get("total_capacity", 0) > 0]
    if not dept_names:
        dept_names = ["Medicine", "Surgery", "Orthopedics", "Pediatrics", "Obstetrics", "Medical ICU", "Surgical ICU"]

    col_f1, col_f2 = st.columns([1.2, 1.0], gap="medium")

    with col_f1:
        with st.container(border=True):
            st.markdown("<div style='font-size: 0.88rem; font-weight: 700; color: #1E293B; margin-bottom: 0.5rem;'>Patient Demographics & Clinical Intake</div>", unsafe_allow_html=True)

            p_c1, p_c2 = st.columns(2)
            with p_c1:
                default_mrn = f"PAT-{int(datetime.utcnow().timestamp()) % 100000:05d}"
                in_patient_id = st.text_input("Patient ID / MRN *", value=default_mrn, help="Hospital Unique Medical Record Number")
            with p_c2:
                in_patient_name = st.text_input("Patient Full Name *", placeholder="e.g. Ramesh Chandra")

            p_c3, p_c4 = st.columns(2)
            with p_c3:
                in_age = st.number_input(t("adm_age"), min_value=0, max_value=120, value=45, step=1)
            with p_c4:
                in_gender = st.selectbox(t("adm_gender"), ["Male", "Female", "Other"])

            st.markdown("<div style='margin-top: 0.4rem; font-size: 0.88rem; font-weight: 700; color: #1E293B;'>Department & Admission Workflow</div>", unsafe_allow_html=True)

            a_c1, a_c2, a_c3 = st.columns(3)
            with a_c1:
                sel_dept = st.selectbox(t("adm_dept_lbl"), dept_names, key="admit_sel_dept")
            with a_c2:
                sel_type = st.selectbox(t("adm_class_lbl"), ["Emergency", "Elective", "Urgent", "Transfer"])
            with a_c3:
                sel_isolation = st.selectbox(
                    "Isolation Rule",
                    ["Standard", "Contact Isolation", "Airborne / Negative Pressure"],
                    key="admit_sel_isolation",
                )

            iso_required = sel_isolation != "Standard"
            bed_rec = recommend_bed_assignment(sel_dept, sel_type, isolation_required=iso_required)
            if bed_rec.get("recommended"):
                rec_dept = bed_rec["department"]
                rec_bed = bed_rec["bed_number"]
                rec_tag = "Overflow" if bed_rec.get("is_overflow") else "Primary"
                st.info(f"🤖 **Optimizer Recommendation ({rec_tag}):** **{rec_bed}** in **{rec_dept}** — {bed_rec['reason']}")
                effective_dept = rec_dept
            else:
                st.warning(f"⚠️ **Optimizer Notice:** {bed_rec.get('reason')}")
                effective_dept = sel_dept

            # Dynamic available beds for effective department
            available_beds = get_available_beds_for_department(effective_dept)
            bed_options = ["None (Holding / Outpatient)"] + available_beds
            default_bed_idx = 1 if available_beds else 0
            if bed_rec.get("recommended") and bed_rec.get("bed_number") in available_beds:
                default_bed_idx = bed_options.index(bed_rec["bed_number"])

            sel_bed_choice = st.selectbox(
                f"Select Available Bed in {effective_dept} ({len(available_beds)} Free Beds)",
                bed_options,
                index=default_bed_idx,
                help="Only unoccupied beds are selectable to prevent double-allocation"
            )
            allocated_bed = None if sel_bed_choice.startswith("None") else sel_bed_choice

            in_notes = st.text_area(t("adm_notes_lbl"), placeholder=t("adm_notes_ph"))

            st.markdown("<div style='height: 0.35rem;'></div>", unsafe_allow_html=True)
            if st.button(t("adm_confirm_btn"), type="primary", width="stretch"):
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
                            actor_user=user
                        )
                        st.success(t("adm_recorded_ok", admission_id=res['admission_id']))
                        st.info(t("adm_assigned_info", department=res['department'], bed=res['bed_number'] or 'General Holding'))
                        st.toast(f"Admission #{res['admission_id']} saved to database!")
                        st.rerun()
                    except Exception as e:
                        st.error(t("adm_failed", err=str(e)))

    with col_f2:
        with st.container(border=True):
            st.markdown(f"<div style='font-size: 0.88rem; font-weight: 700; color: #1E293B; margin-bottom: 0.4rem;'>{t('adm_realtime_avail', dept=sel_dept)}</div>", unsafe_allow_html=True)

            # Department stats
            cur_dept_info = next((d for d in depts_info if d["department"].lower() == sel_dept.lower()), None)
            if cur_dept_info:
                tot_c = int(cur_dept_info.get("total_capacity", 0))
                occ_c = int(cur_dept_info.get("occupied_capacity", 0))
                av_c = int(cur_dept_info.get("available_capacity", 0))
                unav_c = int(cur_dept_info.get("unavailable_capacity", 0))
                rate_c = round(occ_c / tot_c * 100, 1) if tot_c > 0 else 0

                c_a, c_b = st.columns(2)
                with c_a:
                    st.metric(t("adm_total_bed_cap"), f"{tot_c} {t('beds_unit')}")
                    st.metric(t("adm_curr_occupied"), f"{occ_c} {t('beds_unit')}", f"{rate_c}%")
                with c_b:
                    st.metric(t("adm_avail_for_adm"), f"{av_c} {t('beds_unit')}")
                    st.metric(t("adm_offline_clean"), f"{unav_c} {t('beds_unit')}")

                st.progress(min(1.0, max(0.0, rate_c / 100.0)), text=f"Ward Occupancy: {rate_c}%")

            st.markdown("<div style='height: 0.5rem;'></div>", unsafe_allow_html=True)
            st.markdown("""
            <div style="background: #F1F5F9; border-radius: 6px; padding: 0.65rem; font-size: 0.76rem; color: #475569; line-height: 1.45;">
                <b>🛡️ Concurrency & Integrity Protections Active:</b>
                <ul style="margin: 0.25rem 0 0 1rem; padding: 0;">
                    <li>Re-entrant locks prevent two officers from booking the same bed simultaneously.</li>
                    <li>Occupancy counts are updated inside atomic SQLite/Postgres transactions.</li>
                    <li>Telemetry automatically updates the Admin Command Center within seconds.</li>
                </ul>
            </div>
            """, unsafe_allow_html=True)


def _render_roster_section(user: dict):
    active_admissions = get_active_admissions()

    st.markdown("""
    <div style="margin-bottom: 0.85rem;">
        <h4 style="margin: 0; color: #0F172A; font-weight: 700; font-size: 1.15rem;">Active Inpatient Census & Safe Discharge</h4>
        <p style="margin: 0; font-size: 0.8rem; color: #64748B;">
            Review currently admitted patients across hospital wards and execute clinical discharge with immediate bed release.
        </p>
    </div>
    """, unsafe_allow_html=True)

    f_col1, f_col2, f_col3 = st.columns([1.4, 2.2, 1.0])
    with f_col1:
        all_dept_filters = ["All Departments"] + sorted(list(set([a["department"] for a in active_admissions])))
        chosen_dept = st.selectbox(t("adm_filter_dept"), all_dept_filters, key="roster_filter_dept")
    with f_col2:
        search_query = st.text_input(t("adm_search_patient"), placeholder=t("adm_search_ph"))
    with f_col3:
        st.markdown("<div style='height: 1.65rem;'></div>", unsafe_allow_html=True)
        if st.button("🔄 Sync FHIR", key="roster_sync_fhir_btn", width="stretch"):
            from services.fhir_sync_service import process_fhir_sync_queue, sync_incoming_encounters
            in_res = sync_incoming_encounters(actor_user=user)
            out_res = process_fhir_sync_queue(ignore_backoff=True, include_untracked_local=True)
            if in_res.get("success"):
                st.toast(f"FHIR Sync: {in_res['imported']} admitted, {in_res['discharged']} discharged, {out_res['synced']} outbound synced.")
            else:
                st.warning(f"FHIR sync notice: {'; '.join(in_res.get('errors') or ['Server unreachable'])}")
            st.rerun()

    filtered_roster = active_admissions
    if chosen_dept != "All Departments":
        filtered_roster = [a for a in filtered_roster if a["department"] == chosen_dept]
    if search_query.strip():
        sq = search_query.strip().lower()
        filtered_roster = [
            a for a in filtered_roster
            if sq in str(a.get("patient_name", "")).lower() or
               sq in str(a.get("patient_id", "")).lower() or
               sq in str(a.get("bed_number", "")).lower() or
               sq in str(a.get("admission_id", "")).lower()
        ]

    if not filtered_roster:
        st.info(t("adm_no_active"))
    else:
        # Display roster table
        def _fmt_sync(val: str) -> str:
            s = str(val or "PENDING").upper()
            if s == "SYNCED":
                return "SYNCED"
            if s == "FAILED":
                return "SYNC FAILED"
            return "SYNC PENDING"

        roster_df = pd.DataFrame([{
            "Admission ID": a["admission_id"],
            "Patient ID": a["patient_id"],
            "Patient Name": a["patient_name"],
            "Age/Sex": f"{a.get('age', '-')} / {a.get('gender', '-')}",
            "Department": a["department"],
            "Bed Assigned": a.get("bed_number") or "Unassigned",
            "Source": str(a.get("data_source") or "LOCAL").upper(),
            "FHIR Encounter": a.get("fhir_encounter_id") or "—",
            "Sync Status": _fmt_sync(a.get("fhir_sync_status")),
            "Admission Type": a["admission_type"],
            "Admitted At": a["admitted_at"],
            "Status": a["status"]
        } for a in filtered_roster])

        st.dataframe(roster_df, width="stretch", hide_index=True)

        # Discharge Action Card
        st.markdown("<div style='height: 0.5rem;'></div>", unsafe_allow_html=True)
        with st.container(border=True):
            st.markdown(f"<div style='font-size: 0.88rem; font-weight: 700; color: #1E293B; margin-bottom: 0.35rem;'>{t('adm_transfer_hdr')}</div>", unsafe_allow_html=True)
            transfer_options = {
                f"{a['admission_id']} — {a['patient_name']} ({a['department']} | Bed: {a.get('bed_number', 'None')})": a
                for a in filtered_roster
            }
            transfer_label = st.selectbox(
                t("adm_sel_transfer"),
                list(transfer_options.keys()),
                key="transfer_sel_patient"
            )
            selected_transfer = transfer_options.get(transfer_label)
            dept_names = [d["department"] for d in get_all_departments() if d.get("total_capacity", 0) > 0]
            transfer_dept = st.selectbox(
                t("adm_dest_dept"),
                dept_names,
                key="transfer_destination_department"
            )
            transfer_beds = get_available_beds_for_department(transfer_dept)
            transfer_bed = st.selectbox(
                t("adm_dest_bed"),
                transfer_beds,
                key="transfer_destination_bed"
            ) if transfer_beds else None
            transfer_notes = st.text_input(
                t("adm_transfer_notes"),
                placeholder="Clinical reason and receiving team...",
                key="transfer_notes"
            )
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
                            actor_user=user
                        )
                        st.success(
                            f"✅ {transfer_result['patient_name']} transferred to "
                            f"{transfer_result['department']} / {transfer_result['bed_number']}."
                        )
                        st.rerun()
                    except Exception as ex:
                        st.error(f"❌ Transfer Failed: {str(ex)}")

        with st.container(border=True):
            st.markdown(f"<div style='font-size: 0.88rem; font-weight: 700; color: #1E293B; margin-bottom: 0.35rem;'>{t('adm_discharge_hdr')}</div>", unsafe_allow_html=True)

            d_c1, d_c2 = st.columns([1.5, 2.5])
            with d_c1:
                discharge_options = {
                    f"{a['admission_id']} — {a['patient_name']} ({a['department']} | Bed: {a.get('bed_number', 'None')})": a['admission_id']
                    for a in filtered_roster
                }
                selected_patient_label = st.selectbox(
                    t("adm_sel_discharge"),
                    list(discharge_options.keys()),
                    key="discharge_sel_patient"
                )
                target_admission_id = discharge_options.get(selected_patient_label)

            with d_c2:
                discharge_notes = st.text_input(t("adm_discharge_notes"), placeholder="Discharged stable to home, prescription given, follow-up scheduled...")

            if st.button(t("adm_discharge_btn"), type="secondary", width="stretch"):
                if not target_admission_id:
                    st.error(t("adm_sel_discharge_err"))
                else:
                    try:
                        dis_res = discharge_patient(
                            admission_id=target_admission_id,
                            discharge_notes=discharge_notes,
                            actor_user=user
                        )
                        st.success(f"✅ Patient **{dis_res['patient_name']}** successfully discharged! Bed **{dis_res['released_bed'] or 'N/A'}** has been released back into hospital inventory.")
                        st.toast("Discharge recorded. Operational metrics synchronized.")
                        st.rerun()
                    except Exception as ex:
                        st.error(f"❌ Discharge Failed: {str(ex)}")


def _render_capacity_matrix():
    st.markdown(f"""
    <div style="margin-bottom: 0.85rem;">
        <h4 style="margin: 0; color: #0F172A; font-weight: 700; font-size: 1.15rem;">{t('adm_matrix_hdr')}</h4>
        <p style="margin: 0; font-size: 0.8rem; color: #64748B;">
            Authoritative real-time occupancy counts maintained by atomic transactional handlers.
        </p>
    </div>
    """, unsafe_allow_html=True)

    dept_matrix = get_all_departments()
    if dept_matrix:
        matrix_df = pd.DataFrame([{
            "Resource Code": d["resource_id"],
            "Department": d["department"],
            "Resource Type": d["resource_type"],
            "Total Capacity": d["total_capacity"],
            "Occupied": d["occupied_capacity"],
            "Available": d["available_capacity"],
            "Offline / Maint": d["unavailable_capacity"],
            "Occupancy Rate": f"{round((d['occupied_capacity'] / d['total_capacity'] * 100), 1)}%" if d['total_capacity'] > 0 else "0.0%"
        } for d in dept_matrix])

        st.dataframe(matrix_df, width="stretch", hide_index=True)


def render_live_admission_workspace(user: dict, section="register"):
    if section == "register":
        _render_registration_section(user)
    elif section == "roster":
        _render_roster_section(user)
    elif section == "matrix":
        _render_capacity_matrix()
    else:
        raise ValueError(f"Unknown admission section: {section}")


def show_admission_workspace(section="register"):
    """Main entrypoint for the Admission Officer Workspace view."""
    user = get_current_user()
    if not user:
        st.error(t("adm_auth_req"))
        return

    # Check least-privilege permission
    if not has_permission(user, "admissions.view"):
        st.error(t("adm_access_denied"))
        return

    from ui.components import render_top_nav, render_footer
    render_top_nav(HOSPITAL_NAME, get_system_timestamp(), user.get("username", "AD")[:2].upper(), user.get("full_name", "Admission Officer"))

    render_live_admission_workspace(user, section=section)
    render_footer()
