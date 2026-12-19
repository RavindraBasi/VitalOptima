"""
VitalOptima Guided Onboarding UI (R5.4 Commit 1)

Renders an accessible, mobile-responsive 5-step first-run walkthrough
dialog after authentication without blocking or redesigning existing screens.
"""
from __future__ import annotations

from typing import Any, Dict

import streamlit as st

from localization import t
from services.onboarding_service import (
    ONBOARDING_STEPS,
    TOTAL_ONBOARDING_STEPS,
    mark_onboarding_status,
    should_show_onboarding,
)


@st.dialog("VitalOptima", width="large")
def _show_onboarding_dialog(username: str) -> None:
    step_num = int(st.session_state.get("_onboarding_step", 1))
    step_num = max(1, min(TOTAL_ONBOARDING_STEPS, step_num))
    step_data = ONBOARDING_STEPS[step_num - 1]

    progress_label = t("onb_progress", current=step_num, total=TOTAL_ONBOARDING_STEPS)
    st.html(
        f"<div role='status' aria-live='polite' style='display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:0.5rem;margin-bottom:0.4rem;'>"
        f"<span style='font-size:0.85rem;font-weight:700;color:#1E293B;'>{t('onb_dialog_title')}</span>"
        f"<span style='background:#DBEAFE;color:#1E40AF;font-size:0.75rem;font-weight:700;padding:0.18rem 0.6rem;border-radius:999px;'>{progress_label}</span>"
        f"</div>"
    )
    st.progress(step_num / TOTAL_ONBOARDING_STEPS)

    title = t(step_data["title_key"])
    desc = t(step_data["desc_key"])
    st.html(
        f"<div role='region' aria-label='{title}' style='background:#F8FAFC;border:1px solid #E2E8F0;border-left:5px solid #1E60F2;border-radius:12px;padding:1.1rem 1.2rem;margin:0.75rem 0;overflow-wrap:anywhere;'>"
        f"<div style='font-size:1.75rem;line-height:1.2;margin-bottom:0.4rem;' aria-hidden='true'>{step_data['icon']}</div>"
        f"<h3 style='margin:0 0 0.45rem 0;color:#0F172A;font-weight:800;font-size:1.15rem;'>{title}</h3>"
        f"<p style='margin:0;color:#334155;font-size:0.92rem;line-height:1.55;'>{desc}</p>"
        f"</div>"
    )

    c_skip, c_prev, c_next = st.columns([1.2, 1.2, 1.4], gap="small")
    with c_skip:
        if st.button(t("onb_skip_btn"), key="onb_btn_skip", width="stretch", type="secondary"):
            mark_onboarding_status(username, "skipped")
            st.rerun()
    with c_prev:
        if step_num > 1:
            if st.button(t("onb_prev_btn"), key="onb_btn_prev", width="stretch", type="secondary"):
                st.session_state["_onboarding_step"] = step_num - 1
                st.rerun()
    with c_next:
        if step_num < TOTAL_ONBOARDING_STEPS:
            if st.button(t("onb_next_btn"), key="onb_btn_next", width="stretch", type="primary"):
                st.session_state["_onboarding_step"] = step_num + 1
                st.rerun()
        else:
            if st.button(t("onb_finish_btn"), key="onb_btn_finish", width="stretch", type="primary"):
                mark_onboarding_status(username, "completed")
                st.toast(t("onb_completed_toast"))
                st.rerun()


def render_onboarding_if_needed(current_user: Dict[str, Any]) -> None:
    """Opens the guided onboarding dialog once for authenticated first-run users."""
    if not current_user or not current_user.get("username"):
        return
    if st.session_state.get("vo_notif_dialog_open", False):
        return
    if should_show_onboarding(current_user):
        _show_onboarding_dialog(str(current_user["username"]))
