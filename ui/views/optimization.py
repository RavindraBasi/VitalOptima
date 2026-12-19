"""
VitalOptima Resource Optimization View
Mixed-Integer Linear Programming recommendations with Human-in-the-Loop decision governance.
"""
import streamlit as st
import pandas as pd
from config import HOSPITAL_NAME, get_system_timestamp
from ui.components import render_top_nav, render_footer, get_user_display_context, enforce_view_permission, format_safe_ui_error
from ui.views.r2_rostering_panel import render_r2_rostering_panel
from models.optimizer import ResourceOptimizer
from db.database import log_decision
from localization import t

def show_optimization():
    user = enforce_view_permission("optimization.view")
    if not user:
        return
    u_initials, u_name = get_user_display_context()
    render_top_nav(HOSPITAL_NAME, get_system_timestamp(), u_initials, u_name)

    st.markdown(f"""
    <div style="margin-bottom: 1.0rem;">
        <h2 style="font-weight: 800; color: #0F172A; margin-bottom: 0.25rem;">{t("opt_page_title")}</h2>
        <p style="color: #64748B;">{t("opt_page_subtitle")}</p>
    </div>
    """, unsafe_allow_html=True)

    tab_roster, tab_beds = st.tabs([
        t("tab_cp_sat_roster"),
        t("tab_milp_beds"),
    ])

    with tab_roster:
        render_r2_rostering_panel()

    with tab_beds:
        optimizer = ResourceOptimizer()
        recommendations, opt_res = optimizer.generate_recommendations()
        try:
            from services.alert_manager import AlertManager
            AlertManager().record_optimization_result({
                "status": opt_res.get("status", "Optimal"),
                "unmet_demand": sum((opt_res.get("unmet_demand") or {}).values()),
                "total_reallocated": opt_res.get("total_allocated", 0),
            })
        except Exception:
            pass

        # Solver metrics banner
        m1, m2, m3, m4 = st.columns(4)
        with m1:
            st.metric(t("solver_engine"), "Google OR-Tools SCIP", delta="MILP")
        with m2:
            st.metric(t("optimization_status"), opt_res["status"], delta="100%")
        with m3:
            st.metric(t("patients_reallocated"), f"{opt_res['total_allocated']}")
        with m4:
            st.metric(t("unmet_acute_demand"), sum(opt_res["unmet_demand"].values()), delta_color="normal")

        st.markdown(f"### {t('actionable_recs_title')}")
        st.info(f"ℹ️ {t('clinical_safeguard_info')}")

        for _i, rec in enumerate(recommendations):
            with st.container():
                st.html(f"""
                <div style="background: #FFFFFF; border: 1px solid #E2E8F0; border-radius: 12px; padding: 1.25rem; margin-bottom: 0.75rem; box-shadow: 0 1px 3px rgba(0,0,0,0.02);">
                    <div style="display:flex; justify-content:space-between; align-items:flex-start;">
                        <div>
                            <span style="background: #EFF6FF; color: #2563EB; font-weight: 700; font-size: 0.75rem; padding: 0.2rem 0.5rem; border-radius: 4px;">{rec['category']}</span>
                            <h4 style="margin: 0.5rem 0 0.25rem 0; color: #0F172A; font-weight: 700;">{rec['id']}: {rec['title']}</h4>
                            <p style="color: #64748B; font-size: 0.85rem; margin: 0;"><b>Expected Operational Impact:</b> {rec['impact']}</p>
                        </div>
                        <div style="text-align:right;">
                            <span style="font-size: 0.8rem; color: #64748B;">Model Confidence</span>
                            <div style="font-weight: 800; color: #10B981; font-size: 1.1rem;">{rec['confidence']}</div>
                        </div>
                    </div>
                </div>
                """)

                btn_col1, btn_col2, btn_col3, btn_col4 = st.columns([1, 1, 1, 3])

                with btn_col1:
                    if st.button(t("accept_btn"), key=f"acc_{rec['id']}", width="stretch"):
                        try:
                            log_decision(
                                category=rec["category"],
                                recommendation=rec["title"],
                                decision="Accepted",
                                administrator=f"{u_name} ({u_initials})",
                                rationale="Approved as formulated by OR-Tools.",
                                actor_user=user,
                            )
                            st.success(f"Recommendation {rec['id']} accepted and logged to audit database.")
                        except Exception as exc:
                            st.error(format_safe_ui_error(exc))

                with btn_col2:
                    modify_clicked = st.button(t("modify_btn"), key=f"mod_btn_{rec['id']}", width="stretch")

                with btn_col3:
                    reject_clicked = st.button(t("reject_btn"), key=f"rej_btn_{rec['id']}", width="stretch")

                if modify_clicked or st.session_state.get(f"show_mod_{rec['id']}", False):
                    st.session_state[f"show_mod_{rec['id']}"] = True
                    mod_text = st.text_input(f"Specify modification for {rec['id']}:", key=f"mod_in_{rec['id']}", placeholder="e.g. Reduce count to 3, route remaining 2 to surgical annex...")
                    mod_reason = st.text_input("Clinical or operational justification:", key=f"mod_rs_{rec['id']}", placeholder="e.g. Attending physician requested extra isolation buffer...")
                    if st.button("Save Modified Allocation", key=f"save_mod_{rec['id']}"):
                        try:
                            log_decision(
                                category=rec["category"],
                                recommendation=rec["title"],
                                decision="Modified",
                                modified_details=mod_text,
                                administrator=f"{u_name} ({u_initials})",
                                rationale=mod_reason,
                                actor_user=user,
                            )
                            st.session_state[f"show_mod_{rec['id']}"] = False
                            st.success(f"Recommendation {rec['id']} modified and logged.")
                        except Exception as exc:
                            st.error(format_safe_ui_error(exc))

                if reject_clicked or st.session_state.get(f"show_rej_{rec['id']}", False):
                    st.session_state[f"show_rej_{rec['id']}"] = True
                    rej_reason = st.text_input(f"State rationale for rejecting {rec['id']}:", key=f"rej_rs_{rec['id']}", placeholder="e.g. Incoming emergency flight from regional hospital requires beds...")
                    if st.button("Confirm Rejection", key=f"save_rej_{rec['id']}"):
                        try:
                            log_decision(
                                category=rec["category"],
                                recommendation=rec["title"],
                                decision="Rejected",
                                administrator=f"{u_name} ({u_initials})",
                                rationale=rej_reason,
                                actor_user=user,
                            )
                            st.session_state[f"show_rej_{rec['id']}"] = False
                            st.warning(f"Recommendation {rec['id']} rejected. Decision logged to audit history.")
                        except Exception as exc:
                            st.error(format_safe_ui_error(exc))

        st.markdown("---")
        st.markdown(f"### {t('milp_matrix_title')}")
        df_alloc = pd.DataFrame(opt_res["allocations"])
        st.dataframe(df_alloc, width="stretch", hide_index=True)

    render_footer()
