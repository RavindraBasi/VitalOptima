"""Dashboard and operational controls for the persistent Surge Book."""

import pandas as pd
import streamlit as st

from services.admission_service import get_all_departments
from services.auth_service import has_permission
from services.surge_service import (
    activate_surge,
    deactivate_surge,
    get_surge_book,
    record_surge_playbook_action,
)


def render_surge_book(compact=True, user=None):
    book = get_surge_book(event_limit=5 if compact else 30)
    state = book["current"]
    st.html("""
    <div class="panel-header" style="margin-bottom: 0.35rem;">
        <div class="panel-title" style="font-size: 0.90rem; white-space: nowrap;">
            <span style="color:#EF4444;">🚨</span> Operational Surge Book
        </div>
    </div>
    """)

    if state["is_active"]:
        st.warning(
            f"**ACTIVE — {state['surge_type']} (+{state['surge_level_pct']}%)**  \n"
            f"Affected: {', '.join(state['affected_departments'])}  \n"
            f"Reason: {state['reason']}"
        )
        if state["capacity_reductions"]:
            st.caption(
                "Surge capacity restrictions: "
                + ", ".join(
                    f"{department}: −{count} beds"
                    for department, count in state["capacity_reductions"].items()
                )
            )
    else:
        st.success("**INACTIVE** — No operational surge is currently active.")

    st.caption(
        f"Last updated: {state['updated_at']} by {state['updated_by']}"
        + (
            f" · Activated: {state['activated_at']}"
            if state["is_active"] and state["activated_at"]
            else ""
        )
    )

    if user is None:
        from services.auth_service import get_current_user
        user = get_current_user()
    can_manage = has_permission(user, "optimization.manage")
    if can_manage:
        _render_controls(state, user)

    if book["events"]:
        st.html("<div style='font-size:0.82rem; font-weight:700; color:#0F172A; margin:0.5rem 0 0.3rem 0;'>Recent Surge Events</div>")
        if compact:
            rows = [{
                "Event": event["event_type"].replace("_", " ").title(),
                "Units": ", ".join(event["affected_departments"]) or "—",
                "By": event["actor_username"],
            } for event in book["events"]]
        else:
            rows = [{
                "Time": event["occurred_at"],
                "Event": event["event_type"].replace("_", " ").title(),
                "Affected Departments": ", ".join(event["affected_departments"]),
                "Responsible User": event["actor_username"],
                "Details": event["reason"],
            } for event in book["events"]]
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
    elif not compact:
        st.info("No operational surge events have been recorded.")


def _render_controls(state, user):
    departments = get_all_departments()
    dept_by_name = {
        row["department"]: row for row in departments
        if int(row.get("total_capacity", 0)) > 0
    }
    options = sorted(dept_by_name.keys())

    if not state["is_active"]:
        with st.expander("Activate operational surge", expanded=False):
            affected = st.multiselect(
                "Affected departments",
                options,
                key="surge_activate_departments",
                help="Select departments from the hospital database to configure bed restrictions.",
            )
            with st.form("surge_activate_form"):
                surge_type = st.selectbox(
                    "Surge type",
                    [
                        "Mass Casualty Incident",
                        "Winter Respiratory Surge",
                        "Staffing/Critical Capacity Event",
                        "Other",
                    ],
                    key="surge_activate_type",
                )
                surge_level = st.slider(
                    "Surge demand level (%)",
                    min_value=1,
                    max_value=100,
                    value=20,
                    key="surge_activate_level",
                )
                reductions = {}
                if affected:
                    st.caption("Optional operational bed-capacity restrictions")
                    for department in affected:
                        resource = dept_by_name[department]
                        maximum = max(0, int(resource["available_capacity"]))
                        if maximum:
                            reduction = st.number_input(
                                f"{department} beds unavailable during surge (max {maximum} available)",
                                min_value=0,
                                max_value=maximum,
                                value=min(1, maximum),
                                step=1,
                                key=f"surge_reduction_{department}",
                            )
                            if reduction:
                                reductions[department] = int(reduction)
                        else:
                            st.caption(f"{department}: 0 available beds to restrict.")
                reason = st.text_input(
                    "Reason for activation",
                    key="surge_activate_reason",
                )
                playbook = st.text_input(
                    "Associated playbook / initial action (optional)",
                    key="surge_activate_playbook",
                )
                submitted = st.form_submit_button(
                    "Activate Surge",
                    type="primary",
                    width="stretch",
                )
            if submitted:
                try:
                    result = activate_surge(
                        surge_type=surge_type,
                        surge_level_pct=surge_level,
                        affected_departments=affected,
                        capacity_reductions=reductions,
                        reason=reason,
                        playbook_action=playbook,
                        actor_user=user,
                    )
                    st.success(
                        "Surge activated."
                        if result["changed"]
                        else "This surge configuration is already active."
                    )
                    st.rerun()
                except (ValueError, PermissionError, RuntimeError) as exc:
                    st.error(f"Could not activate surge: {exc}")
    else:
        with st.form("surge_playbook_form"):
            playbook = st.text_input(
                "Record a playbook action",
                key="surge_playbook_action",
            )
            playbook_submitted = st.form_submit_button(
                "Record Playbook Action",
                width="stretch",
            )
        if playbook_submitted:
            try:
                record_surge_playbook_action(playbook, actor_user=user)
                st.success("Playbook action recorded.")
                st.rerun()
            except (ValueError, PermissionError) as exc:
                st.error(f"Could not record playbook action: {exc}")

        with st.form("surge_deactivate_form"):
            reason = st.text_input(
                "Deactivation reason (optional)",
                key="surge_deactivate_reason",
            )
            submitted = st.form_submit_button(
                "Deactivate Surge",
                type="secondary",
                width="stretch",
            )
        if submitted:
            try:
                result = deactivate_surge(reason=reason, actor_user=user)
                st.success(
                    "Surge deactivated."
                    if result["changed"]
                    else "No active surge to deactivate."
                )
                st.rerun()
            except PermissionError as exc:
                st.error(f"Could not deactivate surge: {exc}")
