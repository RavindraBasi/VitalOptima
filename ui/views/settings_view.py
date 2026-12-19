"""
VitalOptima Settings & Access Management View
Allows hospital administrators to view existing accessors, provision new Admin or Admission Officer accounts,
audit security events, and manage role credentials.
"""
import streamlit as st
import pandas as pd
from config import HOSPITAL_NAME, ADMIN_USER, ADMIN_INITIALS, get_system_timestamp
from services.auth_service import (
    get_current_user, require_permission, get_all_users, create_new_user, toggle_user_status, delete_user,
    update_user_password, update_user_profile, validate_password_complexity,
    get_recent_audit_logs, logout_user, has_permission, verify_audit_integrity, ROLE_ADMIN, ROLE_ADMISSION_OFFICER
)
from ui.components import render_top_nav, render_footer, escape_html, format_safe_ui_error
from localization import SUPPORTED_LANGUAGES, get_current_language, set_current_language, t


def show_settings_view():
    """Renders the administrative settings and accessor management view."""
    user = get_current_user()
    if not user:
        st.error(t("set_auth_req"))
        return

    # Least-privilege backend check
    try:
        require_permission("users.manage", user)
    except PermissionError as e:
        st.error(f"⛔ {str(e)}")
        return

    user_name = user.get("full_name", ADMIN_USER)
    user_initials = user.get("username", ADMIN_INITIALS)[:2].upper()
    render_top_nav(HOSPITAL_NAME, get_system_timestamp(), user_initials, user_name)

    hdr_col, signout_col = st.columns([5.2, 1.1], vertical_alignment="center")
    with hdr_col:
        st.markdown(f"""
        <div style="margin-bottom: 1.25rem;">
            <div style="display: flex; align-items: center; gap: 0.5rem;">
                <h2 style="font-weight: 800; color: #0F172A; margin: 0; font-size: 1.75rem;">⚙️ {t("settings_title")}</h2>
                <span style="background: #EFF6FF; color: #1E60F2; font-size: 0.75rem; font-weight: 700; padding: 0.2rem 0.6rem; border-radius: 6px; border: 1px solid #BFDBFE;">
                    Administrator Console
                </span>
            </div>
            <p style="color: #64748B; margin-top: 0.25rem; font-size: 0.88rem;">
                {t("settings_subtitle")}
            </p>
        </div>
        """, unsafe_allow_html=True)
    with signout_col:
        if st.button("🚪 Sign Out", key="btn_settings_signout", width="stretch", type="secondary"):
            logout_user()
            st.rerun()

    # Dedicated Language & Regional Preferences Card
    _SETTINGS_LANG_LABELS = {
        "en": "English",
        "te": "తెలుగు (Telugu)",
        "hi": "हिन्दी (Hindi)",
    }
    cur_lang = get_current_language()
    with st.container(border=True):
        st.markdown(f"""
        <div style="margin-bottom: 0.45rem;">
            <div style="font-size: 1.05rem; font-weight: 700; color: #0F172A;">🌐 {t('set_lang_prefs_hdr')}</div>
            <div style="font-size: 0.82rem; color: #64748B;">{t('set_lang_prefs_desc')}</div>
        </div>
        """, unsafe_allow_html=True)
        l_col1, l_col2 = st.columns([3.2, 1.3], vertical_alignment="center")
        with l_col1:
            selected_lang_code = st.radio(
                t("language_label"),
                options=list(SUPPORTED_LANGUAGES),
                index=list(SUPPORTED_LANGUAGES).index(cur_lang),
                format_func=lambda code: _SETTINGS_LANG_LABELS.get(code, code),
                horizontal=True,
                key="settings_language_radio",
                label_visibility="collapsed",
            )
        with l_col2:
            if st.button(t("set_apply_lang_btn"), type="primary", width="stretch", key="btn_save_language_pref"):
                if selected_lang_code != cur_lang:
                    set_current_language(selected_lang_code, persist=True)
                    st.session_state["lang_saved_notice"] = selected_lang_code
                    st.rerun()
                else:
                    st.info(t("set_lang_already_active"))
        if st.session_state.pop("lang_saved_notice", None):
            st.success(t("set_lang_saved_ok"))

    st.markdown("<div style='height: 0.5rem;'></div>", unsafe_allow_html=True)

    users_list = get_all_users(actor_user=user)
    admin_count = sum(1 for u in users_list if u.get("role") == ROLE_ADMIN and u.get("is_active", 1))
    officer_count = sum(1 for u in users_list if u.get("role") == ROLE_ADMISSION_OFFICER and u.get("is_active", 1))

    # Metric Cards
    m1, m2, m3, m4 = st.columns(4)
    with m1:
        st.metric(t("set_total_accessors"), f"{len(users_list)}", "Active Directory")
    with m2:
        st.metric(t("set_hosp_admins"), f"{admin_count}", "Full Command Access")
    with m3:
        st.metric(t("set_adm_officers"), f"{officer_count}", "Admission Scoped")
    with m4:
        st.metric(t("set_sec_level"), "NIST PBKDF2-SHA256", "Salted Hash Storage")

    st.markdown("<div style='height: 0.75rem;'></div>", unsafe_allow_html=True)

    tab_users, tab_add, tab_audit, tab_fhir = st.tabs([
        t("set_tab_users", count=len(users_list)),
        t("set_tab_add"),
        t("set_tab_audit"),
        "🏥 HL7 FHIR Exchange & Sync Queue"
    ])

    # =========================================================================
    # TAB 1: EXISTING USERS & ACCESS MANAGEMENT
    # =========================================================================
    with tab_users:
        st.markdown("""
        <div style="margin-bottom: 0.85rem;">
            <h4 style="margin: 0; color: #0F172A; font-weight: 700; font-size: 1.15rem;">Registered Accessors & Active Privileges</h4>
            <p style="margin: 0; font-size: 0.8rem; color: #64748B;">
                Authoritative user registry stored securely in the hospital database.
            </p>
        </div>
        """, unsafe_allow_html=True)

        if not users_list:
            st.info(t("set_no_users"))
        else:
            display_users = []
            for u in users_list:
                status_label = "🟢 Active" if u.get("is_active", 1) else "🔴 Deactivated"
                display_users.append({
                    "User ID": u.get("id"),
                    "Username": u.get("username"),
                    "Full Name": u.get("full_name"),
                    "Assigned Role": u.get("role"),
                    "Department": u.get("department", "Hospital"),
                    "Account Status": status_label,
                    "Created On": u.get("created_at", "Baseline"),
                    "Last Login": u.get("last_login") or "Never"
                })

            df_users = pd.DataFrame(display_users)
            st.dataframe(df_users, width="stretch", hide_index=True)

            # Unified Account & Security Management
            st.markdown("<div style='height: 0.5rem;'></div>", unsafe_allow_html=True)
            with st.container(border=True):
                st.markdown("""
                <div style="margin-bottom: 0.65rem;">
                    <div style="font-size: 0.95rem; font-weight: 800; color: #0F172A;">🛡️ Accessor Account & Security Management</div>
                    <div style="font-size: 0.76rem; color: #64748B;">
                        Select any staff member or your own account to update passwords, edit clinical titles, change roles, or toggle access status.
                    </div>
                </div>
                """, unsafe_allow_html=True)

                current_admin_user = (user.get("username") or "").strip().lower()
                user_options = {}
                for u in users_list:
                    uname = u['username']
                    is_self = " (You - Administrator)" if uname.lower() == current_admin_user else ""
                    user_options[f"{uname} — {u['full_name']} [{u['role']}]{is_self}"] = uname

                selected_label = st.selectbox(
                    "Select Account to Manage or Update:",
                    list(user_options.keys()),
                    key="sb_manage_user"
                )
                selected_username = user_options[selected_label]
                selected_obj = next((u for u in users_list if u['username'] == selected_username), None)

                if selected_obj:
                    is_self = selected_username.lower() == current_admin_user
                    is_currently_active = bool(selected_obj.get("is_active", 1))

                    # ---------------------------------------------------------
                    # PART 1: PROFILE & ROLE MANAGEMENT
                    # ---------------------------------------------------------
                    st.markdown("<div style='height: 0.35rem;'></div>", unsafe_allow_html=True)
                    st.markdown(f"""
                    <div style="background: #F8FAFC; border: 1px solid #E2E8F0; border-radius: 8px; padding: 0.6rem 0.85rem; margin-bottom: 0.75rem;">
                        <div style="font-size: 0.82rem; font-weight: 700; color: #1E293B; margin-bottom: 0.2rem; display: flex; align-items: center; gap: 0.4rem;">
                            <span>👤</span> Profile & Permissions: <b>{escape_html(selected_obj.get('full_name'))}</b> (@{escape_html(selected_username)})
                            {'<span style="font-size: 0.7rem; background: #DBEAFE; color: #1E40AF; padding: 1px 6px; border-radius: 4px; font-weight: 700;">Current Session</span>' if is_self else ''}
                        </div>
                        <div style="font-size: 0.74rem; color: #64748B;">
                            Status: <span style="font-weight: 700; color: {'#16A34A' if is_currently_active else '#DC2626'};">{'🟢 Active' if is_currently_active else '🔴 Suspended'}</span> • 
                            Assigned Role: <b>{escape_html(selected_obj.get('role'))}</b> • 
                            Department: <b>{escape_html(selected_obj.get('department') or 'General Hospital')}</b>
                        </div>
                    </div>
                    """, unsafe_allow_html=True)

                    col_name, col_dept, col_role = st.columns([2.4, 2.0, 1.6])
                    with col_name:
                        edit_name = st.text_input(
                            "Full Name & Title",
                            value=selected_obj.get("full_name", ""),
                            key=f"edit_name_{selected_username}"
                        )
                    with col_dept:
                        edit_dept = st.text_input(
                            "Hospital Department / Unit",
                            value=selected_obj.get("department", "Hospital Administration"),
                            key=f"edit_dept_{selected_username}"
                        )
                    with col_role:
                        role_choices = [ROLE_ADMIN, ROLE_ADMISSION_OFFICER]
                        cur_role_idx = 0 if selected_obj.get("role") == ROLE_ADMIN else 1
                        edit_role = st.selectbox(
                            "System Role",
                            role_choices,
                            index=cur_role_idx,
                            key=f"edit_role_{selected_username}"
                        )

                    btn_c1, btn_c2, btn_c3 = st.columns([1.8, 1.4, 1.4])
                    with btn_c1:
                        if st.button(t("set_save_profile"), type="secondary", width="stretch", key=f"btn_save_profile_{selected_username}"):
                            try:
                                update_user_profile(
                                    selected_username,
                                    full_name=edit_name.strip(),
                                    department=edit_dept.strip(),
                                    role=edit_role,
                                    actor_user=user
                                )
                                st.success(f"Profile for '{selected_username}' successfully updated!")
                                st.rerun()
                            except Exception as ex_p:
                                st.error(format_safe_ui_error(ex_p))

                    with btn_c2:
                        btn_label = "🔴 Deactivate" if is_currently_active else "🟢 Activate"
                        if st.button(btn_label, width="stretch", key=f"btn_toggle_user_status_{selected_username}"):
                            try:
                                toggle_user_status(selected_username, not is_currently_active, actor_user=user)
                                st.success(f"Accessor '{selected_username}' status updated!")
                                st.rerun()
                            except Exception as ex_t:
                                st.error(format_safe_ui_error(ex_t))

                    with btn_c3:
                        if st.button(t("set_del_account"), width="stretch", type="secondary", key=f"btn_del_user_{selected_username}"):
                            try:
                                delete_user(selected_username, actor_user=user)
                                st.success(f"Accessor account '{selected_username}' permanently removed.")
                                st.rerun()
                            except Exception as ex_d:
                                st.error(format_safe_ui_error(ex_d))

                    # ---------------------------------------------------------
                    # PART 2: PASSWORD MANAGEMENT (ANY OFFICER OR YOURSELF)
                    # ---------------------------------------------------------
                    st.markdown("<hr style='margin: 0.85rem 0 0.75rem 0; border: none; border-top: 1px dashed #CBD5E1;'/>", unsafe_allow_html=True)

                    pw_header = "🔑 Change Your Administrator Password" if is_self else f"🔑 Change Password for {selected_username} ({selected_obj.get('full_name')})"
                    pw_desc = (
                        "Update your administrator password. The new password will take effect immediately for future logins."
                        if is_self else
                        f"Reset the password for {selected_username}. They will use this new password upon next sign-in."
                    )
                    st.markdown(f"""
                    <div style="margin-bottom: 0.4rem;">
                        <div style="font-size: 0.86rem; font-weight: 700; color: #0F172A;">{pw_header}</div>
                        <div style="font-size: 0.74rem; color: #64748B;">{pw_desc}</div>
                    </div>
                    """, unsafe_allow_html=True)

                    pw_col1, pw_col2, pw_btn_col = st.columns([2.5, 2.5, 1.6])
                    with pw_col1:
                        new_pw_input = st.text_input(
                            "New Password",
                            type="password",
                            placeholder="Min 6 characters",
                            key=f"input_new_pw_{selected_username}"
                        )
                    with pw_col2:
                        confirm_pw_input = st.text_input(
                            "Confirm New Password",
                            type="password",
                            placeholder="Re-enter password",
                            key=f"input_confirm_pw_{selected_username}"
                        )
                    with pw_btn_col:
                        st.markdown("<div style='height: 1.7rem;'></div>", unsafe_allow_html=True)
                        if st.button(t("set_set_pw"), width="stretch", type="primary", key=f"btn_update_pw_{selected_username}"):
                            if not new_pw_input:
                                st.error(t("set_pw_req"))
                            elif new_pw_input.strip() != confirm_pw_input.strip():
                                st.error(t("set_pw_mismatch"))
                            else:
                                valid, msg = validate_password_complexity(new_pw_input.strip())
                                if not valid:
                                    st.error(f"❌ {msg}")
                                else:
                                    try:
                                        update_user_password(selected_username, new_pw_input.strip(), actor_user=user)
                                        success_msg = "Your administrator password has been updated!" if is_self else f"Password for '{selected_username}' has been updated!"
                                        st.success(success_msg)
                                        st.rerun()
                                    except Exception as e_pw:
                                        st.error(format_safe_ui_error(e_pw))

    # =========================================================================
    # TAB 2: PROVISION NEW ACCESSOR ACCOUNT
    # =========================================================================
    with tab_add:
        st.markdown("""
        <div style="margin-bottom: 0.85rem;">
            <h4 style="margin: 0; color: #0F172A; font-weight: 700; font-size: 1.15rem;">Provision New Hospital Accessor</h4>
            <p style="margin: 0; font-size: 0.8rem; color: #64748B;">
                Create an authenticated user account and grant authorized Administrator or Admission Officer role boundaries.
            </p>
        </div>
        """, unsafe_allow_html=True)

        col_form, col_info = st.columns([1.3, 1.0], gap="medium")

        with col_form:
            with st.container(border=True):
                st.markdown("<div style='font-size: 0.88rem; font-weight: 700; color: #1E293B; margin-bottom: 0.5rem;'>Accessor Credentials & Role Definition</div>", unsafe_allow_html=True)

                f1, f2 = st.columns(2)
                with f1:
                    new_username = st.text_input("Username / Employee ID *", placeholder="e.g. dr_verma or admit_officer_3", key="new_u_username")
                with f2:
                    new_fullname = st.text_input("Full Name *", placeholder="e.g. Dr. Kavita Verma", key="new_u_fullname")

                f3, f4 = st.columns(2)
                with f3:
                    new_role = st.selectbox(
                        "Assigned Role *",
                        [ROLE_ADMISSION_OFFICER, ROLE_ADMIN],
                        format_func=lambda x: "📋 Admission Officer (Admission Scoped)" if x == ROLE_ADMISSION_OFFICER else "👑 Admin (Full Command Center)",
                        key="new_u_role"
                    )
                with f4:
                    new_dept = st.selectbox(
                        "Clinical Department",
                        [
                            "Central Admissions & Triage",
                            "Hospital Administration",
                            "Emergency Medicine",
                            "Internal Medicine",
                            "Critical Care / ICU",
                            "Surgical Services",
                            "Pediatrics",
                            "Obstetrics & Gynecology",
                            "Orthopedics"
                        ],
                        key="new_u_dept"
                    )

                p1, p2 = st.columns(2)
                with p1:
                    new_pw = st.text_input("Temporary Password *", type="password", placeholder="Min 8 characters", key="new_u_pw")
                with p2:
                    new_pw_conf = st.text_input("Confirm Temporary Password *", type="password", placeholder="Re-enter password", key="new_u_pw_conf")

                force_mcp = st.checkbox(t("set_req_pw_first"), value=True, key="new_u_force_mcp")

                st.markdown("<div style='height: 0.35rem;'></div>", unsafe_allow_html=True)
                if st.button(t("set_provision_btn"), type="primary", width="stretch", key="btn_submit_new_user"):
                    if not new_username.strip():
                        st.error(t("set_user_req"))
                    elif not new_fullname.strip():
                        st.error(t("set_name_req"))
                    elif not new_pw:
                        st.error(t("set_pw_req"))
                    elif new_pw != new_pw_conf:
                        st.error(t("set_pw_mismatch"))
                    else:
                        valid, val_msg = validate_password_complexity(new_pw.strip())
                        if not valid:
                            st.error(f"❌ {val_msg}")
                        else:
                            try:
                                created = create_new_user(
                                    username=new_username,
                                    password=new_pw,
                                    role=new_role,
                                    full_name=new_fullname,
                                    department=new_dept,
                                    actor_user=user,
                                    must_change_password=force_mcp
                                )
                                st.success(f"✅ Accessor account successfully provisioned for **{created['full_name']}** (`{created['username']}`) with role **{created['role']}**!")
                                st.toast(f"Account '{created['username']}' provisioned successfully!")
                                st.rerun()
                            except Exception as ex:
                                st.error(f"❌ Failed to provision account: {format_safe_ui_error(ex)}")

        with col_info:
            with st.container(border=True):
                st.markdown("<div style='font-size: 0.88rem; font-weight: 700; color: #1E293B; margin-bottom: 0.45rem;'>🔐 Role-Based Permission Scope</div>", unsafe_allow_html=True)

                st.markdown("""
                <div style="background: #F8FAFC; border-radius: 8px; border: 1px solid #E2E8F0; padding: 0.75rem; font-size: 0.78rem; color: #334155; line-height: 1.55;">
                    <b style="color: #1E60F2;">👑 ADMIN Capabilities:</b>
                    <ul style="margin: 0.2rem 0 0.5rem 1rem; padding: 0;">
                        <li>Full Hospital Command Center Dashboard & Operational KPIs</li>
                        <li>AI Dashboard Summarizer & Follow-up Q&A Assistant</li>
                        <li>ML Emergency Patient Demand Forecasting</li>
                        <li>Linear Programming Resource Allocation Optimizer</li>
                        <li>What-if Scenario Disaster Simulator</li>
                        <li>Clinical Decision Audit Logging & Historical Records</li>
                        <li>System Settings & User Access Management</li>
                    </ul>
                    <b style="color: #10B981;">📋 ADMISSION_OFFICER Capabilities:</b>
                    <ul style="margin: 0.2rem 0 0 1rem; padding: 0;">
                        <li>Admission & Bed Allocation Workspace</li>
                        <li>Patient Clinical Intake & Demographic Registration</li>
                        <li>Real-Time Departmental Bed Availability Matrix</li>
                        <li>Active Inpatient Roster & Disposition Tracking</li>
                        <li>Clinical Patient Discharge & Immediate Bed Release</li>
                    </ul>
                </div>
                """, unsafe_allow_html=True)

    # =========================================================================
    # TAB 3: SECURITY & AUDIT TRAIL
    # =========================================================================
    with tab_audit:
        st.markdown("""
        <div style="margin-bottom: 0.85rem;">
            <h4 style="margin: 0; color: #0F172A; font-weight: 700; font-size: 1.15rem;">Audit Log Integrity Verification (SQLite Hash Chain)</h4>
            <p style="margin: 0; font-size: 0.8rem; color: #64748B;">
                Read-only cryptographic SHA-256 verification of the local SQLite <code>audit_logs</code> hash chain.
            </p>
        </div>
        """, unsafe_allow_html=True)

        if has_permission(user, "audit.view"):
            st.info(
                "Scope Notice: Integrity checks verify the local **SQLite** `audit_logs` hash chain only. "
                "PostgreSQL audit log verification is currently unavailable."
            )

            if st.button("🛡️ Verify Audit Log Integrity", key="btn_verify_audit_integrity", type="secondary"):
                try:
                    st.session_state["audit_integrity_result"] = verify_audit_integrity(actor_user=user)
                except Exception as exc_int:
                    st.error(format_safe_ui_error(exc_int, fallback="Unable to verify audit log integrity safely."))

            integrity_res = st.session_state.get("audit_integrity_result")
            if isinstance(integrity_res, dict):
                if integrity_res.get("valid"):
                    st.success(f"✅ {integrity_res.get('summary')}")
                else:
                    st.error(f"❌ {integrity_res.get('first_failure') or 'Audit log integrity verification failed.'}")

                ic1, ic2, ic3, ic4 = st.columns(4)
                with ic1:
                    st.metric("Integrity Status", integrity_res.get("status", "UNKNOWN"))
                with ic2:
                    st.metric(
                        "Total Records Checked",
                        f"{integrity_res.get('total_records', 0)} ({integrity_res.get('chained_records', 0)} chained)",
                    )
                with ic3:
                    st.metric("Hash Chain Valid", "Yes" if integrity_res.get("valid") else "No")
                with ic4:
                    st.metric("Database Checked", integrity_res.get("database_checked", "SQLite (local audit_logs)"))

                st.caption(
                    f"Verification Timestamp: `{integrity_res.get('verified_at', '-')}` | "
                    f"PostgreSQL Verified: `No (unavailable — SQLite-only check)`"
                )
        else:
            st.error("⛔ Access Denied: Administrator privileges required to inspect or verify audit logs.")

        st.markdown("<hr style='margin: 0.9rem 0; border: none; border-top: 1px solid #E2E8F0;'/>", unsafe_allow_html=True)

        st.markdown("""
        <div style="margin-bottom: 0.85rem;">
            <h4 style="margin: 0; color: #0F172A; font-weight: 700; font-size: 1.15rem;">Recent Security & RBAC Audit Logs</h4>
            <p style="margin: 0; font-size: 0.8rem; color: #64748B;">
                Tamper-resistant audit events tracking authentication attempts, account creation, and role updates.
            </p>
        </div>
        """, unsafe_allow_html=True)

        logs = get_recent_audit_logs(limit=100, actor_user=user)
        if not logs:
            st.info(t("set_no_audit"))
        else:
            log_rows = []
            for l in logs:
                log_rows.append({
                    "Timestamp": l.get("timestamp"),
                    "Actor": l.get("actor_username"),
                    "Role": l.get("actor_role"),
                    "Action": l.get("action"),
                    "Target ID": l.get("target_id") or "-",
                    "Target Type": l.get("target_type") or "-",
                    "Outcome": "✅ " + l.get("status") if l.get("status") == "SUCCESS" else "❌ " + l.get("status"),
                    "Details": l.get("details") or ""
                })
            df_logs = pd.DataFrame(log_rows)
            st.dataframe(df_logs, width="stretch", hide_index=True)

    # =========================================================================
    # TAB 4: HL7 FHIR R4 EXCHANGE & SYNC QUEUE
    # =========================================================================
    with tab_fhir:
        from services.fhir_client import FhirClient
        from services.fhir_sync_service import (
            get_fhir_mappings,
            get_fhir_sync_queue,
            manual_retry_fhir_event,
            process_fhir_sync_queue,
            sync_incoming_encounters,
        )

        st.markdown("""
        <div style="margin-bottom: 0.75rem;">
            <h4 style="margin: 0; color: #0F172A; font-weight: 700; font-size: 1.15rem;">HL7 FHIR R4 Server Connectivity & Sync Queue</h4>
            <p style="margin: 0; font-size: 0.8rem; color: #64748B;">
                Bidirectional Patient, Encounter, and Location synchronization with HAPI FHIR R4 (3 automatic retries + manual recovery).
            </p>
        </div>
        """, unsafe_allow_html=True)

        fc1, fc2 = st.columns([2.5, 1.5])
        with fc1:
            conn_status = FhirClient(timeout_seconds=2.0).check_connectivity()
            if conn_status.get("connected"):
                st.success(
                    f"🟢 Connected to {conn_status.get('server_name')} "
                    f"(FHIR {conn_status.get('fhir_version')} • {conn_status.get('latency_ms')} ms) "
                    f"at `{conn_status.get('base_url')}`"
                )
            else:
                st.warning(
                    f"🟠 HAPI FHIR unavailable at `{conn_status.get('base_url')}` — "
                    f"local VitalOptima operations continue normally. ({conn_status.get('error')})"
                )
        with fc2:
            if st.button("🔄 Sync FHIR Now", key="settings_fhir_sync_now", type="primary", width="stretch"):
                in_res = sync_incoming_encounters(actor_user=user)
                out_res = process_fhir_sync_queue(ignore_backoff=True)
                st.info(
                    f"Inbound: {in_res.get('imported', 0)} admitted, {in_res.get('discharged', 0)} discharged | "
                    f"Outbound: {out_res.get('synced', 0)} synced, {out_res.get('retrying', 0)} retrying, {out_res.get('failed', 0)} failed"
                )
                if in_res.get("errors"):
                    st.error(" | ".join(in_res["errors"]))
                st.rerun()

        queue_rows = get_fhir_sync_queue(limit=50)
        if queue_rows:
            st.markdown("##### Synchronization Queue & Retry Status")
            st.dataframe(pd.DataFrame([{
                "Queue ID": q["queue_id"],
                "Local ID": q["local_record_id"],
                "FHIR ID": q.get("fhir_resource_id") or "—",
                "Direction": q["sync_direction"],
                "Op": q["operation_type"],
                "Status": "SYNC FAILED" if q["status"] == "FAILED" else ("SYNC PENDING" if q["status"] in ("PENDING", "RETRYING") else "SYNCED"),
                "Attempts": f"{q['attempt_count']}/{q['max_retries'] + 1}",
                "Next Retry": q.get("next_retry_at") or "—",
                "Last Error": q.get("last_error") or "—",
            } for q in queue_rows]), width="stretch", hide_index=True)

            failed_items = [q for q in queue_rows if q["status"] in ("FAILED", "RETRYING")]
            if failed_items:
                sel_retry = st.selectbox(
                    "Select Failed/Retrying Operation for Manual Retry",
                    [f"{q['queue_id']} ({q['local_record_id']} — {q['status']})" for q in failed_items],
                    key="fhir_manual_retry_select",
                )
                if st.button("🔁 Retry Selected Operation", key="fhir_manual_retry_btn"):
                    target_qid = sel_retry.split(" ", 1)[0]
                    r_res = manual_retry_fhir_event(target_qid, actor_user=user)
                    st.success(f"Retry executed: {r_res}")
                    st.rerun()
        else:
            st.info("No FHIR synchronization queue entries recorded yet.")

        mappings = get_fhir_mappings(limit=50)
        if mappings:
            st.markdown("##### Persisted FHIR Resource Mappings")
            st.dataframe(pd.DataFrame([{
                "Resource": m["resource_type"],
                "FHIR ID": m["fhir_id"],
                "Local ID": m["local_id"],
                "Department": m.get("department") or "—",
                "Origin": m["last_origin"],
                "Status": m["sync_status"],
                "Last Synced": m.get("last_synced_at") or "—",
            } for m in mappings]), width="stretch", hide_index=True)

    render_footer()
