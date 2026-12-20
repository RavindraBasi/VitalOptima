"""
VitalOptima Sidebar & Top Navigation Bar CSS Module.
Encapsulates sidebar navigation SVG icons, glass pills, bottom-right settings trigger,
and top navigation bar styling for modular composition into `ui/styles.py`.
"""
from urllib.parse import quote


_SIDEBAR_ICON_PATHS = {
    "nav_btn_dashboard": (
        '<rect x="3" y="3" width="7" height="7" rx="1.5"/>'
        '<rect x="14" y="3" width="7" height="7" rx="1.5"/>'
        '<rect x="3" y="14" width="7" height="7" rx="1.5"/>'
        '<rect x="14" y="14" width="7" height="7" rx="1.5"/>'
    ),
    "nav_btn_ai_insights": (
        '<path d="M12 3l1.9 4.6L18.5 9.5l-4.6 1.9L12 16l-1.9-4.6L5.5 9.5l4.6-1.9L12 3z"/>'
        '<path d="M19 15l.9 2.1L22 18l-2.1.9L19 21l-.9-2.1L16 18l2.1-.9L19 15z"/>'
    ),
    "nav_btn_resources": (
        '<path d="M3 7v11"/><path d="M21 18v-5a2 2 0 0 0-2-2H3"/>'
        '<path d="M3 14h18"/><circle cx="7.5" cy="10.5" r="2"/>'
    ),
    "nav_btn_forecast": (
        '<polyline points="22 7 13.5 15.5 8.5 10.5 2 17"/>'
        '<polyline points="16 7 22 7 22 13"/>'
    ),
    "nav_btn_optimization": (
        '<line x1="4" y1="21" x2="4" y2="14"/><line x1="4" y1="10" x2="4" y2="3"/>'
        '<line x1="12" y1="21" x2="12" y2="12"/><line x1="12" y1="8" x2="12" y2="3"/>'
        '<line x1="20" y1="21" x2="20" y2="16"/><line x1="20" y1="12" x2="20" y2="3"/>'
        '<line x1="2" y1="14" x2="6" y2="14"/><line x1="10" y1="8" x2="14" y2="8"/>'
        '<line x1="18" y1="16" x2="22" y2="16"/>'
    ),
    "nav_btn_simulator": (
        '<polyline points="22 12 18 12 15 21 9 3 6 12 2 12"/>'
    ),
    "nav_btn_decisions": (
        '<rect x="5" y="3" width="14" height="18" rx="2"/>'
        '<line x1="9" y1="8" x2="15" y2="8"/>'
        '<line x1="9" y1="12" x2="15" y2="12"/>'
        '<line x1="9" y1="16" x2="13" y2="16"/>'
    ),
    "nav_btn_inventory": (
        '<path d="M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z"/>'
        '<polyline points="3.27 6.96 12 12.01 20.73 6.96"/>'
        '<line x1="12" y1="22.08" x2="12" y2="12"/>'
    ),
    "nav_btn_records": (
        '<ellipse cx="12" cy="5" rx="9" ry="3"/>'
        '<path d="M21 12c0 1.66-4 3-9 3s-9-1.34-9-3"/>'
        '<path d="M3 5v14c0 1.66 4 3 9 3s9-1.34 9-3V5"/>'
    ),
    "nav_btn_live_alert_demo": (
        '<path d="M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9"/>'
        '<path d="M13.73 21a2 2 0 0 1-3.46 0"/>'
    ),
    "nav_btn_admission": (
        '<path d="M16 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"/>'
        '<circle cx="8.5" cy="7" r="4"/>'
        '<line x1="20" y1="8" x2="20" y2="14"/>'
        '<line x1="17" y1="11" x2="23" y2="11"/>'
    ),
    "nav_btn_adm_register": (
        '<path d="M16 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"/>'
        '<circle cx="8.5" cy="7" r="4"/>'
        '<line x1="20" y1="8" x2="20" y2="14"/>'
        '<line x1="17" y1="11" x2="23" y2="11"/>'
    ),
    "nav_btn_adm_roster": (
        '<rect x="5" y="3" width="14" height="18" rx="2"/>'
        '<line x1="9" y1="8" x2="15" y2="8"/>'
        '<line x1="9" y1="12" x2="15" y2="12"/>'
        '<line x1="9" y1="16" x2="13" y2="16"/>'
    ),
    "nav_btn_adm_matrix": (
        '<path d="M3 7v11"/><path d="M21 18v-5a2 2 0 0 0-2-2H3"/>'
        '<path d="M3 14h18"/><circle cx="7.5" cy="10.5" r="2"/>'
    ),
}


def _svg_data_uri(inner_svg: str, stroke_hex: str) -> str:
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" '
        f'fill="none" stroke="{stroke_hex}" stroke-width="1.9" stroke-linecap="round" '
        f'stroke-linejoin="round">{inner_svg}</svg>'
    )
    return f'url("data:image/svg+xml,{quote(svg)}")'


def _build_sidebar_icon_css() -> str:
    rules = []
    for btn_key, inner_svg in _SIDEBAR_ICON_PATHS.items():
        inactive_uri = _svg_data_uri(inner_svg, "#94A3B8")
        active_uri = _svg_data_uri(inner_svg, "#60A5FA")
        rules.append(
            f"""
    [data-testid="stSidebar"] div[class*="st-key-{btn_key}"] button::before {{
        background-image: {inactive_uri};
    }}
    [data-testid="stSidebar"] div[class*="st-key-{btn_key}"] button[kind="primary"]::before,
    [data-testid="stSidebar"] div[class*="st-key-{btn_key}"] button[data-testid="baseButton-primary"]::before {{
        background-image: {active_uri};
    }}"""
        )
    return "\n".join(rules)


def get_sidebar_and_topnav_css() -> str:
    """Return CSS rules for the sidebar navigation, settings trigger, and top bell bar."""
    css = """
    /* Streamlit Sidebar custom styling — Deep Navy Slate (#0F172A) + Soft Royal Blue (#2563EB) Glass Pills */
    [data-testid="stSidebar"],
    [data-testid="stSidebar"] > div:first-child {
        background:
            radial-gradient(260px circle at 18% 8%, rgba(37, 99, 235, 0.16), transparent 72%),
            linear-gradient(180deg, #0F172A 0%, #111C33 100%) !important;
        border-right: 1px solid rgba(51, 65, 85, 0.65) !important;
        box-shadow: 6px 0 28px rgba(15, 23, 42, 0.22) !important;
    }

    [data-testid="stSidebar"] [data-testid="stSidebarHeader"] {
        height: auto !important;
        min-height: 0 !important;
        padding: 0.5rem 0.65rem 0.05rem 0.65rem !important;
        margin-bottom: 0 !important;
    }
    [data-testid="stSidebar"] [data-testid="stSidebarHeader"] button,
    [data-testid="stSidebar"] [data-testid="stSidebarCollapseButton"] button {
        opacity: 1 !important;
        visibility: visible !important;
        color: #F8FAFC !important;
        background: rgba(255, 255, 255, 0.10) !important;
        border: 1px solid rgba(148, 163, 184, 0.34) !important;
        border-radius: 10px !important;
        width: 34px !important;
        height: 34px !important;
        display: inline-flex !important;
        align-items: center !important;
        justify-content: center !important;
        box-shadow: 0 2px 8px rgba(2, 6, 23, 0.28) !important;
        transition: all 0.18s ease !important;
    }
    [data-testid="stSidebar"] [data-testid="stSidebarHeader"] button svg,
    [data-testid="stSidebar"] [data-testid="stSidebarHeader"] button span,
    [data-testid="stSidebar"] [data-testid="stSidebarCollapseButton"] button svg,
    [data-testid="stSidebar"] [data-testid="stSidebarCollapseButton"] button span {
        color: #F8FAFC !important;
        fill: currentColor !important;
        opacity: 1 !important;
    }
    [data-testid="stSidebar"] [data-testid="stSidebarHeader"] button:hover,
    [data-testid="stSidebar"] [data-testid="stSidebarCollapseButton"] button:hover {
        color: #FFFFFF !important;
        background: rgba(59, 130, 246, 0.28) !important;
        border-color: rgba(96, 165, 250, 0.65) !important;
    }

    [data-testid="stSidebar"] [data-testid="stSidebarContent"] {
        padding: 0.15rem 0.78rem 1rem 0.78rem !important;
    }

    [data-testid="stSidebar"] [data-testid="stSidebarUserContent"] {
        padding: 0.1rem 0.78rem 1rem 0.78rem !important;
    }

    [data-testid="stSidebar"] [data-testid="stMarkdownContainer"] p,
    [data-testid="stSidebar"] [data-testid="stMarkdownContainer"] span,
    [data-testid="stSidebar"] label span {
        color: #CBD5E1 !important;
    }

    [data-testid="stSidebar"] .brand-title {
        color: #F8FAFC !important;
    }

    [data-testid="stSidebar"] .brand-logo-mark {
        display: inline-flex;
        align-items: center;
        justify-content: center;
        font-size: 1.55rem;
        line-height: 1;
        background: transparent !important;
        border: none !important;
        box-shadow: none !important;
        padding: 0 !important;
    }

    [data-testid="stSidebar"] .brand-optima {
        background: linear-gradient(135deg, #60A5FA 0%, #93C5FD 100%);
        -webkit-background-clip: text;
        -webkit-text-fill-color: transparent;
    }

    [data-testid="stSidebar"] .sidebar-user-card {
        background: rgba(30, 41, 59, 0.72);
        backdrop-filter: blur(16px) saturate(160%);
        -webkit-backdrop-filter: blur(16px) saturate(160%);
        border: 1px solid rgba(148, 163, 184, 0.22);
        border-radius: 13px;
        padding: 0.7rem 0.85rem;
        margin-bottom: 0.85rem;
        box-shadow: 0 6px 18px rgba(2, 6, 23, 0.28), inset 0 1px 0 rgba(255, 255, 255, 0.08);
        transition: transform 0.2s ease, border-color 0.2s ease, box-shadow 0.2s ease;
    }
    [data-testid="stSidebar"] .sidebar-user-card:hover {
        transform: translateY(-1px);
        border-color: rgba(59, 130, 246, 0.45);
        box-shadow: 0 8px 22px rgba(37, 99, 235, 0.18);
    }

    .sidebar-nav-section {
        font-size: 0.66rem;
        font-weight: 700;
        text-transform: uppercase;
        letter-spacing: 0.08em;
        color: #94A3B8;
        padding: 0.1rem 0.35rem 0.25rem 0.35rem;
    }

    /* Sidebar Glass Navigation Menu Buttons Container */
    [data-testid="stSidebar"] div[class*="st-key-sidebar_nav_menu"],
    [data-testid="stSidebar"] div[class*="st-key-sidebar_nav_menu"] [data-testid="stVerticalBlock"] {
        gap: 0.85rem !important;
    }

    /* Stretch sidebar inner stack to full viewport height so Settings pins near bottom-right corner */
    [data-testid="stSidebar"] [data-testid="stSidebarUserContent"],
    [data-testid="stSidebar"] [data-testid="stSidebarUserContent"] > div,
    [data-testid="stSidebar"] [data-testid="stSidebarUserContent"] > div > [data-testid="stVerticalBlock"] {
        min-height: calc(100vh - 3.25rem) !important;
        display: flex !important;
        flex-direction: column !important;
    }

    /* Glass-themed Settings Icon Trigger at Bottom-Right (slightly raised from bottom edge) */
    [data-testid="stSidebar"] div[class*="st-key-btn_sidebar_settings"],
    [data-testid="stSidebar"] div[class*="st-key-btn_sidebar_settings"] > div,
    [data-testid="stSidebar"] div[class*="st-key-btn_sidebar_settings"] [data-testid="stButton"] {
        width: 100% !important;
        display: flex !important;
        justify-content: flex-end !important;
        align-items: center !important;
    }

    [data-testid="stSidebar"] div[class*="st-key-btn_sidebar_settings"] {
        margin-top: auto !important;
        padding-top: 0.75rem !important;
        padding-bottom: 1.4rem !important;
        padding-right: 0.1rem !important;
    }

    /* Top Navigation Bar & Interactive 2D Bell Button with Notification Dot */
    div[class*="st-key-top_nav_bar"] > div {
        background: VAR_PANEL_BG !important;
        border: 1px solid VAR_BORDER_COLOR !important;
        border-radius: 12px !important;
        padding: 0.45rem 1rem !important;
        margin-bottom: 0.65rem !important;
        box-sizing: border-box !important;
    }

    div[class*="st-key-btn_top_nav_notifications"] {
        display: flex !important;
        justify-content: center !important;
        align-items: center !important;
        position: relative !important;
        z-index: 30 !important;
    }

    div[class*="st-key-btn_top_nav_notifications"] button {
        position: relative !important;
        z-index: 30 !important;
        cursor: pointer !important;
        background: VAR_CARD_SUB_BG !important;
        border: 1px solid VAR_BORDER_COLOR !important;
        border-radius: 10px !important;
        width: 38px !important;
        min-width: 38px !important;
        height: 38px !important;
        min-height: 38px !important;
        padding: 0 !important;
        display: inline-flex !important;
        align-items: center !important;
        justify-content: center !important;
        box-shadow: none !important;
        transition: border-color 0.15s ease, background 0.15s ease !important;
    }

    div[class*="st-key-btn_top_nav_notifications"] button:hover {
        border-color: #3B82F6 !important;
        background: #EFF6FF !important;
    }

    div[class*="st-key-btn_top_nav_notifications"] button::before {
        content: "";
        position: absolute;
        top: 50%;
        left: 50%;
        transform: translate(-50%, -50%);
        width: 26px;
        height: 26px;
        display: block;
        background-repeat: no-repeat;
        background-position: center;
        background-size: contain;
        background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='26' height='26' viewBox='0 0 24 24' fill='none' stroke='%230F172A' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9'/%3E%3Cpath d='M13.73 21a2 2 0 0 1-3.46 0'/%3E%3C/svg%3E");
    }

    div[class*="st-key-btn_top_nav_notifications"] button::after {
        content: "";
        position: absolute;
        top: 5px;
        right: 5px;
        width: 8px;
        height: 8px;
        border-radius: 50%;
        background: #EF4444;
        border: 1.5px solid #FFFFFF;
        z-index: 2;
    }

    div[class*="st-key-btn_top_nav_notifications"] button > div,
    div[class*="st-key-btn_top_nav_notifications"] button p {
        position: absolute !important;
        width: 1px !important;
        height: 1px !important;
        padding: 0 !important;
        margin: -1px !important;
        overflow: hidden !important;
        clip: rect(0, 0, 0, 0) !important;
        white-space: nowrap !important;
        border: 0 !important;
        opacity: 0 !important;
        pointer-events: none !important;
    }

    [data-testid="stSidebar"] div[class*="st-key-btn_sidebar_settings"] button {
        width: 46px !important;
        min-width: 46px !important;
        height: 46px !important;
        min-height: 46px !important;
        padding: 0 !important;
        border-radius: 14px !important;
        background: rgba(255, 255, 255, 0.08) !important;
        backdrop-filter: blur(14px) saturate(160%) !important;
        -webkit-backdrop-filter: blur(14px) saturate(160%) !important;
        border: 1px solid rgba(148, 163, 184, 0.28) !important;
        box-shadow: 0 8px 20px rgba(2, 6, 23, 0.35), inset 0 1px 0 rgba(255, 255, 255, 0.16) !important;
        display: inline-flex !important;
        align-items: center !important;
        justify-content: center !important;
        transition: all 0.22s ease !important;
    }

    [data-testid="stSidebar"] div[class*="st-key-btn_sidebar_settings"] button p {
        font-size: 1.25rem !important;
        line-height: 1 !important;
        margin: 0 !important;
        color: #F8FAFC !important;
    }

    [data-testid="stSidebar"] div[class*="st-key-btn_sidebar_settings"] button:hover {
        background: rgba(37, 99, 235, 0.26) !important;
        border-color: rgba(96, 165, 250, 0.6) !important;
        transform: translateY(-2px) !important;
        box-shadow: 0 10px 24px rgba(37, 99, 235, 0.28), inset 0 1px 0 rgba(255, 255, 255, 0.22) !important;
    }

    [data-testid="stSidebar"] div[class*="st-key-btn_sidebar_settings"] button[kind="primary"] {
        background: linear-gradient(135deg, rgba(37, 99, 235, 0.72) 0%, rgba(30, 96, 242, 0.85) 100%) !important;
        border-color: rgba(147, 197, 253, 0.65) !important;
        box-shadow: 0 8px 22px rgba(30, 96, 242, 0.42), inset 0 1px 0 rgba(255, 255, 255, 0.28) !important;
    }

    [data-testid="stSidebar"] div[class*="st-key-sidebar_nav_menu"] button {
        width: 100% !important;
        min-height: 38px !important;
        height: auto !important;
        padding: 0.28rem 0.65rem 0.28rem 0.45rem !important;
        border-radius: 12px !important;
        display: flex !important;
        justify-content: flex-start !important;
        align-items: center !important;
        gap: 0.68rem !important;
        text-align: left !important;
        transition: all 0.2s cubic-bezier(0.22, 1, 0.36, 1) !important;
    }

    [data-testid="stSidebar"] div[class*="st-key-sidebar_nav_menu"] button::before {
        content: "";
        width: 32px;
        height: 32px;
        border-radius: 9px;
        flex-shrink: 0;
        background-repeat: no-repeat;
        background-position: center;
        background-size: 17px 17px;
        background-color: transparent;
        border: 1px solid transparent;
        transition: all 0.2s ease;
    }

    [data-testid="stSidebar"] div[class*="st-key-sidebar_nav_menu"] button > div {
        display: flex !important;
        justify-content: flex-start !important;
        align-items: center !important;
        flex: 1 1 auto !important;
        min-width: 0 !important;
    }

    [data-testid="stSidebar"] div[class*="st-key-sidebar_nav_menu"] button p {
        font-size: 0.84rem !important;
        line-height: 1.25 !important;
        white-space: nowrap !important;
        overflow: hidden !important;
        text-overflow: ellipsis !important;
        margin: 0 !important;
        text-align: left !important;
    }

    /* Inactive Menu Options — Clean Flat Items with 2D Icons */
    [data-testid="stSidebar"] div[class*="st-key-sidebar_nav_menu"] button[kind="secondary"],
    [data-testid="stSidebar"] div[class*="st-key-sidebar_nav_menu"] button[data-testid="baseButton-secondary"] {
        background: transparent !important;
        border: 1px solid transparent !important;
        box-shadow: none !important;
    }
    [data-testid="stSidebar"] div[class*="st-key-sidebar_nav_menu"] button[kind="secondary"] p,
    [data-testid="stSidebar"] div[class*="st-key-sidebar_nav_menu"] button[data-testid="baseButton-secondary"] p {
        color: #CBD5E1 !important;
        font-weight: 500 !important;
    }

    [data-testid="stSidebar"] div[class*="st-key-sidebar_nav_menu"] button[kind="secondary"]:hover,
    [data-testid="stSidebar"] div[class*="st-key-sidebar_nav_menu"] button[data-testid="baseButton-secondary"]:hover {
        background: rgba(255, 255, 255, 0.05) !important;
        border-color: rgba(148, 163, 184, 0.14) !important;
    }
    [data-testid="stSidebar"] div[class*="st-key-sidebar_nav_menu"] button[kind="secondary"]:hover p,
    [data-testid="stSidebar"] div[class*="st-key-sidebar_nav_menu"] button[data-testid="baseButton-secondary"]:hover p {
        color: #FFFFFF !important;
    }

    /* Active Selected Item — Subtle Pill with Box Covering ONLY the 2D Logo + Right Dot */
    [data-testid="stSidebar"] div[class*="st-key-sidebar_nav_menu"] button[kind="primary"],
    [data-testid="stSidebar"] div[class*="st-key-sidebar_nav_menu"] button[data-testid="baseButton-primary"] {
        background: rgba(255, 255, 255, 0.08) !important;
        backdrop-filter: blur(14px) !important;
        -webkit-backdrop-filter: blur(14px) !important;
        border: 1px solid rgba(148, 163, 184, 0.18) !important;
        box-shadow: 0 6px 18px rgba(2, 6, 23, 0.25), inset 0 1px 0 rgba(255, 255, 255, 0.08) !important;
    }
    [data-testid="stSidebar"] div[class*="st-key-sidebar_nav_menu"] button[kind="primary"]::before,
    [data-testid="stSidebar"] div[class*="st-key-sidebar_nav_menu"] button[data-testid="baseButton-primary"]::before {
        background-color: rgba(37, 99, 235, 0.24) !important;
        border-color: rgba(96, 165, 250, 0.36) !important;
    }
    [data-testid="stSidebar"] div[class*="st-key-sidebar_nav_menu"] button[kind="primary"]::after,
    [data-testid="stSidebar"] div[class*="st-key-sidebar_nav_menu"] button[data-testid="baseButton-primary"]::after {
        content: "";
        width: 6px;
        height: 6px;
        border-radius: 50%;
        background: #3B82F6;
        margin-left: auto;
        flex-shrink: 0;
    }
    [data-testid="stSidebar"] div[class*="st-key-sidebar_nav_menu"] button[kind="primary"] p,
    [data-testid="stSidebar"] div[class*="st-key-sidebar_nav_menu"] button[data-testid="baseButton-primary"] p {
        color: #FFFFFF !important;
        font-weight: 700 !important;
    }
    VAR_SIDEBAR_ICON_CSS

    /* Sidebar Sign Out Button — Frosted Slate Glass Pill */
    [data-testid="stSidebar"] div[class*="st-key-btn_sidebar_signout"] button {
        background: rgba(30, 41, 59, 0.62) !important;
        backdrop-filter: blur(12px) !important;
        -webkit-backdrop-filter: blur(12px) !important;
        border: 1px solid rgba(148, 163, 184, 0.22) !important;
        border-radius: 11px !important;
        min-height: 38px !important;
        box-shadow: 0 2px 10px rgba(2, 6, 23, 0.20), inset 0 1px 0 rgba(255, 255, 255, 0.06) !important;
        transition: all 0.2s ease !important;
    }
    [data-testid="stSidebar"] div[class*="st-key-btn_sidebar_signout"] button p {
        color: #E2E8F0 !important;
        font-weight: 600 !important;
        font-size: 0.84rem !important;
    }
    [data-testid="stSidebar"] div[class*="st-key-btn_sidebar_signout"] button:hover {
        background: rgba(239, 68, 68, 0.22) !important;
        border-color: rgba(248, 113, 113, 0.48) !important;
    }
    [data-testid="stSidebar"] div[class*="st-key-btn_sidebar_signout"] button:hover p {
        color: #FEE2E2 !important;
    }"""
    return css.replace("VAR_SIDEBAR_ICON_CSS", _build_sidebar_icon_css())
