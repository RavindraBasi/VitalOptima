"""
VitalOptima Visual Alert Center UI Component (R5.2 Stage 1)

Renders:
- Severity-coded visual badges (CRITICAL / WARNING / INFORMATION / SUCCESS)
  never relying on color alone (explicit icon + severity label).
- Compact Critical Alert Banner for unread critical issues.
- Interactive Alert Center dialog with Active Alerts and Alert History tabs,
  mark read/unread, dismiss, and severity/category filters.
"""
from __future__ import annotations

from typing import Optional

import streamlit as st

from localization import t
from services.alert_classifier import (
    SEVERITY_CRITICAL,
    SEVERITY_INFO,
    SEVERITY_SUCCESS,
    SEVERITY_WARNING,
)
from services.alert_manager import AlertManager, localize_alert

SEVERITY_STYLE = {
    SEVERITY_CRITICAL: {
        "icon": "🚨",
        "bg": "#FEF2F2",
        "border": "#DC2626",
        "badge_bg": "#FEE2E2",
        "badge_fg": "#991B1B",
    },
    SEVERITY_WARNING: {
        "icon": "⚠️",
        "bg": "#FFFBEB",
        "border": "#D97706",
        "badge_bg": "#FEF3C7",
        "badge_fg": "#92400E",
    },
    SEVERITY_INFO: {
        "icon": "ℹ️",
        "bg": "#EFF6FF",
        "border": "#2563EB",
        "badge_bg": "#DBEAFE",
        "badge_fg": "#1E40AF",
    },
    SEVERITY_SUCCESS: {
        "icon": "✅",
        "bg": "#ECFDF5",
        "border": "#059669",
        "badge_bg": "#D1FAE5",
        "badge_fg": "#065F46",
    },
}


def _get_session_test_alerts() -> list:
    items = st.session_state.get("_vo_test_alerts") or []
    return [a for a in items if not a.get("is_dismissed") and not a.get("is_resolved")]


def _dismiss_session_test_alert(alert_id: str) -> None:
    for a in st.session_state.get("_vo_test_alerts") or []:
        if str(a.get("alert_id")) == str(alert_id):
            a["is_dismissed"] = 1


def _mark_session_test_alert_read(alert_id: str, is_read: bool = True) -> None:
    for a in st.session_state.get("_vo_test_alerts") or []:
        if str(a.get("alert_id")) == str(alert_id):
            a["is_read"] = 1 if is_read else 0


@st.dialog("🔔 VitalOptima Alert Center", width="large")
def show_alert_center_dialog(user_role: Optional[str] = None) -> None:
    """Interactive Visual Alert Center with Active Alerts and Alert History."""
    mgr = AlertManager()
    db_active = mgr.get_active_alerts(user_role=user_role, limit=100)
    active = _get_session_test_alerts() + db_active
    history = mgr.get_alert_history(user_role=user_role, limit=150)

    hdr_c1, hdr_c2 = st.columns([3, 1.3])
    with hdr_c1:
        st.markdown(f"#### {t('alert_center_title')}")
    with hdr_c2:
        if active and st.button(t("alert_mark_all_read"), key="ac_mark_all_read", width="stretch"):
            mgr.mark_all_read(user_role=user_role)
            st.rerun()

    tab_active, tab_history = st.tabs([
        t("alert_tab_active", count=len(active)),
        t("alert_tab_history", count=len(history)),
    ])

    with tab_active:
        if not active:
            st.info(t("alert_no_active"))
        else:
            for item in active:
                sev = str(item.get("severity", SEVERITY_INFO)).upper()
                sty = SEVERITY_STYLE.get(sev, SEVERITY_STYLE[SEVERITY_INFO])
                title, desc, sev_lbl, cat_lbl = localize_alert(item)
                read_badge = t("alert_read_badge") if item.get("is_read") else t("alert_unread_badge")
                read_bg = "#E2E8F0" if item.get("is_read") else "#1E60F2"
                read_fg = "#475569" if item.get("is_read") else "#FFFFFF"

                st.html(f"""
                <div role="region" aria-label="{sev_lbl}: {title}" style="background:{sty['bg']}; border:1px solid {sty['border']}40; border-left:5px solid {sty['border']}; border-radius:10px; padding:0.75rem 0.95rem; margin-bottom:0.4rem;">
                    <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:0.4rem; margin-bottom:0.25rem;">
                        <div style="display:flex; align-items:center; gap:0.45rem; font-weight:700; color:#0F172A; font-size:0.9rem;">
                            <span>{sty['icon']}</span>
                            <span>{title}</span>
                        </div>
                        <div style="display:flex; align-items:center; gap:0.35rem;">
                            <span style="background:{sty['badge_bg']}; color:{sty['badge_fg']}; font-size:0.68rem; font-weight:800; padding:0.12rem 0.5rem; border-radius:999px;">{sty['icon']} {sev_lbl}</span>
                            <span style="background:{read_bg}; color:{read_fg}; font-size:0.65rem; font-weight:700; padding:0.12rem 0.45rem; border-radius:999px;">{read_badge}</span>
                        </div>
                    </div>
                    <div style="font-size:0.82rem; color:#334155; margin-bottom:0.25rem;">{desc}</div>
                    <div style="font-size:0.72rem; color:#64748B;">
                        <b>{cat_lbl}</b> • {t('alert_source_lbl')}: {item.get('source_module', '')} • {item.get('timestamp', '')}
                    </div>
                </div>
                """)
                b1, b2, _ = st.columns([1.2, 1.2, 3.6])
                with b1:
                    if not item.get("is_read"):
                        if st.button(t("alert_mark_read"), key=f"ac_read_{item['alert_id']}", width="stretch"):
                            if item.get("is_test"):
                                _mark_session_test_alert_read(item["alert_id"], True)
                            else:
                                mgr.mark_read(item["alert_id"], True)
                            st.rerun()
                with b2:
                    if st.button(t("alert_dismiss"), key=f"ac_dis_{item['alert_id']}", width="stretch"):
                        if item.get("is_test"):
                            _dismiss_session_test_alert(item["alert_id"])
                        else:
                            mgr.dismiss(item["alert_id"])
                        st.rerun()

    with tab_history:
        if not history:
            st.info(t("alert_no_history"))
        else:
            f1, f2 = st.columns(2)
            with f1:
                sev_opts = ["ALL", SEVERITY_CRITICAL, SEVERITY_WARNING, SEVERITY_INFO, SEVERITY_SUCCESS]
                sel_sev = st.selectbox(
                    t("alert_filter_sev"),
                    sev_opts,
                    format_func=lambda v: t("alert_filter_all") if v == "ALL" else t(f"alert_sev_{v.lower()}"),
                    key="ac_hist_sev",
                )
            with f2:
                cats = ["ALL"] + sorted({str(h.get("category", "")).upper() for h in history if h.get("category")})
                sel_cat = st.selectbox(
                    t("alert_filter_cat"),
                    cats,
                    format_func=lambda v: t("alert_filter_all") if v == "ALL" else v,
                    key="ac_hist_cat",
                )

            filtered = [
                h for h in history
                if (sel_sev == "ALL" or str(h.get("severity", "")).upper() == sel_sev)
                and (sel_cat == "ALL" or str(h.get("category", "")).upper() == sel_cat)
            ]
            for item in filtered:
                sev = str(item.get("severity", SEVERITY_INFO)).upper()
                sty = SEVERITY_STYLE.get(sev, SEVERITY_STYLE[SEVERITY_INFO])
                title, desc, sev_lbl, cat_lbl = localize_alert(item)
                state_lbl = (
                    t("alert_resolved_badge")
                    if item.get("is_resolved")
                    else (t("alert_dismissed_badge") if item.get("is_dismissed") else t("alert_read_badge"))
                )
                st.html(f"""
                <div role="article" aria-label="{sev_lbl}: {title} ({state_lbl})" style="background:#FFFFFF; border:1px solid #E2E8F0; border-left:4px solid {sty['border']}; border-radius:8px; padding:0.55rem 0.8rem; margin-bottom:0.4rem;">
                    <div style="display:flex; justify-content:space-between; align-items:center; gap:0.4rem;">
                        <span style="font-weight:700; font-size:0.82rem; color:#0F172A;">{sty['icon']} {title}</span>
                        <span style="font-size:0.66rem; font-weight:700; color:{sty['badge_fg']}; background:{sty['badge_bg']}; padding:0.1rem 0.45rem; border-radius:999px;">{sev_lbl} · {state_lbl}</span>
                    </div>
                    <div style="font-size:0.76rem; color:#475569; margin-top:0.15rem;">{desc}</div>
                    <div style="font-size:0.68rem; color:#475569; margin-top:0.15rem;">{cat_lbl} • {item.get('source_module', '')} • {item.get('timestamp', '')}</div>
                </div>
                """)


def render_critical_alert_banner(user_role: Optional[str] = None) -> None:
    """
    Renders a compact, non-obstructive banner for unread CRITICAL alerts
    and a quick button to open the centralized Alert Center.
    """
    mgr = AlertManager()
    db_active = mgr.get_active_alerts(user_role=user_role, limit=50)
    active = _get_session_test_alerts() + db_active
    unread_crit = [a for a in active if a.get("severity") == SEVERITY_CRITICAL and not a.get("is_read")]
    unread_total = sum(1 for a in active if not a.get("is_read"))

    if unread_crit:
        top = unread_crit[0]
        sty = SEVERITY_STYLE[SEVERITY_CRITICAL]
        title, desc, sev_lbl, _ = localize_alert(top)
        c1, c2 = st.columns([4.8, 1.3], vertical_alignment="center")
        with c1:
            st.html(f"""
            <div role="alert" aria-live="assertive" style="background:{sty['bg']}; border:1.5px solid {sty['border']}; border-radius:10px; padding:0.55rem 0.9rem; display:flex; align-items:center; justify-content:space-between; gap:0.75rem;">
                <div style="display:flex; align-items:center; gap:0.55rem; flex-wrap:wrap;">
                    <span style="background:{sty['border']}; color:#FFFFFF; font-size:0.68rem; font-weight:800; padding:0.15rem 0.5rem; border-radius:6px;">{sty['icon']} {sev_lbl}</span>
                    <span style="font-weight:700; color:#0F172A; font-size:0.86rem;">{title}</span>
                    <span style="color:#475569; font-size:0.8rem;">— {desc}</span>
                </div>
            </div>
            """)
        with c2:
            if st.button(t("alert_center_btn", unread=unread_total), key="btn_open_alert_center_banner", type="primary", width="stretch"):
                show_alert_center_dialog(user_role=user_role)
    else:
        _, c_btn = st.columns([4.8, 1.3])
        with c_btn:
            if st.button(t("alert_center_btn", unread=unread_total), key="btn_open_alert_center_quiet", width="stretch"):
                show_alert_center_dialog(user_role=user_role)

    from ui.alert_audio_panel import render_audio_status_strip
    render_audio_status_strip()
