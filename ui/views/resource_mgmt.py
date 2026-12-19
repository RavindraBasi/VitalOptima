"""
VitalOptima Resource Management View
Data-driven view based on official department capacity matrix and clinical shift roster,
with Administrator CRUD controls for wards, bed capacities, and clinical shift staffing.
"""
import pandas as pd
import streamlit as st

from config import DATA_DIR, HOSPITAL_NAME, get_system_timestamp
from ui.components import enforce_view_permission, get_user_display_context, render_footer, render_top_nav
from db.postgres import load_department_resources_dataset, load_staffing_roster_dataset
from localization import t
from services.auth_service import get_current_user
from services.resource_service import upsert_department_resource, upsert_staffing_roster_entry


def show_resource_mgmt():
    if not enforce_view_permission("analytics.view"):
        return
    u_initials, u_name = get_user_display_context()
    render_top_nav(HOSPITAL_NAME, get_system_timestamp(), u_initials, u_name)
    active_user = get_current_user()

    st.markdown(f"""
    <div style="margin-bottom: 1.5rem;">
        <h2 style="font-weight: 800; color: #0F172A; margin-bottom: 0.25rem;">{t("res_mgmt_title")}</h2>
        <p style="color: #64748B;">{t("res_mgmt_subtitle")}</p>
    </div>
    """, unsafe_allow_html=True)

    # Load department resources directly from DB with CSV fallback
    df_resources = load_department_resources_dataset()
    if df_resources.empty:
        res_csv = DATA_DIR / "department_resources.csv"
        if res_csv.exists():
            df_resources = pd.read_csv(res_csv)

    tab1, tab2, tab3 = st.tabs([t("tab_bed_capacity"), t("tab_nursing_roster"), t("tab_operating_suites")])

    with tab1:
        st.markdown(f"#### {t('res_ward_matrix_hdr')}")

        bed_rows = df_resources[df_resources["resource_type"].isin(["General Bed", "ICU Bed"])] if not df_resources.empty else pd.DataFrame()
        gen_rows = df_resources[df_resources["resource_type"] == "General Bed"] if not df_resources.empty else pd.DataFrame()
        icu_rows = df_resources[df_resources["resource_type"] == "ICU Bed"] if not df_resources.empty else pd.DataFrame()
        gen_tot = int(gen_rows["total_capacity"].sum()) if not gen_rows.empty else 0
        icu_tot = int(icu_rows["total_capacity"].sum()) if not icu_rows.empty else 0
        total_beds = int(bed_rows["total_capacity"].sum()) if not bed_rows.empty else 0
        occupied_beds = int(bed_rows["occupied_capacity"].sum()) if not bed_rows.empty else 0
        avail_beds = int(bed_rows["available_capacity"].sum()) if not bed_rows.empty else 0
        unavail_beds = int(bed_rows["unavailable_capacity"].sum()) if not bed_rows.empty else 0
        occ_rate = round((occupied_beds / total_beds) * 100, 1) if total_beds > 0 else 0

        c1, c2, c3, c4 = st.columns(4)
        with c1:
            st.metric(t("total_licensed_beds"), f"{total_beds}", delta=f"{gen_tot} Gen + {icu_tot} ICU")
        with c2:
            st.metric(t("occupied_inpatients"), f"{occupied_beds}", delta=f"{occ_rate}%", delta_color="inverse")
        with c3:
            st.metric(t("available_clean_beds"), f"{avail_beds}", delta=t("available"), delta_color="normal")
        with c4:
            st.metric(t("unavailable_maint"), f"{unavail_beds}", delta_color="inverse")

        st.markdown("<div style='height: 0.75rem;'></div>", unsafe_allow_html=True)

        if not df_resources.empty:
            display_df = df_resources.copy()
            display_df["Utilization %"] = (
                (display_df["occupied_capacity"] / display_df["total_capacity"].replace(0, 1)) * 100
            ).round(1).astype(str) + "%"
            display_df = display_df.rename(columns={
                "resource_id": "ID",
                "resource_type": "Resource Type",
                "department": "Department / Service",
                "total_capacity": "Total Capacity",
                "unavailable_capacity": "Unavailable",
                "occupied_capacity": "Occupied",
                "available_capacity": "Available",
                "staffed_capacity": "Staffed Beds",
                "forecast_demand": "Forecast Demand"
            })
            st.dataframe(display_df, width="stretch", hide_index=True)

        with st.expander(t("res_manage_bed_exp"), expanded=False):
            with st.form("form_upsert_resource", clear_on_submit=False):
                rc1, rc2, rc3 = st.columns(3)
                with rc1:
                    res_id_in = st.text_input("Resource ID", placeholder="e.g. GB-MED or GB-NEURO", key="res_crud_id")
                with rc2:
                    res_type_in = st.selectbox(
                        "Resource Type",
                        ["General Bed", "ICU Bed", "Operating Room", "ED Treatment Space"],
                        key="res_crud_type",
                    )
                with rc3:
                    dept_in = st.text_input("Department / Service", placeholder="e.g. Medicine or Neurology", key="res_crud_dept")

                rc4, rc5, rc6 = st.columns(3)
                with rc4:
                    tot_in = st.number_input("Total Capacity", min_value=0, max_value=2000, value=30, step=1, key="res_crud_tot")
                with rc5:
                    unavail_in = st.number_input("Unavailable / Maint.", min_value=0, max_value=500, value=0, step=1, key="res_crud_unavail")
                with rc6:
                    demand_in = st.number_input("Forecast Demand", min_value=0, max_value=2000, value=20, step=1, key="res_crud_demand")

                if st.form_submit_button(t("res_save_resource_btn"), type="primary", width="stretch"):
                    try:
                        saved = upsert_department_resource(
                            resource_id=res_id_in,
                            resource_type=res_type_in,
                            department=dept_in,
                            total_capacity=int(tot_in),
                            unavailable_capacity=int(unavail_in),
                            forecast_demand=int(demand_in),
                            actor_user=active_user,
                        )
                        st.success(
                            f"✅ {saved['operation']} {saved['resource_id']} ({saved['department']}): "
                            f"{saved['total_capacity']} total, {saved['available_capacity']} available."
                        )
                        st.rerun()
                    except Exception as exc:
                        st.error(f"❌ {exc}")

    with tab2:
        st.markdown(f"#### {t('clinical_staffing_by_shift')}")
        df_roster = load_staffing_roster_dataset()
        if not df_roster.empty:
            df_roster["date"] = df_roster["date"].astype(str)
            dates = sorted(df_roster["date"].unique())

            sc1, sc2 = st.columns([1.5, 3.5])
            with sc1:
                selected_date = st.selectbox(t("select_roster_date"), options=dates, index=len(dates) - 1)

            day_roster = df_roster[df_roster["date"] == selected_date]

            morning_df = day_roster[day_roster["shift"] == "Morning"]
            evening_df = day_roster[day_roster["shift"] == "Evening"]
            night_df = day_roster[day_roster["shift"] == "Night"]

            m_avail, m_req = int(morning_df["available_count"].sum()), int(morning_df["required_count"].sum())
            e_avail, e_req = int(evening_df["available_count"].sum()), int(evening_df["required_count"].sum())
            n_avail, n_req = int(night_df["available_count"].sum()), int(night_df["required_count"].sum())

            s1, s2, s3 = st.columns(3)
            with s1:
                delta_m = f"{m_avail - m_req} {t('deficit')}" if m_avail < m_req else t("full_coverage")
                st.metric(f"{t('morning_shift')} (06:00 - 14:00)", f"{m_avail} / {m_req}", delta=delta_m, delta_color="normal" if m_avail >= m_req else "inverse")
            with s2:
                delta_e = f"{e_avail - e_req} {t('deficit')}" if e_avail < e_req else t("full_coverage")
                st.metric(f"{t('evening_shift')} (14:00 - 22:00)", f"{e_avail} / {e_req}", delta=delta_e, delta_color="normal" if e_avail >= e_req else "inverse")
            with s3:
                delta_n = f"{n_avail - n_req} {t('deficit')}" if n_avail < n_req else t("full_coverage")
                st.metric(f"{t('night_shift')} (22:00 - 06:00)", f"{n_avail} / {n_req}", delta=delta_n, delta_color="normal" if n_avail >= n_req else "inverse")

            st.markdown("<div style='height: 0.5rem;'></div>", unsafe_allow_html=True)

            formatted_roster = day_roster[[
                "shift", "department", "staff_role", "available_count", "required_count",
                "maximum_permitted_working_hours", "minimum_rest_hours_between_shifts"
            ]].rename(columns={
                "shift": "Shift",
                "department": "Department",
                "staff_role": "Staff Role",
                "available_count": "Available",
                "required_count": "Required",
                "maximum_permitted_working_hours": "Max Hours/Wk",
                "minimum_rest_hours_between_shifts": "Min Rest (Hrs)"
            })
            st.dataframe(formatted_roster, width="stretch", hide_index=True)

            if n_avail < n_req:
                st.warning(f"⚠️ **Night Shift Staffing Deficit ({selected_date}):** Night shift has {n_req - n_avail} unstaffed positions. Review OR and ICU float nurse allocations.")
        else:
            selected_date = "2026-01-07"
            st.warning("Staffing roster dataset not found.")

        with st.expander(t("res_manage_staff_exp"), expanded=False):
            with st.form("form_upsert_staffing", clear_on_submit=False):
                st1, st2, st3, st4 = st.columns(4)
                with st1:
                    staff_date_in = st.text_input("Schedule Date (YYYY-MM-DD)", value=str(selected_date), key="staff_crud_date")
                with st2:
                    staff_shift_in = st.selectbox("Shift", ["Morning", "Evening", "Night"], key="staff_crud_shift")
                with st3:
                    staff_dept_in = st.text_input("Department", value="General Ward", key="staff_crud_dept")
                with st4:
                    staff_role_in = st.text_input("Staff Role", value="General Ward Nurse", key="staff_crud_role")

                st5, st6, st7, st8 = st.columns(4)
                with st5:
                    staff_avail_in = st.number_input("Available Staff", min_value=0, max_value=500, value=12, step=1, key="staff_crud_avail")
                with st6:
                    staff_req_in = st.number_input("Required Staff", min_value=0, max_value=500, value=12, step=1, key="staff_crud_req")
                with st7:
                    staff_maxh_in = st.number_input("Max Hours/Wk", min_value=8, max_value=84, value=40, step=1, key="staff_crud_maxh")
                with st8:
                    staff_rest_in = st.number_input("Min Rest (Hrs)", min_value=4, max_value=24, value=11, step=1, key="staff_crud_rest")

                if st.form_submit_button(t("res_save_staff_btn"), type="primary", width="stretch"):
                    try:
                        saved_s = upsert_staffing_roster_entry(
                            schedule_date=staff_date_in,
                            shift=staff_shift_in,
                            department=staff_dept_in,
                            staff_role=staff_role_in,
                            available_count=int(staff_avail_in),
                            required_count=int(staff_req_in),
                            max_hours=int(staff_maxh_in),
                            min_rest=int(staff_rest_in),
                            actor_user=active_user,
                        )
                        st.success(
                            f"✅ {saved_s['operation']} staffing shift: {saved_s['staff_role']} in {saved_s['department']} "
                            f"({saved_s['shift']} on {saved_s['date']}) -> {saved_s['available_count']}/{saved_s['required_count']}."
                        )
                        st.rerun()
                    except Exception as exc:
                        st.error(f"❌ {exc}")

    with tab3:
        st.markdown(f"#### {t('or_suites_hdr')}")
        or_rows = df_resources[df_resources["resource_type"] == "Operating Room"] if not df_resources.empty else pd.DataFrame()

        or_total = int(or_rows["total_capacity"].sum()) if not or_rows.empty else 0
        or_occupied = int(or_rows["occupied_capacity"].sum()) if not or_rows.empty else 0
        or_avail = int(or_rows["available_capacity"].sum()) if not or_rows.empty else 0
        or_unavail = int(or_rows["unavailable_capacity"].sum()) if not or_rows.empty else 0
        or_util = round((or_occupied / or_total) * 100, 1) if or_total > 0 else 0.0
        dept_summary = ", ".join(f"{r['department']} ({int(r['total_capacity'])})" for _, r in or_rows.iterrows()) or "No suites"

        oc1, oc2, oc3 = st.columns(3)
        with oc1:
            st.metric(t("or_total_suites"), f"{or_total} Suites", delta=dept_summary)
        with oc2:
            st.metric(t("or_active_suites"), f"{or_occupied} Active", delta=f"{or_util}% Utilization")
        with oc3:
            st.metric(t("or_standby_slots"), f"{or_avail} Standby", delta=f"{or_unavail} Maintenance hold", delta_color="normal")

        st.markdown("<div style='height: 0.5rem;'></div>", unsafe_allow_html=True)

        or_suite_rows = []
        for _, row in or_rows.iterrows():
            rid = str(row["resource_id"])
            dept_name = str(row["department"])
            tot_n = int(row["total_capacity"])
            occ_n = int(row["occupied_capacity"])
            unavail_n = int(row["unavailable_capacity"])
            avail_n = max(0, tot_n - occ_n - unavail_n)
            for idx in range(1, tot_n + 1):
                if idx <= occ_n:
                    status_lbl, occ_flag, staffed_flag = "🔴 In Surgery", "Yes", "Yes"
                elif idx <= occ_n + avail_n:
                    status_lbl, occ_flag, staffed_flag = "🟢 Available Slot", "No", "Yes"
                else:
                    status_lbl, occ_flag, staffed_flag = "⚪ Maintenance Hold", "No", "No"
                or_suite_rows.append({
                    "Suite ID": f"{rid}-{idx}",
                    "Department": dept_name,
                    "Status": status_lbl,
                    "Occupied": occ_flag,
                    "Staffed": staffed_flag,
                    "Forecast Demand": int(row.get("forecast_demand", occ_n)),
                })

        if or_suite_rows:
            st.dataframe(pd.DataFrame(or_suite_rows), width="stretch", hide_index=True)
        else:
            st.info("No Operating Room entries found in department resources.")

    render_footer()
