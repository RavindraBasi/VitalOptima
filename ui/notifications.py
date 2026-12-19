"""
VitalOptima Notification Center & Priority-Sorted Alert Dialog
Provides priority-sorted operational alerts and detailed Review All drilldowns.
"""
from __future__ import annotations

import html
import logging
import streamlit as st

from localization import t

logger = logging.getLogger(__name__)


def _esc(value: object) -> str:
    return html.escape("" if value is None else str(value), quote=True)


_ALERT_SEVERITY_RANK = {
    "critical": 0,
    "high": 1,
    "medium": 2,
    "low": 3,
}

_ALERT_DETAILS_BY_TITLE = {
    "icu capacity constraint": (
        "Critical care units (MICU/SICU) are operating close to maximum licensed capacity, leaving a narrow surge buffer for acute arrivals or post-operative ICU transfers.",
        "Review step-down candidates for transfer to General/Telemetry wards and prepare surge overflow beds in Resource Management.",
    ),
    "n95 respirator low stock trigger": (
        "Central supply telemetry indicates N95 Respirator stock has dropped to or below its reorder threshold, creating a supply-chain risk for isolation and airborne precautions.",
        "Initiate expedited purchase order replenishment and verify central PPE buffer allocations in Inventory Forecasting.",
    ),
    "ed staff shortage": (
        "Emergency Department triage currently has fewer registered nurses on duty than required for peak acuity coverage, increasing triage wait and boarding times.",
        "Reallocate float pool nurses from low-acuity units to ED Triage for the current shift window via Optimization.",
    ),
    "general bed shortage": (
        "Multiple inpatient Medical/Surgical beds are temporarily offline due to EVS terminal cleaning or engineering maintenance, reducing net admit-ready capacity.",
        "Prioritize EVS turnaround on pending discharges and track offline holds in Live Bed Management.",
    ),
    "pediatric ward occupancy high": (
        "Pediatric inpatient bed utilization has reached 80% saturation, limiting buffer capacity for unexpected pediatric emergency admissions.",
        "Monitor pediatric discharge readiness and pre-clear adjacent flex beds if admissions continue rising.",
    ),
    "operating theater turnover backlog": (
        "PACU step-down delays are slowing operating room turnover between scheduled procedures, causing ~25-minute block start delays.",
        "Coordinate PACU-to-ward bed handoffs to restore on-time surgical suite turnover.",
    ),
}


def get_sorted_hospital_alerts() -> list[dict]:
    """Return all hospital operational alerts sorted from highest to lowest priority."""
    alerts: list[dict] = []
    try:
        from services.dashboard_summarizer import DashboardSummarizerService

        metrics = DashboardSummarizerService().gather_dashboard_metrics()
        alerts.extend(metrics.get("alerts", []) or [])
    except Exception as exc:
        logger.warning("Falling back to baseline alerts in notification center: %s", exc)
        alerts = [
            {
                "title": "ICU capacity constraint",
                "severity": "High",
                "department": "Critical Care Units (MICU/SICU)",
                "metric": "85% utilization",
                "desc": "ICU beds operating near critical ceiling.",
            },
            {
                "title": "N95 Respirator low stock trigger",
                "severity": "High",
                "department": "Central Medical Supply & PPE Inventory",
                "metric": "Reorder threshold",
                "desc": "Closing stock reached reorder threshold.",
            },
            {
                "title": "ED staff shortage",
                "severity": "Medium",
                "department": "Emergency Department (ED Triage)",
                "metric": "5 available RNs vs 8 required",
                "desc": "Triage nurse deficit during peak volume.",
            },
            {
                "title": "General bed shortage",
                "severity": "Medium",
                "department": "Inpatient Medical/Surgical Wards",
                "metric": "Offline beds",
                "desc": "Inpatient beds temporarily offline for cleaning & maintenance.",
            },
        ]

    supplemental_alerts = [
        {
            "title": "Pediatric ward occupancy high",
            "severity": "Medium",
            "department": "Pediatrics",
            "metric": "80% saturation",
            "desc": "Pediatric inpatient census reached 24/30 beds (80% saturation).",
        },
        {
            "title": "Operating Theater turnover backlog",
            "severity": "Low",
            "department": "Operating Suites",
            "metric": "+25 min delay",
            "desc": "PACU step-down delay delaying surgical block start times by 25 mins.",
        },
    ]
    existing_titles = {str(a.get("title", "")).strip().lower() for a in alerts}
    for extra in supplemental_alerts:
        if extra["title"].strip().lower() not in existing_titles:
            alerts.append(extra)

    return sorted(
        alerts,
        key=lambda a: (
            _ALERT_SEVERITY_RANK.get(str(a.get("severity", "")).strip().lower(), 4),
            str(a.get("title", "")).lower(),
        ),
    )


def _severity_palette(sev_raw: str) -> tuple[str, str, str, str]:
    sev_lower = sev_raw.strip().lower()
    if sev_lower in ("critical", "high"):
        return "#FEE2E2", "#DC2626", "#FECACA", "#EF4444"
    if sev_lower == "medium":
        return "#FEF3C7", "#D97706", "#FDE68A", "#F59E0B"
    return "#EFF6FF", "#2563EB", "#BFDBFE", "#3B82F6"


def _close_notifications_dialog() -> None:
    st.session_state["vo_notif_dialog_open"] = False
    st.session_state["vo_notif_review_all"] = False


@st.dialog("Notifications", width="large", on_dismiss=_close_notifications_dialog)
def show_notifications_dialog() -> None:
    """Render all operational alerts sorted by priority, with detailed Review All view."""
    sorted_alerts = get_sorted_hospital_alerts()
    total_alerts = len(sorted_alerts)
    high_priority_count = sum(
        1 for a in sorted_alerts if str(a.get("severity", "")).strip().lower() in ("critical", "high")
    )
    review_all = bool(st.session_state.get("vo_notif_review_all", False))

    if not review_all:
        alert_items_html = []
        for alert in sorted_alerts:
            sev_raw = str(alert.get("severity", "Info")).strip()
            sev_bg, sev_fg, sev_border, _ = _severity_palette(sev_raw)
            meta_parts = [p for p in (alert.get("department"), alert.get("metric")) if p]
            meta_text = " · ".join(_esc(p) for p in meta_parts)

            alert_items_html.append(f"""
            <div style="background:#FFFFFF; border:1px solid #E2E8F0; border-radius:10px; padding:0.7rem 0.9rem;">
                <div style="display:flex; justify-content:space-between; align-items:center; gap:0.5rem; margin-bottom:0.2rem;">
                    <span style="font-weight:700; font-size:0.84rem; color:#0F172A;">{_esc(alert.get('title', 'Alert'))}</span>
                    <span style="background:{sev_bg}; color:{sev_fg}; border:1px solid {sev_border}; font-size:0.68rem; font-weight:700; padding:0.1rem 0.5rem; border-radius:999px; white-space:nowrap;">{_esc(sev_raw.upper())}</span>
                </div>
                {f'<div style="font-size:0.73rem; color:#475569; font-weight:600; margin-bottom:0.15rem;">{meta_text}</div>' if meta_text else ''}
                <div style="font-size:0.77rem; color:#64748B; line-height:1.4;">{_esc(alert.get('desc', ''))}</div>
            </div>
            """)

        st.html(f"""
        <div>
            <div style="display:flex; justify-content:space-between; align-items:center; padding-bottom:0.6rem; margin-bottom:0.7rem; border-bottom:1px solid #E2E8F0;">
                <span style="font-weight:700; font-size:0.9rem; color:#0F172A;">{_esc(t("notif_queue_hdr"))} ({total_alerts})</span>
                <span style="background:#FEE2E2; color:#DC2626; font-size:0.72rem; font-weight:700; padding:0.16rem 0.55rem; border-radius:999px;">{high_priority_count} High Priority</span>
            </div>
            <div style="display:flex; flex-direction:column; gap:0.5rem; max-height:360px; overflow-y:auto;">
                {''.join(alert_items_html) if alert_items_html else '<div style="padding:0.5rem; font-size:0.82rem; color:#64748B;">No active alerts.</div>'}
            </div>
        </div>
        """)

        c_rev, c_close = st.columns([3, 1], gap="small")
        with c_rev:
            if st.button(t("notif_review_btn"), key="btn_review_all_alerts", type="primary", width="stretch"):
                st.session_state["vo_notif_review_all"] = True
                st.rerun()
        with c_close:
            if st.button(t("close_btn"), key="btn_notif_close", width="stretch"):
                _close_notifications_dialog()
                st.rerun()
        return

    hdr_l, hdr_r = st.columns([4, 1], vertical_alignment="center")
    with hdr_l:
        st.html(f"""
        <div style="display:flex; align-items:center; gap:0.6rem; flex-wrap:wrap;">
            <span style="font-weight:800; font-size:0.95rem; color:#0F172A;">{_esc(t("notif_detail_hdr"))} ({total_alerts})</span>
            <span style="background:#FEE2E2; color:#DC2626; font-size:0.7rem; font-weight:700; padding:0.14rem 0.5rem; border-radius:999px;">{high_priority_count} High Priority</span>
        </div>
        """)
    with hdr_r:
        if st.button("← Back", key="btn_notif_back", width="stretch"):
            st.session_state["vo_notif_review_all"] = False
            st.rerun()

    detailed_cards = []
    for idx, alert in enumerate(sorted_alerts, start=1):
        title_str = str(alert.get("title", "Alert"))
        sev_raw = str(alert.get("severity", "Info")).strip()
        sev_bg, sev_fg, sev_border, accent = _severity_palette(sev_raw)
        default_detail, default_action = _ALERT_DETAILS_BY_TITLE.get(
            title_str.strip().lower(),
            (
                str(alert.get("desc", "Active operational constraint detected in hospital telemetry.")),
                "Inspect live department metrics and adjust allocations accordingly.",
            ),
        )
        dept_str = _esc(alert.get("department", "Hospital Operations"))
        metric_str = _esc(alert.get("metric", "Live Telemetry"))
        desc_str = _esc(alert.get("desc", ""))

        detailed_cards.append(f"""
        <div style="background:#FFFFFF; border:1px solid #E2E8F0; border-left:4px solid {accent}; border-radius:10px; padding:0.85rem 1rem;">
            <div style="display:flex; justify-content:space-between; align-items:center; gap:0.5rem; margin-bottom:0.35rem;">
                <span style="font-weight:800; font-size:0.88rem; color:#0F172A;">#{idx} · {_esc(title_str)}</span>
                <span style="background:{sev_bg}; color:{sev_fg}; border:1px solid {sev_border}; font-size:0.68rem; font-weight:700; padding:0.12rem 0.52rem; border-radius:999px; white-space:nowrap;">{_esc(sev_raw.upper())} PRIORITY</span>
            </div>
            <div style="font-size:0.74rem; color:#475569; font-weight:600; margin-bottom:0.4rem;">
                <b>Department:</b> {dept_str} &nbsp;|&nbsp; <b>Telemetry:</b> {metric_str}
            </div>
            <div style="font-size:0.8rem; color:#1E293B; line-height:1.45; margin-bottom:0.35rem;">
                <b>Issue Details:</b> {desc_str} {_esc(default_detail)}
            </div>
            <div style="font-size:0.77rem; color:#0F172A; background:#F8FAFC; border:1px solid #E2E8F0; border-radius:7px; padding:0.45rem 0.65rem; line-height:1.4;">
                <b>Recommended Action:</b> {_esc(default_action)}
            </div>
        </div>
        """)

    st.html(f"""
    <div style="display:flex; flex-direction:column; gap:0.65rem; max-height:430px; overflow-y:auto; padding-right:2px;">
        {''.join(detailed_cards)}
    </div>
    """)

    act1, act2, act3 = st.columns([2, 2, 1], gap="small")
    with act1:
        if st.button(t("open_res_mgmt_btn"), key="btn_notif_goto_res", type="primary", width="stretch"):
            _close_notifications_dialog()
            st.session_state["current_page"] = "Resource Management"
            st.rerun()
    with act2:
        if st.button(t("search_alerts_btn"), key="btn_notif_goto_db", width="stretch"):
            _close_notifications_dialog()
            st.session_state["current_page"] = "Historical Data & Records"
            st.session_state["last_nlp_query"] = "List all active high severity hospital alerts"
            st.rerun()
    with act3:
        if st.button(t("close_btn"), key="btn_notif_detail_close", width="stretch"):
            _close_notifications_dialog()
            st.rerun()
