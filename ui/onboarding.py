"""
VitalOptima Guided Onboarding UI (R5.4)

Renders a premium, animated, role-aware, mobile-responsive 5-step product tour
dialog introducing the entire VitalOptima application without fabricating metrics
or disrupting existing navigation.
"""
from __future__ import annotations

from functools import lru_cache
import html
from pathlib import Path
from typing import Any, Dict

import streamlit as st
import streamlit.components.v1 as components

from localization import t
from services.onboarding_service import (
    TOTAL_ONBOARDING_STEPS,
    get_onboarding_steps_for_role,
    mark_onboarding_status,
    should_show_onboarding,
)
from ui.components import get_brand_logo_html


def _build_admin_illustration(step_num: int) -> str:
    """Return an animated, non-fabricated schematic illustration for Admin onboarding steps."""
    if step_num == 1:
        return """
        <div class="vo-onb-visual-card">
            <span class="vo-onb-visual-tag">Platform Architecture &amp; Navigation</span>
            <div class="vo-onb-wire-grid">
                <div class="vo-onb-wire-side">
                    <div style="font-size:0.63rem;font-weight:800;color:#93C5FD;letter-spacing:0.05em;">LEFT SIDEBAR</div>
                    <div class="vo-onb-wire-nav is-lit">Dashboard</div>
                    <div class="vo-onb-wire-nav">AI Insights &amp; Agent</div>
                    <div class="vo-onb-wire-nav">Resource Mgmt</div>
                    <div class="vo-onb-wire-nav">Demand Forecast</div>
                    <div class="vo-onb-wire-nav">Optimization</div>
                    <div class="vo-onb-wire-nav">Settings &amp; Help</div>
                </div>
                <div style="display:flex;flex-direction:column;gap:0.55rem;justify-content:space-between;">
                    <div class="vo-onb-mini-panel">
                        <div style="display:flex;align-items:center;justify-content:space-between;font-size:0.74rem;font-weight:700;color:#F8FAFC;">
                            <span>Command Center</span>
                            <span style="color:#38BDF8;font-size:0.66rem;">ADMIN ROLE</span>
                        </div>
                        <svg width="100%" height="34" viewBox="0 0 220 34" fill="none" style="margin-top:0.25rem;">
                            <path class="vo-onb-dash-flow" d="M4 17 H106" stroke="#38BDF8" stroke-width="2" stroke-linecap="round"/>
                            <polygon points="106,12 115,17 106,22" fill="#38BDF8"/>
                            <rect x="118" y="4" width="98" height="26" rx="7" fill="rgba(16,185,129,0.22)" stroke="#34D399"/>
                            <text x="167" y="20" text-anchor="middle" fill="#D1FAE5" font-size="9.5" font-weight="700">Admission Workspace</text>
                        </svg>
                    </div>
                    <div class="vo-onb-mini-panel">
                        <div style="font-size:0.64rem;font-weight:700;color:#93C5FD;margin-bottom:0.32rem;">CORE HOSPITAL WORKFLOW</div>
                        <div class="vo-onb-flow-row">
                            <span class="vo-onb-flow-pill">1. Monitor</span>
                            <span>&rarr;</span>
                            <span class="vo-onb-flow-pill">2. Forecast</span>
                            <span>&rarr;</span>
                            <span class="vo-onb-flow-pill">3. Optimize</span>
                            <span>&rarr;</span>
                            <span class="vo-onb-flow-pill">4. Audit</span>
                        </div>
                    </div>
                </div>
            </div>
        </div>
        """

    if step_num == 2:
        return """
        <div class="vo-onb-visual-card">
            <span class="vo-onb-visual-tag">Live Telemetry &amp; AI Briefing</span>
            <div style="display:grid;grid-template-columns:repeat(2,1fr);gap:0.45rem;">
                <div class="vo-onb-mini-panel">
                    <div style="font-size:0.68rem;font-weight:700;color:#E2E8F0;">General Beds</div>
                    <div class="vo-onb-bar-track"><div class="vo-onb-bar-fill" style="width:74%;background:linear-gradient(90deg,#1769FF,#38BDF8);"></div></div>
                </div>
                <div class="vo-onb-mini-panel">
                    <div style="font-size:0.68rem;font-weight:700;color:#E2E8F0;">ICU Beds</div>
                    <div class="vo-onb-bar-track"><div class="vo-onb-bar-fill" style="width:68%;background:linear-gradient(90deg,#6366F1,#A855F7);"></div></div>
                </div>
                <div class="vo-onb-mini-panel">
                    <div style="font-size:0.68rem;font-weight:700;color:#E2E8F0;">Staff Coverage</div>
                    <div class="vo-onb-bar-track"><div class="vo-onb-bar-fill" style="width:86%;background:linear-gradient(90deg,#0D9488,#10B981);"></div></div>
                </div>
                <div class="vo-onb-mini-panel">
                    <div style="font-size:0.68rem;font-weight:700;color:#E2E8F0;">Operating Rooms</div>
                    <div class="vo-onb-bar-track"><div class="vo-onb-bar-fill" style="width:62%;background:linear-gradient(90deg,#0284C7,#06B6D4);"></div></div>
                </div>
            </div>
            <div class="vo-onb-mini-panel" style="display:flex;align-items:center;justify-content:space-between;gap:0.6rem;">
                <div style="flex:1;">
                    <div style="font-size:0.66rem;font-weight:700;color:#93C5FD;margin-bottom:0.2rem;">Predicted vs. Actual Arrivals</div>
                    <svg width="100%" height="44" viewBox="0 0 210 44" fill="none">
                        <path class="vo-onb-draw-path" d="M6 34 C40 28, 65 14, 102 20 C138 26, 165 10, 204 14" stroke="#38BDF8" stroke-width="2.4" stroke-linecap="round"/>
                        <path d="M6 36 C42 32, 70 18, 106 23 C140 28, 168 15, 204 18" stroke="#A78BFA" stroke-width="1.8" stroke-dasharray="4 4"/>
                    </svg>
                </div>
                <div style="background:rgba(23,105,255,0.28);border:1px solid rgba(147,197,253,0.45);border-radius:10px;padding:0.42rem 0.55rem;text-align:center;min-width:94px;">
                    <div style="font-size:0.85rem;">✨</div>
                    <div style="font-size:0.66rem;font-weight:800;color:#E0F2FE;">AI Insights</div>
                    <div style="font-size:0.60rem;color:#93C5FD;">Live Q&amp;A</div>
                </div>
            </div>
        </div>
        """

    if step_num == 3:
        return """
        <div class="vo-onb-visual-card">
            <span class="vo-onb-visual-tag">Planning &amp; Decision Support</span>
            <div style="display:grid;grid-template-columns:1.1fr 1fr;gap:0.5rem;">
                <div class="vo-onb-mini-panel">
                    <div style="font-size:0.66rem;font-weight:700;color:#93C5FD;">7-Day Demand Forecast</div>
                    <svg width="100%" height="52" viewBox="0 0 150 52" fill="none" style="margin-top:0.2rem;">
                        <path d="M6 38 L34 31 L62 24 L90 29 L118 16 L144 19 L144 36 L118 33 L90 42 L62 37 L34 43 L6 46 Z" fill="rgba(56,189,248,0.16)"/>
                        <path class="vo-onb-draw-path" d="M6 42 L34 37 L62 30 L90 35 L118 24 L144 27" stroke="#38BDF8" stroke-width="2.4" stroke-linecap="round"/>
                    </svg>
                    <div style="font-size:0.62rem;color:#CBD5E1;">Resource Mgmt &bull; Prediction Intervals</div>
                </div>
                <div class="vo-onb-mini-panel">
                    <div style="font-size:0.66rem;font-weight:700;color:#6EE7B7;">7-Day Nurse Roster</div>
                    <div style="display:grid;grid-template-columns:repeat(7,1fr);gap:3px;margin:0.38rem 0;">
                        <span style="height:12px;border-radius:3px;background:#10B981;"></span>
                        <span style="height:12px;border-radius:3px;background:#1769FF;"></span>
                        <span style="height:12px;border-radius:3px;background:#10B981;"></span>
                        <span style="height:12px;border-radius:3px;background:#06B6D4;"></span>
                        <span style="height:12px;border-radius:3px;background:#10B981;"></span>
                        <span style="height:12px;border-radius:3px;background:#1769FF;"></span>
                        <span style="height:12px;border-radius:3px;background:#06B6D4;"></span>
                    </div>
                    <div style="font-size:0.62rem;color:#CBD5E1;">LP Optimizer &bull; Review Shifts</div>
                </div>
            </div>
            <div class="vo-onb-mini-panel" style="display:flex;align-items:center;justify-content:space-between;">
                <div>
                    <div style="font-size:0.68rem;font-weight:700;color:#E0F2FE;">What-if Simulator</div>
                    <div style="font-size:0.62rem;color:#94A3B8;">Stress-test surge scenarios before approval</div>
                </div>
                <div style="width:92px;">
                    <div class="vo-onb-bar-track"><div class="vo-onb-bar-fill" style="width:82%;background:linear-gradient(90deg,#F59E0B,#EF4444);"></div></div>
                </div>
            </div>
        </div>
        """

    if step_num == 4:
        return """
        <div class="vo-onb-visual-card">
            <span class="vo-onb-visual-tag">Clinical Operations &amp; Traceability</span>
            <div class="vo-onb-mini-panel">
                <div style="font-size:0.65rem;font-weight:700;color:#6EE7B7;margin-bottom:0.32rem;">ADMISSION WORKSPACE FLOW</div>
                <div class="vo-onb-flow-row">
                    <span class="vo-onb-flow-pill">Patient Intake</span>
                    <span>&rarr;</span>
                    <span class="vo-onb-flow-pill" style="background:rgba(16,185,129,0.25);border-color:#34D399;">Bed Allocation</span>
                    <span>&rarr;</span>
                    <span class="vo-onb-flow-pill">Discharge</span>
                </div>
            </div>
            <div style="display:grid;grid-template-columns:1fr 1fr;gap:0.45rem;">
                <div class="vo-onb-mini-panel">
                    <div style="font-size:0.66rem;font-weight:700;color:#FDE68A;">Inventory Forecasting</div>
                    <div class="vo-onb-bar-track" style="margin-top:0.35rem;"><div class="vo-onb-bar-fill" style="width:76%;background:#10B981;"></div></div>
                    <div class="vo-onb-bar-track" style="margin-top:0.28rem;"><div class="vo-onb-bar-fill" style="width:28%;background:#F59E0B;"></div></div>
                    <div style="font-size:0.61rem;color:#CBD5E1;margin-top:0.25rem;">Stockout &amp; reorder alerts</div>
                </div>
                <div class="vo-onb-mini-panel">
                    <div style="font-size:0.66rem;font-weight:700;color:#93C5FD;">Decision Log &amp; Records</div>
                    <div style="display:flex;flex-direction:column;gap:4px;margin-top:0.32rem;font-size:0.61rem;color:#E2E8F0;">
                        <div>● Audit trail entry recorded</div>
                        <div>● PostgreSQL / SQLite explorer</div>
                    </div>
                </div>
            </div>
        </div>
        """

    # Step 5
    return """
    <div class="vo-onb-visual-card">
        <span class="vo-onb-visual-tag">Alerts, Controls &amp; Help Access</span>
        <div class="vo-onb-mini-panel" style="display:flex;align-items:center;justify-content:space-between;gap:0.65rem;">
            <div style="display:flex;align-items:center;gap:0.5rem;">
                <span class="vo-onb-bell-anim" style="font-size:1.35rem;" aria-hidden="true">🔔</span>
                <div>
                    <div style="font-size:0.70rem;font-weight:700;color:#F8FAFC;">Notification Bell &amp; Audio</div>
                    <div style="display:flex;gap:0.28rem;margin-top:0.22rem;">
                        <span style="font-size:0.58rem;font-weight:700;padding:1px 6px;border-radius:99px;background:rgba(239,68,68,0.28);color:#FCA5A5;">CRITICAL</span>
                        <span style="font-size:0.58rem;font-weight:700;padding:1px 6px;border-radius:99px;background:rgba(245,158,11,0.28);color:#FDE68A;">WARNING</span>
                        <span style="font-size:0.58rem;font-weight:700;padding:1px 6px;border-radius:99px;background:rgba(56,189,248,0.22);color:#BAE6FD;">INFO</span>
                    </div>
                </div>
            </div>
            <div class="vo-onb-wave" aria-hidden="true"><span></span><span></span><span></span><span></span></div>
        </div>
        <div style="display:grid;grid-template-columns:1fr 1fr;gap:0.45rem;">
            <div class="vo-onb-mini-panel">
                <div style="font-size:0.66rem;font-weight:700;color:#93C5FD;">Settings Console</div>
                <div style="font-size:0.61rem;color:#E2E8F0;margin-top:0.22rem;">EN &bull; తెలుగు &bull; हिन्दी</div>
                <div style="font-size:0.61rem;color:#94A3B8;margin-top:0.12rem;">RBAC &bull; HL7 FHIR R4 Sync</div>
            </div>
            <div class="vo-onb-mini-panel" style="border-color:rgba(52,211,153,0.45);background:rgba(16,185,129,0.14);">
                <div style="font-size:0.66rem;font-weight:800;color:#6EE7B7;">Need Help Anytime?</div>
                <div style="font-size:0.61rem;color:#D1FAE5;margin-top:0.22rem;">Settings &rarr; Guided Tour &amp; Help</div>
                <div style="font-size:0.61rem;color:#A7F3D0;margin-top:0.12rem;">Replay Guided Tour</div>
            </div>
        </div>
    </div>
    """


def _build_officer_illustration(step_num: int) -> str:
    """Return an animated schematic strictly scoped to Admission Officer permissions."""
    if step_num == 1:
        return """
        <div class="vo-onb-visual-card">
            <span class="vo-onb-visual-tag">Admission Workspace Navigation</span>
            <div class="vo-onb-wire-grid">
                <div class="vo-onb-wire-side">
                    <div style="font-size:0.63rem;font-weight:800;color:#6EE7B7;">SIDEBAR</div>
                    <div class="vo-onb-wire-nav is-lit">Admission Workspace</div>
                    <div class="vo-onb-wire-nav">Preferences</div>
                </div>
                <div class="vo-onb-mini-panel" style="display:flex;flex-direction:column;justify-content:center;gap:0.45rem;">
                    <div style="font-size:0.72rem;font-weight:700;color:#E0F2FE;">Focused Clinical Flow</div>
                    <div class="vo-onb-flow-row">
                        <span class="vo-onb-flow-pill">Intake</span><span>&rarr;</span>
                        <span class="vo-onb-flow-pill">Bed Matrix</span><span>&rarr;</span>
                        <span class="vo-onb-flow-pill">Discharge</span>
                    </div>
                </div>
            </div>
        </div>
        """
    if step_num == 2:
        return """
        <div class="vo-onb-visual-card">
            <span class="vo-onb-visual-tag">Clinical Intake Workflow</span>
            <div class="vo-onb-mini-panel">
                <div style="font-size:0.72rem;font-weight:700;color:#E0F2FE;margin-bottom:0.35rem;">Patient Registration &amp; Triage</div>
                <div class="vo-onb-bar-track"><div class="vo-onb-bar-fill" style="width:80%;background:#38BDF8;"></div></div>
                <div class="vo-onb-bar-track" style="margin-top:0.35rem;"><div class="vo-onb-bar-fill" style="width:65%;background:#10B981;"></div></div>
            </div>
        </div>
        """
    if step_num == 3:
        return """
        <div class="vo-onb-visual-card">
            <span class="vo-onb-visual-tag">Live Bed Availability Matrix</span>
            <div style="display:grid;grid-template-columns:repeat(3,1fr);gap:0.4rem;">
                <div class="vo-onb-mini-panel" style="text-align:center;"><div style="font-size:0.65rem;font-weight:700;color:#6EE7B7;">General</div></div>
                <div class="vo-onb-mini-panel" style="text-align:center;"><div style="font-size:0.65rem;font-weight:700;color:#93C5FD;">ICU</div></div>
                <div class="vo-onb-mini-panel" style="text-align:center;"><div style="font-size:0.65rem;font-weight:700;color:#FDE68A;">Emergency</div></div>
            </div>
        </div>
        """
    if step_num == 4:
        return """
        <div class="vo-onb-visual-card">
            <span class="vo-onb-visual-tag">Inpatient Roster &amp; Discharge</span>
            <div class="vo-onb-mini-panel">
                <div class="vo-onb-flow-row">
                    <span class="vo-onb-flow-pill">Active Roster</span><span>&rarr;</span>
                    <span class="vo-onb-flow-pill" style="background:rgba(16,185,129,0.28);">Discharge</span><span>&rarr;</span>
                    <span class="vo-onb-flow-pill">Bed Released</span>
                </div>
            </div>
        </div>
        """
    return """
    <div class="vo-onb-visual-card">
        <span class="vo-onb-visual-tag">Preferences &amp; Guided Help</span>
        <div class="vo-onb-mini-panel">
            <div style="font-size:0.70rem;font-weight:700;color:#E0F2FE;">Officer Preferences</div>
            <div style="font-size:0.64rem;color:#93C5FD;margin-top:0.2rem;">English &bull; తెలుగు &bull; हिन्दी &bull; Telemetry Refresh</div>
        </div>
    </div>
    """


_CAROUSEL_JS_PATH = Path(__file__).resolve().parent.parent / "static" / "js" / "onboarding_carousel.js"


@lru_cache(maxsize=1)
def _load_carousel_js() -> str:
    """Load the onboarding horizontal carousel controller script."""
    try:
        return _CAROUSEL_JS_PATH.read_text(encoding="utf-8")
    except OSError:
        return ""


def _build_step_panel_html(
    step_idx: int,
    step_data: Dict[str, Any],
    is_officer: bool,
    total_steps: int,
    is_current: bool,
) -> str:
    """Build one complete onboarding step panel inside the horizontal viewport."""
    title = t(step_data["title_key"])
    desc = t(step_data["desc_key"])
    modules_raw = t(step_data["modules_key"]) if step_data.get("modules_key") else ""
    module_chips = "".join(
        f"<span class='vo-onb-mod-chip'>{html.escape(m.strip())}</span>"
        for m in modules_raw.split("•")
        if m.strip()
    )
    modules_block = f"<div class='vo-onb-modules'>{module_chips}</div>" if module_chips else ""

    done_banner = ""
    if step_idx == total_steps:
        done_msg = html.escape(t("onb_step5_done"))
        done_banner = (
            f"<div class='vo-onb-done-banner'>"
            f"  <span class='vo-onb-done-check' aria-hidden='true'>&#10003;</span>"
            f"  <span>{done_msg}</span>"
            f"  <span class='vo-onb-sparkle' style='right:14px;top:6px;' aria-hidden='true'>&#10022;</span>"
            f"  <span class='vo-onb-sparkle' style='right:30px;bottom:5px;animation-delay:0.6s;' aria-hidden='true'>&#10022;</span>"
            f"</div>"
        )

    visual_html = (
        _build_officer_illustration(step_idx)
        if is_officer
        else _build_admin_illustration(step_idx)
    )
    panel_cls = "is-current" if is_current else "is-hidden"

    return (
        f"<div class='vo-onb-panel {panel_cls}' data-onb-step='{step_idx}'>"
        f"  <div class='vo-onb-stage' role='region' aria-label='{html.escape(title)}'>"
        f"    <div class='vo-onb-copy-card' data-morph-id='copy-card'>"
        f"      <div><span class='vo-onb-icon-orb' data-morph-id='icon-orb' aria-hidden='true'>{step_data['icon']}</span></div>"
        f"      <h3 class='vo-onb-title' data-morph-id='title'>{html.escape(title)}</h3>"
        f"      {modules_block}"
        f"      <p class='vo-onb-desc'>{html.escape(desc)}</p>"
        f"      {done_banner}"
        f"    </div>"
        f"    {visual_html}"
        f"  </div>"
        f"</div>"
    )


@st.dialog("VitalOptima", width="large")
def _show_onboarding_dialog(username: str, role: str = "ADMIN") -> None:
    steps = get_onboarding_steps_for_role(role)
    total_steps = len(steps)
    step_num = int(st.session_state.get("_onboarding_step", 1))
    step_num = max(1, min(total_steps, step_num))

    progress_label = t("onb_progress", current=step_num, total=total_steps)
    progress_tpl = t("onb_progress", current="__CUR__", total=total_steps)
    pct_width = round((step_num / total_steps) * 100)
    logo_html = get_brand_logo_html(size_px=30, css_class="vo-onb-logo")
    is_officer = str(role or "").strip().upper() == "ADMISSION_OFFICER"

    # 5-Step Progress Indicator (Completed checkmarks, Active highlight, Upcoming muted)
    stepper_html = []
    panels_html = []
    for idx, s in enumerate(steps, start=1):
        s_title = html.escape(t(s["title_key"]))
        if idx < step_num:
            node_cls = "is-done"
            badge_txt = "&#10003;"
        elif idx == step_num:
            node_cls = "is-active"
            badge_txt = str(idx)
        else:
            node_cls = ""
            badge_txt = str(idx)
        stepper_html.append(
            f"<div class='vo-onb-step-node {node_cls}' data-step='{idx}' title='{s_title}'>"
            f"  <span class='vo-onb-step-badge'>{badge_txt}</span>"
            f"  <span class='vo-onb-step-lbl'>{s_title}</span>"
            f"</div>"
        )
        panels_html.append(
            _build_step_panel_html(
                step_idx=idx,
                step_data=s,
                is_officer=is_officer,
                total_steps=total_steps,
                is_current=(idx == step_num),
            )
        )

    st.html(
        f"<div class='vo-onb-root' data-onb-step='{step_num}' data-transition='morph'>"
        f"  <div class='vo-onb-ambient-bg' aria-hidden='true'></div>"
        f"  <div class='vo-onb-header' role='status' aria-live='polite'>"
        f"    <div class='vo-onb-brand'>"
        f"      {logo_html}"
        f"      <div>"
        f"        <div class='vo-onb-brand-text'>{html.escape(t('onb_dialog_title'))}</div>"
        f"        <div class='vo-onb-brand-sub'>Hospital Operations Intelligence &amp; Resource Optimization</div>"
        f"      </div>"
        f"    </div>"
        f"    <span class='vo-onb-step-pill'>{html.escape(progress_label)}</span>"
        f"  </div>"
        f"  <div class='vo-onb-prog-track' role='progressbar' aria-valuenow='{step_num}' aria-valuemin='1' aria-valuemax='{total_steps}'>"
        f"    <div class='vo-onb-prog-fill' style='width:{pct_width}%;'></div>"
        f"  </div>"
        f"  <div class='vo-onb-stepper'>{''.join(stepper_html)}</div>"
        f"  <div class='vo-onb-viewport'"
        f"       data-transition='morph'"
        f"       data-onb-total='{total_steps}'"
        f"       data-onb-initial='{step_num}'"
        f"       data-onb-progress-tpl='{html.escape(progress_tpl)}'"
        f"       data-onb-next-label='{html.escape(t('onb_next_btn'))}'"
        f"       data-onb-prev-label='{html.escape(t('onb_prev_btn'))}'"
        f"       data-onb-finish-label='{html.escape(t('onb_finish_btn'))}'>"
        f"    {''.join(panels_html)}"
        f"  </div>"
        f"</div>"
    )

    # Bottom Navigation Controls: Left (Previous), Center (Skip Tour + Step X of 5), Right (Next / Finish)
    c_prev, c_skip, c_next = st.columns([1.05, 1.3, 1.15], gap="small", vertical_alignment="bottom")
    with c_prev:
        if step_num > 1:
            if st.button(t("onb_prev_btn"), key="onb_btn_prev", width="stretch", type="secondary"):
                st.session_state["_onboarding_dir"] = "prev"
                st.session_state["_onboarding_step"] = step_num - 1
                st.rerun()
        else:
            st.html(
                f"<button type='button' class='vo-onb-js-prev is-disabled' disabled aria-disabled='true'>"
                f"{html.escape(t('onb_prev_btn'))}</button>"
            )

    with c_skip:
        st.html(f"<div class='vo-onb-center-prog vo-onb-footer-counter'>{html.escape(progress_label)}</div>")
        if st.button(t("onb_skip_btn"), key="onb_btn_skip", width="stretch", type="secondary"):
            mark_onboarding_status(username, "skipped")
            st.rerun()

    with c_next:
        if step_num < total_steps:
            if st.button(t("onb_next_btn"), key="onb_btn_next", width="stretch", type="primary"):
                st.session_state["_onboarding_dir"] = "next"
                st.session_state["_onboarding_step"] = step_num + 1
                st.rerun()
        else:
            if st.button(t("onb_finish_btn"), key="onb_btn_finish", width="stretch", type="primary"):
                mark_onboarding_status(username, "completed")
                st.toast(t("onb_completed_toast"))
                st.rerun()

    if st.button("Complete Tour", key="_onb_btn_commit_finish"):
        mark_onboarding_status(username, "completed")
        st.toast(t("onb_completed_toast"))
        st.rerun()

    carousel_js = _load_carousel_js()
    if carousel_js:
        components.html(f"<script>{carousel_js}</script>", height=0)


def render_onboarding_if_needed(current_user: Dict[str, Any]) -> None:
    """Opens the guided onboarding dialog once for authenticated first-run users."""
    if not current_user or not current_user.get("username"):
        return
    if st.session_state.get("vo_notif_dialog_open", False):
        return
    if should_show_onboarding(current_user):
        _show_onboarding_dialog(
            str(current_user["username"]),
            role=str(current_user.get("role") or "ADMIN"),
        )
