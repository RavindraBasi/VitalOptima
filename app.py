"""
VitalOptima — AI-Based Hospital Resource Optimization and Decision-Support System
Main Application Entrypoint and Navigation Router (Dual Engine: Neon PostgreSQL + SQLite)
"""
import streamlit as st
import importlib
import sys
from pathlib import Path

# Add project root to sys.path
PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

# Initialize SQLite tables and apply migrations before any view queries operational data.
importlib.import_module("db.database")

from config import SecurityConfigurationError, validate_security_configuration
from ui.styles import get_custom_css
from ui.components import escape_html, get_brand_logo_html
from ui.views.login_view import show_login_view
from ui.navigation import (
    ADMISSION_MATRIX_PAGE,
    ADMISSION_REGISTER_PAGE,
    ADMISSION_ROSTER_PAGE,
    ADMISSION_SECTION_BY_PAGE,
    ADMISSION_SETTINGS_PAGE,
    DOCTOR_DASHBOARD_PAGE,
    LEGACY_ADMISSION_WORKSPACE_PAGE,
    NURSE_DASHBOARD_PAGE,
    OPS_DASHBOARD_PAGE,
    OPS_WHATIF_PAGE,
    ROLE_SETTINGS_PAGE,
    get_default_page_for_role,
)
from services.auth_service import get_current_user, has_permission
from localization import t

# Page configuration
st.set_page_config(
    page_title="VitalOptima — Hospital Resource Optimization",
    page_icon="🏥",
    layout="wide",
    initial_sidebar_state="expanded"
)

# Validate security-sensitive environment configuration before rendering or authenticating
try:
    validate_security_configuration()
except SecurityConfigurationError as cfg_err:
    st.error(f"⛔ Application Startup Halted: {cfg_err}")
    st.stop()

# Start continuous background FHIR retry worker once in live Streamlit server
if "pytest" not in sys.modules:
    try:
        from streamlit import runtime as _st_runtime
        if _st_runtime.exists():
            from services.fhir_sync_service import start_fhir_sync_worker
            start_fhir_sync_worker()
    except Exception:
        pass
# Check current authenticated user
current_user = get_current_user()

# If not authenticated, render login gateway
if not current_user:
    st.session_state["theme"] = "Light Mode"
    st.html(get_custom_css("Light Mode"))
    show_login_view()
    st.stop()
    current_user = {"role": "GUEST", "full_name": "Guest", "username": "guest"}

# Initialize Session State
_role_upper = str(current_user.get("role") or "").strip().upper()
if "current_page" not in st.session_state:
    st.session_state["current_page"] = get_default_page_for_role(_role_upper)
elif _role_upper == "ADMISSION_OFFICER":
    if st.session_state["current_page"] not in ADMISSION_SECTION_BY_PAGE:
        st.session_state["current_page"] = ADMISSION_REGISTER_PAGE
elif _role_upper != "ADMIN":
    if st.session_state["current_page"] in ADMISSION_SECTION_BY_PAGE or st.session_state.get("current_page") == LEGACY_ADMISSION_WORKSPACE_PAGE:
        st.session_state["current_page"] = get_default_page_for_role(_role_upper)
elif st.session_state["current_page"] in ADMISSION_SECTION_BY_PAGE or st.session_state.get("current_page") == LEGACY_ADMISSION_WORKSPACE_PAGE:
    st.session_state["current_page"] = "Dashboard"
st.session_state["theme"] = "Light Mode"

# Inject custom CSS
st.html(get_custom_css("Light Mode"))

# --- Sidebar Layout ---
with st.sidebar:
    # VitalOptima Brand & Pulse Logo
    st.html(f"""
    <div class="sidebar-brand">
        <div class="brand-title">
            {get_brand_logo_html(size_px=30, css_class="brand-logo-mark", dark_bg=True)}
            <span>Vital<span class="brand-optima">Optima</span></span>
        </div>
        <div class="brand-sub">{escape_html(t("app_tagline"))}</div>
    </div>
    """)

    # User Profile & Role Card (Frosted Dark-Slate Glass)
    role_badge_color = "#93C5FD" if current_user["role"] == "ADMIN" else "#6EE7B7"
    role_badge_bg = "rgba(37, 99, 235, 0.24)" if current_user["role"] == "ADMIN" else "rgba(16, 185, 129, 0.20)"
    role_badge_border = "rgba(96, 165, 250, 0.40)" if current_user["role"] == "ADMIN" else "rgba(52, 211, 153, 0.40)"
    st.html(f"""
    <div class="sidebar-user-card">
        <div style="display: flex; align-items: center; justify-content: space-between; gap: 0.4rem; margin-bottom: 0.3rem;">
            <div style="font-size: 0.82rem; font-weight: 700; color: #F8FAFC; line-height: 1.25;">{escape_html(current_user.get('full_name'))}</div>
            <span style="width: 7px; height: 7px; border-radius: 50%; background: #10B981; flex-shrink: 0;"></span>
        </div>
        <div style="display: flex; align-items: center; justify-content: space-between; gap: 0.45rem;">
            <span style="font-size: 0.65rem; font-weight: 700; background: {role_badge_bg}; color: {role_badge_color}; padding: 0.12rem 0.5rem; border-radius: 999px; border: 1px solid {role_badge_border}; flex-shrink: 0;">
                {escape_html(current_user.get('role'))}
            </span>
            <span style="font-size: 0.68rem; color: #94A3B8; font-weight: 500; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;">{escape_html(current_user.get('department', 'Hospital'))}</span>
        </div>
    </div>
    """)

    # Define Navigation Options based on Centralized RBAC
    if _role_upper == "ADMISSION_OFFICER":
        from services.admission_service import get_active_admissions
        active_admission_count = len(get_active_admissions(actor_user=current_user))
        nav_options = [
            ADMISSION_REGISTER_PAGE,
            ADMISSION_ROSTER_PAGE,
            ADMISSION_MATRIX_PAGE,
        ]
        nav_display_labels = {
            ADMISSION_REGISTER_PAGE: t("adm_nav_register"),
            ADMISSION_ROSTER_PAGE: t("adm_nav_roster", count=active_admission_count),
            ADMISSION_MATRIX_PAGE: t("adm_nav_matrix"),
        }
    elif _role_upper == "DOCTOR":
        nav_options = [
            DOCTOR_DASHBOARD_PAGE,
            "Demand Forecasting",
            "Inventory Forecasting",
        ]
        nav_display_labels = {
            DOCTOR_DASHBOARD_PAGE: "🩺 Doctor Dashboard",
            "Demand Forecasting": t("nav_demand_forecast"),
            "Inventory Forecasting": t("nav_inventory"),
        }
    elif _role_upper == "NURSE":
        nav_options = [
            NURSE_DASHBOARD_PAGE,
        ]
        nav_display_labels = {
            NURSE_DASHBOARD_PAGE: "👩‍⚕️ Nurse Duty Dashboard",
        }
    elif _role_upper == "HOSPITAL_OPERATIONS_MANAGER":
        nav_options = [
            OPS_DASHBOARD_PAGE,
            "Demand Forecasting",
            OPS_WHATIF_PAGE,
            "Inventory Forecasting",
        ]
        nav_display_labels = {
            OPS_DASHBOARD_PAGE: "📊 Operations Analytics",
            "Demand Forecasting": t("nav_demand_forecast"),
            OPS_WHATIF_PAGE: "👩‍⚕️ Roster & What-If Sim",
            "Inventory Forecasting": t("nav_inventory"),
        }
    else:
        # ADMIN has full executive, analytics, forecasting, optimization, and auditing access
        nav_options = [
            "Dashboard",
            "AI Insights & Agent",
            "Resource Management",
            "Demand Forecasting",
            "Optimization",
            "What-if Simulator",
            "Decision Log",
            "Inventory Forecasting",
            "Historical Data & Records",
            "Live Alert Demonstration",
        ]
        nav_label_keys = {
            "Dashboard": "nav_dashboard",
            "AI Insights & Agent": "nav_ai_insights",
            "Resource Management": "nav_resource_mgmt",
            "Demand Forecasting": "nav_demand_forecast",
            "Optimization": "nav_optimization",
            "What-if Simulator": "nav_simulator",
            "Decision Log": "nav_decision_log",
            "Inventory Forecasting": "nav_inventory",
            "Historical Data & Records": "nav_historical",
            "Live Alert Demonstration": "nav_live_alert_demo",
            "Settings": "nav_settings",
        }
        nav_display_labels = {
            option: t(nav_label_keys.get(option, option))
            for option in nav_options
        }

    st.html(f'<div class="sidebar-nav-section">{escape_html(t("workspace_modules"))}</div>')

    nav_key_map = {
        "Dashboard": "nav_btn_dashboard",
        "AI Insights & Agent": "nav_btn_ai_insights",
        "Resource Management": "nav_btn_resources",
        "Demand Forecasting": "nav_btn_forecast",
        "Optimization": "nav_btn_optimization",
        "What-if Simulator": "nav_btn_simulator",
        "Decision Log": "nav_btn_decisions",
        "Inventory Forecasting": "nav_btn_inventory",
        "Historical Data & Records": "nav_btn_records",
        "Live Alert Demonstration": "nav_btn_live_alert_demo",
        "Admission Workspace": "nav_btn_admission",
        ADMISSION_REGISTER_PAGE: "nav_btn_adm_register",
        ADMISSION_ROSTER_PAGE: "nav_btn_adm_roster",
        ADMISSION_MATRIX_PAGE: "nav_btn_adm_matrix",
        DOCTOR_DASHBOARD_PAGE: "nav_btn_doc_dashboard",
        NURSE_DASHBOARD_PAGE: "nav_btn_nurse_dashboard",
        OPS_DASHBOARD_PAGE: "nav_btn_ops_dashboard",
        OPS_WHATIF_PAGE: "nav_btn_ops_whatif",
    }

    with st.container(key="sidebar_nav_menu"):
        for idx, opt in enumerate(nav_options):
            is_active = (opt == st.session_state["current_page"])
            display_label = nav_display_labels[opt]
            if st.button(
                display_label,
                key=nav_key_map.get(opt, f"nav_btn_{idx}"),
                type="primary" if is_active else "secondary",
                width="stretch",
            ):
                if not is_active:
                    st.session_state["current_page"] = opt
                    st.rerun()

    if has_permission(current_user, "users.manage"):
        is_settings_active = (st.session_state.get("current_page") == "Settings")
        if st.button(
            "⚙️",
            key="btn_sidebar_settings",
            help=t("nav_settings"),
            type="primary" if is_settings_active else "secondary",
        ):
            if not is_settings_active:
                st.session_state["current_page"] = "Settings"
                st.rerun()
    elif _role_upper == "ADMISSION_OFFICER":
        is_settings_active = (st.session_state.get("current_page") == ADMISSION_SETTINGS_PAGE)
        if st.button(
            "⚙️",
            key="btn_sidebar_settings",
            help=t("nav_settings"),
            type="primary" if is_settings_active else "secondary",
        ):
            if not is_settings_active:
                st.session_state["current_page"] = ADMISSION_SETTINGS_PAGE
                st.rerun()
    else:
        is_settings_active = (st.session_state.get("current_page") == ROLE_SETTINGS_PAGE)
        if st.button(
            "⚙️",
            key="btn_sidebar_settings",
            help=t("nav_settings"),
            type="primary" if is_settings_active else "secondary",
        ):
            if not is_settings_active:
                st.session_state["current_page"] = ROLE_SETTINGS_PAGE
                st.rerun()

# --- Main View Router with Defense-in-Depth Permission Verification ---
active_view = st.session_state["current_page"]

if active_view in ADMISSION_SECTION_BY_PAGE:
    if current_user.get("role") != "ADMISSION_OFFICER":
        st.warning(t("admission_restricted_notice"))
        st.session_state["current_page"] = get_default_page_for_role(_role_upper)
        st.rerun()
    else:
        from ui.views.admission_workspace import show_admission_workspace
        show_admission_workspace(
            section=ADMISSION_SECTION_BY_PAGE[active_view]
        )
elif active_view == DOCTOR_DASHBOARD_PAGE:
    if _role_upper not in ("DOCTOR", "ADMIN"):
        st.error(t("access_denied"))
    else:
        from ui.views.role_dashboards import show_doctor_dashboard
        show_doctor_dashboard()
elif active_view == NURSE_DASHBOARD_PAGE:
    if _role_upper not in ("NURSE", "ADMIN"):
        st.error(t("access_denied"))
    else:
        from ui.views.role_dashboards import show_nurse_dashboard
        show_nurse_dashboard()
elif active_view == OPS_DASHBOARD_PAGE:
    if _role_upper not in ("HOSPITAL_OPERATIONS_MANAGER", "ADMIN"):
        st.error(t("access_denied"))
    else:
        from ui.views.role_dashboards import show_operations_manager_dashboard
        show_operations_manager_dashboard()
elif active_view == OPS_WHATIF_PAGE:
    if not has_permission(current_user, "whatif.run"):
        st.error(t("access_denied"))
    else:
        from ui.views.role_dashboards import show_ops_staffing_view
        show_ops_staffing_view()
elif active_view == ROLE_SETTINGS_PAGE:
    from ui.views.role_dashboards import show_role_preferences_view
    show_role_preferences_view(back_page=get_default_page_for_role(_role_upper))
elif active_view == "Dashboard":
    if not has_permission(current_user, "analytics.view"):
        st.error(t("access_denied_dashboard"))
    elif _role_upper == "DOCTOR":
        from ui.views.role_dashboards import show_doctor_dashboard
        show_doctor_dashboard()
    elif _role_upper == "NURSE":
        from ui.views.role_dashboards import show_nurse_dashboard
        show_nurse_dashboard()
    elif _role_upper == "HOSPITAL_OPERATIONS_MANAGER":
        from ui.views.role_dashboards import show_operations_manager_dashboard
        show_operations_manager_dashboard()
    else:
        from ui.views.dashboard import show_dashboard
        show_dashboard()
elif active_view == "AI Insights & Agent":
    if not has_permission(current_user, "analytics.view"):
        st.error(t("access_denied_ai"))
    else:
        from ui.views.ai_insights import show_ai_insights
        show_ai_insights()
elif active_view == "Resource Management":
    if not has_permission(current_user, "analytics.view"):
        st.error(t("access_denied"))
    else:
        from ui.views.resource_mgmt import show_resource_mgmt
        show_resource_mgmt()
elif active_view == "Demand Forecasting":
    if not has_permission(current_user, "forecasting.view"):
        st.error(t("access_denied"))
    else:
        from ui.views.demand_forecast import show_demand_forecast
        show_demand_forecast()
elif active_view == "Optimization":
    if not has_permission(current_user, "optimization.view"):
        st.error(t("access_denied"))
    else:
        from ui.views.optimization import show_optimization
        show_optimization()
elif active_view == "What-if Simulator":
    if not has_permission(current_user, "simulator.view"):
        st.error(t("access_denied"))
    else:
        from ui.views.simulator import show_simulator
        show_simulator()
elif active_view == "Decision Log":
    if not has_permission(current_user, "decisions.manage"):
        st.error(t("access_denied"))
    else:
        from ui.views.decision_log import show_decision_log
        show_decision_log()
elif active_view in ["Historical Data & Records", "PostgreSQL Explorer"]:
    if not has_permission(current_user, "audit.view"):
        st.error(t("access_denied"))
    else:
        from ui.views.postgres_explorer import show_historical_data_view
        show_historical_data_view()
elif active_view == "Live Alert Demonstration":
    if not has_permission(current_user, "audit.view"):
        st.error(t("access_denied"))
    else:
        from ui.views.live_alert_demo import show_live_alert_demo
        show_live_alert_demo()
elif active_view in ["Settings", "Settings & Access Management"]:
    if not has_permission(current_user, "users.manage"):
        st.error(t("access_denied"))
    else:
        from ui.views.settings_view import show_settings_view
        show_settings_view()
elif active_view == "Inventory Forecasting":
    if not has_permission(current_user, "inventory.view"):
        st.error("⛔ Access Denied: Administrator role required to view Inventory Forecasting.")
    else:
        from ui.components import render_top_nav, render_footer, get_user_display_context
        from config import HOSPITAL_NAME, DATA_DIR, get_system_timestamp
        from db.postgres import load_inventory_supplies_dataset
        import pandas as pd
        u_initials, u_name = get_user_display_context()
        render_top_nav(HOSPITAL_NAME, get_system_timestamp(), u_initials, u_name)

        st.markdown(f"""
        <div style="margin-bottom: 1.5rem;">
            <h2 style="font-weight: 800; color: #0F172A; margin-bottom: 0.25rem;">{t("inventory_title")}</h2>
            <p style="color: #64748B;">{t("inventory_subtitle")}</p>
        </div>
        """, unsafe_allow_html=True)

        raw_inv = load_inventory_supplies_dataset()
        if raw_inv.empty:
            inv_path = DATA_DIR / "inventory_supplies.csv"
            if inv_path.exists():
                raw_inv = pd.read_csv(inv_path)

        if not raw_inv.empty:
            # Normalize date column to datetime for robust comparison across PostgreSQL & CSV
            raw_inv["date"] = pd.to_datetime(raw_inv["date"])
            latest_date = raw_inv["date"].max()
            latest_inv = raw_inv[raw_inv["date"] == latest_date].copy()
            
            # Calculate 7-day average consumption leading to latest date
            seven_days_ago = latest_date - pd.Timedelta(days=7)
            recent_inv = raw_inv[raw_inv["date"] >= seven_days_ago]
            avg_burn = recent_inv.groupby("item_id")["daily_consumption"].mean().round(1)
            
            summary_rows = []
            for _, row in latest_inv.iterrows():
                iid = row["item_id"]
                burn = float(avg_burn.get(iid, row["daily_consumption"]))
                closing = float(row["closing_stock"])
                days_rem = round(closing / burn, 1) if burn > 0 else 999.0
                thresh = float(row["reorder_threshold"])
                lead = int(row["supplier_lead_time_days"])
                
                if closing == 0:
                    trigger = "🔴 Stockout - Emergency Order"
                elif closing <= thresh:
                    trigger = f"⚠️ Reorder Required (Lead: {lead}d)"
                else:
                    trigger = "✅ Sufficient Stock"
                    
                summary_rows.append({
                    "Item ID": iid,
                    "Consumable Item": row["item_name"],
                    "Category": row["item_category"],
                    "Closing Stock": f"{int(closing):,}",
                    "Avg Daily Burn": f"{burn:,}",
                    "Days Left": f"{days_rem} days",
                    "Reorder Threshold": f"{int(thresh):,}",
                    "Lead Time": f"{lead} days",
                    "Restock Status": trigger
                })
                
            inv_df = pd.DataFrame(summary_rows)

            stockout_rows = latest_inv[latest_inv["closing_stock"] == 0]
            reorder_rows = latest_inv[(latest_inv["closing_stock"] > 0) & (latest_inv["closing_stock"] <= latest_inv["reorder_threshold"])]
            n_stockout = len(stockout_rows)
            n_reorder = len(reorder_rows)
            n_days = int(raw_inv["date"].nunique())
            stockout_label = f"{n_stockout} Item ({stockout_rows['item_id'].iloc[0]})" if n_stockout == 1 else f"{n_stockout} Items"

            # Quick metrics
            c1, c2, c3, c4 = st.columns(4)
            with c1:
                st.metric("Tracked Consumables", f"{len(inv_df)} SKUs")
            with c2:
                st.metric("Critical Alerts", stockout_label, delta="Stockout" if n_stockout > 0 else "None", delta_color="inverse" if n_stockout > 0 else "normal")
            with c3:
                st.metric("Reorder Triggers", f"{n_reorder} Items", delta="Below Threshold" if n_reorder > 0 else "Healthy", delta_color="inverse" if n_reorder > 0 else "normal")
            with c4:
                st.metric("Telemetry Period", f"{n_days} Days Active")

            st.markdown("<div style='height: 0.75rem;'></div>", unsafe_allow_html=True)
            st.dataframe(inv_df, width="stretch", hide_index=True)
            if n_stockout > 0:
                names = ", ".join(f"{r['item_name']} ({r['item_id']})" for _, r in stockout_rows.iterrows())
                st.error(f"🚨 **Urgent Restock Action Required:** {names} reached 0 closing stock as of {latest_date.strftime('%b %d')}. Expedited supplier replenishment required.")
            else:
                st.success("✅ All tracked consumables currently hold positive stock.")

            # =====================================================================
            # SEPARATE TABLE: HOSPITAL BLOOD BANK & TRANSFUSION BACKUP RESERVES
            # =====================================================================
            from db.postgres import load_blood_bank_dataset
            raw_blood = load_blood_bank_dataset()
            has_o_neg_crit = False
            if not raw_blood.empty:
                o_neg_rows = raw_blood[(raw_blood["blood_group"] == "O-") & (raw_blood["status"].str.contains("Critical|Low", case=False, na=False))]
                has_o_neg_crit = not o_neg_rows.empty

            badge_html = (
                '<div style="background: #FEE2E2; color: #DC2626; font-size: 0.75rem; font-weight: 700; padding: 0.25rem 0.65rem; border-radius: 6px; border: 1px solid #FCA5A5;">🚨 O- Universal Buffer Deficit Active</div>'
                if has_o_neg_crit else
                '<div style="background: #ECFDF5; color: #047857; font-size: 0.75rem; font-weight: 700; padding: 0.25rem 0.65rem; border-radius: 6px; border: 1px solid #A7F3D0;">✅ Blood Buffers Adequate</div>'
            )
            st.markdown(f"""
            <div style="margin-top: 2.25rem; margin-bottom: 1.15rem; border-top: 1px solid #E2E8F0; padding-top: 1.5rem;">
                <div style="display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 0.5rem;">
                    <div>
                        <h3 style="font-weight: 800; color: #0F172A; margin-bottom: 0.25rem; font-size: 1.35rem; display: flex; align-items: center; gap: 0.45rem;">
                            <span>🩸</span> Hospital Blood Bank & Transfusion Backup Reserves
                        </h3>
                        <p style="color: #64748B; font-size: 0.88rem; margin: 0;">
                            Real-time blood component inventory, emergency cross-matched reserves, minimum trauma buffers, and shelf-life horizons.
                        </p>
                    </div>
                    {badge_html}
                </div>
            </div>
            """, unsafe_allow_html=True)

            if not raw_blood.empty:
                tot_units = int(raw_blood["units_available"].sum())
                tot_res = int(raw_blood["units_reserved"].sum())
                tot_burn = round(float(raw_blood["daily_consumption"].sum()), 1)
                crit_df = raw_blood[raw_blood["status"].str.contains("Critical", case=False, na=False)]
                crit_count = len(crit_df)
                crit_groups_label = ", ".join(sorted(crit_df["blood_group"].unique())) if crit_count > 0 else "None"

                # Blood Bank KPI Metrics
                b1, b2, b3, b4 = st.columns(4)
                with b1:
                    st.metric("Total Blood Reserves", f"{tot_units:,} Units", f"Across {raw_blood['blood_group'].nunique()} Blood Groups")
                with b2:
                    st.metric("Units Cross-Matched", f"{tot_res:,} Units", "Reserved for Surgery/ICU")
                with b3:
                    st.metric("Daily Transfusion Rate", f"{tot_burn:,} Units/day", "Hospital-Wide Consumption")
                with b4:
                    st.metric("Critical Deficits", f"{crit_count} ({crit_groups_label})", delta="Under Buffer" if crit_count > 0 else "Adequate", delta_color="inverse" if crit_count > 0 else "normal")

                # Filters for the blood bank table
                f_col1, f_col2, f_col3 = st.columns([1.5, 1.5, 3.0])
                with f_col1:
                    all_groups = ["All Groups"] + sorted(list(raw_blood["blood_group"].unique()))
                    selected_group = st.selectbox("Filter Blood Group", all_groups, key="sb_blood_group")
                with f_col2:
                    all_comps = ["All Components"] + sorted(list(raw_blood["component_type"].unique()))
                    selected_comp = st.selectbox("Filter Component", all_comps, key="sb_blood_comp")

                filtered_blood = raw_blood.copy()
                if selected_group != "All Groups":
                    filtered_blood = filtered_blood[filtered_blood["blood_group"] == selected_group]
                if selected_comp != "All Components":
                    filtered_blood = filtered_blood[filtered_blood["component_type"] == selected_comp]

                # Format DataFrame for display
                display_blood = filtered_blood[[
                    "blood_group", "component_type", "units_available", "units_reserved",
                    "net_available_units", "critical_threshold", "daily_consumption",
                    "days_of_supply", "shelf_life_days", "storage_temp", "status"
                ]].copy()
                display_blood.columns = [
                    "Blood Group", "Component Type", "Units Available", "Reserved (Cross-Matched)",
                    "Net Unreserved", "Min Buffer Threshold", "Daily Consumption",
                    "Days of Supply", "Shelf Life (Days)", "Storage Temp", "Transfusion Status"
                ]

                st.markdown("<div style='height: 0.5rem;'></div>", unsafe_allow_html=True)
                st.dataframe(display_blood, width="stretch", hide_index=True)

                if crit_count > 0:
                    crit_details = "; ".join(
                        f"{r['blood_group']} {r['component_type']}: {int(r['units_available'])} units ({int(r['net_available_units'])} unreserved vs {int(r['critical_threshold'])} min)"
                        for _, r in crit_df.iterrows()
                    )
                    st.warning(f"🩸 **Blood Transfusion Advisory:** Critical buffer deficit detected — {crit_details}. Urgent blood drive notification dispatched to regional blood center.")
                else:
                    st.success("🩸 All blood group components meet minimum transfusion safety reserves.")
            else:
                st.info("Blood bank inventory dataset initializing...")
        else:
            st.warning("Inventory dataset not found.")

        render_footer()

# --- Floating AI Hospital Insights Assistant (Admin Only) ---
if current_user and current_user.get("role") == "ADMIN":
    from ui.ai_summary_panel import render_floating_ai_assistant
    render_floating_ai_assistant()

# --- R5.4 Guided First-Run Onboarding (Authenticated Users Only) ---
if current_user:
    from ui.onboarding import render_onboarding_if_needed
    render_onboarding_if_needed(current_user)
    try:
        from ui.alert_audio_panel import render_post_view_audio_bridge
        render_post_view_audio_bridge()
    except Exception:
        pass

