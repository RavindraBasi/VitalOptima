
import html
import streamlit as st

from services.bed_board_service import (
    get_bed_board_data,
    get_bed_board_last_updated
)
from services.admission_service import (
    get_sync_status,
    get_six_hour_discharge_predictions
)
from services.auth_service import get_current_user


# ============================================================
# BED STATUS STYLES
# ============================================================

STATUS_STYLES = {
    "Available": {
        "background": "#D1FAE5",
        "border": "#86EFAC",
        "text": "#065F46",
        "icon": "●"
    },
    "Occupied": {
        "background": "#DBEAFE",
        "border": "#93C5FD",
        "text": "#1E40AF",
        "icon": "●"
    },
    "EVS Cleaning": {
        "background": "#FEF3C7",
        "border": "#FCD34D",
        "text": "#92400E",
        "icon": "●"
    },
    "Maintenance": {
        "background": "#FEE2E2",
        "border": "#FCA5A5",
        "text": "#991B1B",
        "icon": "●"
    },
    "Blocked": {
        "background": "#FEE2E2",
        "border": "#FCA5A5",
        "text": "#991B1B",
        "icon": "●"
    },
    "Unavailable": {
        "background": "#F1F5F9",
        "border": "#CBD5E1",
        "text": "#475569",
        "icon": "●"
    }
}


# ============================================================
# DEPARTMENT FILTERS
# ============================================================

DEPARTMENT_GROUPS = {
    "All Departments": None,

    "ICU": [
        "Medical ICU",
        "Surgical ICU"
    ],

    "Med-Surg": [
        "Medicine",
        "Surgery",
        "Orthopedics",
        "Pediatrics",
        "Obstetrics"
    ],

    "ER": [
        "ED Adult",
        "ED Pediatric",
        "ED Resuscitation"
    ],

    "Telemetry": [
        "Telemetry",
        "Step-Down",
        "Intermediate Care",
        "CICU"
    ]
}


# ============================================================
# BED DATA HELPERS
# ============================================================

def _filter_beds(beds, selected_group):
    departments = DEPARTMENT_GROUPS[selected_group]

    if departments is None:
        return beds

    return [
        bed for bed in beds
        if bed.get("department") in departments
    ]


def _get_bed_counts(beds):
    return {
        status: sum(
            1 for bed in beds
            if bed.get("status") == status
        )
        for status in STATUS_STYLES
    }


def _get_occupancy_rate(beds):
    if not beds:
        return 0

    occupied = sum(
        1 for bed in beds
        if bed.get("status") == "Occupied"
    )

    return round((occupied / len(beds)) * 100)


# ============================================================
# BED GRID VISUALIZATION
# ============================================================

def _render_bed_grid(beds, columns_per_row=6):
    """
    Render stylish rectangular bed tiles.

    Each tile represents one actual bed record.
    Colour represents the bed's current status.
    Hovering displays patient and department details.
    """

    if not beds:
        st.info("No bed records found for this department.")
        return

    bed_cards = []

    for bed in beds:

        status_value = bed.get(
            "status",
            "Unavailable"
        )

        style = STATUS_STYLES.get(
            status_value,
            STATUS_STYLES["Unavailable"]
        )

        bed_number = html.escape(
            str(bed.get("bed_number", "N/A"))
        )

        department = html.escape(
            str(bed.get("department", "Unknown"))
        )

        patient_name = html.escape(
            str(
                bed.get("patient_name")
                or "No active patient"
            )
        )

        patient_id = html.escape(
            str(
                bed.get("patient_id")
                or "N/A"
            )
        )

        status = html.escape(str(status_value))

        tooltip = html.escape(
            f"Bed: {bed_number}\n"
            f"Department: {department}\n"
            f"Status: {status_value}\n"
            f"Patient: {bed.get('patient_name') or 'No active patient'}\n"
            f"Patient ID: {bed.get('patient_id') or 'N/A'}",
            quote=True
        )

        bed_cards.append(f"""
            <div
                title="{tooltip}"
                style="
                    background:{style['background']};
                    border:1px solid {style['border']};
                    border-radius:10px;
                    padding:11px 9px;
                    min-height:83px;
                    box-sizing:border-box;
                    display:flex;
                    flex-direction:column;
                    justify-content:space-between;
                    gap:7px;
                    transition:transform 0.15s ease,
                               box-shadow 0.15s ease;
                    cursor:default;
                    overflow:hidden;
                "
            >

                <div style="
                    font-size:12px;
                    font-weight:800;
                    color:#1E293B;
                    letter-spacing:0.2px;
                    overflow-wrap:anywhere;
                ">
                    {bed_number}
                </div>

                <div style="
                    display:flex;
                    align-items:center;
                    gap:5px;
                    font-size:10px;
                    font-weight:700;
                    color:{style['text']};
                ">
                    <span style="font-size:9px;">
                        {style['icon']}
                    </span>
                    {status}
                </div>

                <div style="
                    font-size:10px;
                    color:#475569;
                    white-space:nowrap;
                    overflow:hidden;
                    text-overflow:ellipsis;
                ">
                    {patient_name}
                </div>

            </div>
        """)

    st.html(f"""
        <style>
            .hospital-bed-grid {{
                display:grid;
                grid-template-columns:
                    repeat(auto-fit, minmax(105px, 1fr));
                gap:9px;
                width:100%;
                margin-top:8px;
            }}

            .hospital-bed-grid > div:hover {{
                transform:translateY(-2px);
                box-shadow:0 4px 12px rgba(15,23,42,0.10);
            }}
        </style>

        <div class="hospital-bed-grid">
            {''.join(bed_cards)}
        </div>
    """)


# ============================================================
# STATUS LEGEND
# ============================================================

def _render_bed_legend():
    legend_items = []

    for status, style in STATUS_STYLES.items():

        legend_items.append(f"""
            <div style="
                display:flex;
                align-items:center;
                gap:6px;
                font-size:11px;
                color:#475569;
                white-space:nowrap;
            ">
                <span style="
                    width:11px;
                    height:11px;
                    display:inline-block;
                    background:{style['background']};
                    border:1px solid {style['border']};
                    border-radius:3px;
                    flex-shrink:0;
                "></span>

                {html.escape(status)}
            </div>
        """)

    st.html(f"""
        <div style="
            display:flex;
            flex-wrap:wrap;
            gap:12px 18px;
            align-items:center;
            margin:10px 0 5px 0;
        ">
            {''.join(legend_items)}
        </div>
    """)


# ============================================================
# COMPACT DASHBOARD BED BOARD
# ============================================================

def _render_compact_bed_board(beds):
    """
    Compact dashboard view.

    Displays:
    - Bed summary metrics
    - Occupancy progress
    - Bed status breakdown
    - Visual preview of individual beds
    """

    counts = _get_bed_counts(beds)

    total_beds = len(beds)
    occupied = counts["Occupied"]
    available = counts["Available"]

    occupancy_rate = _get_occupancy_rate(beds)

    sync_status = get_sync_status("global")
    st.caption(
        "Real-time hospital bed occupancy and availability "
        f"| Sync cycle #{sync_status.get('version', 1)} "
        f"at {sync_status.get('last_updated_at', 'unknown')}"
    )
    discharge_forecast = get_six_hour_discharge_predictions()
    st.caption(
        f"Forecast-only: {discharge_forecast['predicted_discharges']} "
        f"discharges predicted in the next 6 hours "
        "(does not change occupancy)"
    )

    c1, c2, c3 = st.columns(3)

    with c1:
        st.metric("Total Beds", total_beds)

    with c2:
        st.metric("Occupied", occupied)

    with c3:
        st.metric("Available", available)

    # Occupancy progress bar
    st.html(f"""
        <div style="margin:8px 0 12px 0;">

            <div style="
                display:flex;
                justify-content:space-between;
                font-size:11px;
                color:#64748B;
                margin-bottom:5px;
            ">
                <span>Bed Occupancy</span>

                <b style="color:#1E293B;">
                    {occupancy_rate}%
                </b>
            </div>

            <div style="
                height:8px;
                background:#E2E8F0;
                border-radius:10px;
                overflow:hidden;
            ">
                <div style="
                    width:{occupancy_rate}%;
                    height:100%;
                    background:#3B82F6;
                    border-radius:10px;
                "></div>
            </div>

        </div>
    """)

    # Status summary
    st.html(f"""
        <div style="
            display:flex;
            flex-wrap:wrap;
            gap:7px 15px;
            margin:8px 0 12px 0;
            font-size:10px;
        ">
            <span style="color:#065F46;">
                🟢 Available: {available}
            </span>

            <span style="color:#1E40AF;">
                🔵 Occupied: {occupied}
            </span>

            <span style="color:#92400E;">
                🟡 Cleaning: {counts['EVS Cleaning']}
            </span>

            <span style="color:#991B1B;">
                🔴 Maintenance: {counts['Maintenance']}
            </span>

            <span style="color:#991B1B;">
                ⛔ Blocked: {counts['Blocked']}
            </span>

            <span style="color:#475569;">
                Unavailable: {counts['Unavailable']}
            </span>
        </div>
    """)

    st.divider()

    # Show a limited number of beds in the dashboard.
    preview_limit = 18

    preview_beds = beds[:preview_limit]

    st.markdown("**Live Bed Status Overview**")

    _render_bed_grid(
        preview_beds,
        columns_per_row=6
    )

    if total_beds > preview_limit:
        st.caption(
            f"Showing {len(preview_beds)} of {total_beds} beds. "
            "Expand to view the complete hospital bed board."
        )

    _render_bed_legend()

    st.caption(
        f"Last data read: {get_bed_board_last_updated()}"
    )


# ============================================================
# FULL BED MANAGEMENT VIEW
# ============================================================

def _render_full_bed_board(
    beds,
    show_expand=True,
    key_prefix="bed_board"
):
    """
    Full hospital-wide bed management view.

    Includes:
    - Department filtering
    - Manual refresh
    - Status metrics
    - Complete visual bed grid
    - Patient hover details
    - Status legend
    """

    if show_expand:

        left, right = st.columns(
            [5, 1],
            gap="small"
        )

        with left:
            st.caption(
                "Real-time operational bed availability "
                "and patient occupancy"
            )

        with right:

            if st.button(
                "⛶ Expand",
                key=f"{key_prefix}_expand",
                width="stretch"
            ):
                show_bed_board_dialog()

    else:

        st.caption(
            "Hospital-wide real-time operational bed "
            "availability and patient occupancy"
        )

    # Department filter and refresh
    filter_col, refresh_col = st.columns([4, 1])

    with filter_col:

        selected_group = st.selectbox(
            "Department",
            list(DEPARTMENT_GROUPS.keys()),
            key=f"{key_prefix}_department_filter"
        )

    with refresh_col:

        st.write("")

        if st.button(
            "↻ Refresh",
            key=f"{key_prefix}_refresh",
            width="stretch"
        ):
            st.rerun()

    filtered_beds = _filter_beds(
        beds,
        selected_group
    )

    counts = _get_bed_counts(filtered_beds)

    occupancy_rate = _get_occupancy_rate(filtered_beds)

    st.html("""
        <div style="
            display:flex;
            justify-content:space-between;
            align-items:center;
            margin:5px 0 12px 0;
            flex-wrap:wrap;
            gap:8px;
        ">
            <span style="
                font-size:12px;
                color:#64748B;
            ">
                🟢 Live operational bed status
            </span>

            <span style="
                font-size:11px;
                color:#059669;
                font-weight:700;
            ">
                ● Data retrieved from hospital database
            </span>
        </div>
    """)

    # Status metrics
    metric_cols = st.columns(5)

    for col, (status, count) in zip(
        metric_cols,
        counts.items()
    ):

        with col:
            st.metric(status, count)

    st.metric(
        "Occupancy Rate",
        f"{occupancy_rate}%"
    )

    st.divider()

    # Complete hospital bed visualization
    st.markdown("#### Individual Bed Status")

    _render_bed_grid(
        filtered_beds,
        columns_per_row=6
    )

    st.divider()

    _render_bed_legend()

    st.caption(
        f"Last data read: {get_bed_board_last_updated()} "
        "| Use Refresh to retrieve updated records."
    )


# ============================================================
# PUBLIC BED BOARD RENDERER
# ============================================================

def render_bed_board(
    compact=False,
    show_expand=True,
    expanded=False,
    key_prefix="bed_board"
):
    """
    Render either:
    1. Compact dashboard bed board with a visual preview.
    2. Complete hospital-wide bed management board.
    """

    try:
        beds = get_bed_board_data(actor_user=get_current_user())
    except PermissionError as exc:
        st.error(f"⛔ {exc}")
        return

    if compact:

        header_left, header_right = st.columns(
            [3.2, 1],
            gap="small"
        )

        with header_left:
            st.markdown("### 🏥 Live Bed Management")

        with header_right:

            if show_expand:

                if st.button(
                    "⛶ Expand",
                    key=f"{key_prefix}_expand",
                    width="stretch"
                ):
                    show_bed_board_dialog()

        _render_compact_bed_board(beds)

        return

    if expanded:
        st.caption(
            "Expanded hospital-wide bed management view"
        )

    else:
        st.markdown("### 🏥 Live Bed Management")

    _render_full_bed_board(
        beds=beds,
        show_expand=show_expand,
        key_prefix=key_prefix
    )


# ============================================================
# EXPANDED BED MANAGEMENT DIALOG
# ============================================================

@st.dialog(
    "🏥 Hospital-Wide Live Bed Management",
    width="large"
)
def show_bed_board_dialog():
    """
    Opens the complete hospital bed board
    in an expanded Streamlit dialog.
    """

    render_bed_board(
        compact=False,
        show_expand=False,
        expanded=True,
        key_prefix="bed_board_expanded"
    )
