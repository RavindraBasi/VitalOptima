
import html
import streamlit as st

from services.bed_board_service import (
    get_bed_board_data,
    get_bed_board_last_updated
)
from services.admission_service import (
    get_six_hour_discharge_predictions,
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

def _filter_beds(beds, selected_department):
    if not selected_department or selected_department == "All Departments":
        return beds

    if selected_department in DEPARTMENT_GROUPS:
        departments = DEPARTMENT_GROUPS[selected_department]
        if departments is None:
            return beds
        return [bed for bed in beds if bed.get("department") in departments]

    return [
        bed for bed in beds
        if bed.get("department") == selected_department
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

def _render_bed_grid(beds, columns_per_row=6, freeing_bed_ids=None):
    """
    Render stylish rectangular bed tiles.

    Each tile represents one actual bed record.
    Colour represents the bed's current status.
    Hovering displays patient and department details.
    """

    if not beds:
        st.info("No bed records found for this department.")
        return

    freeing_set = {str(b).upper() for b in (freeing_bed_ids or set())}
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

        raw_bed_num = str(bed.get("bed_number", "N/A"))
        is_freeing_soon = raw_bed_num.upper() in freeing_set
        is_surge_held = bool(bed.get("surge_restricted", False))
        bed_number = html.escape(raw_bed_num)

        department = html.escape(
            str(bed.get("department", "Unknown"))
        )

        raw_patient_name = bed.get("patient_name")
        if raw_patient_name:
            display_patient = str(raw_patient_name)
        elif status_value == "Occupied":
            display_patient = "Inpatient Occupied"
        else:
            display_patient = "No active patient"

        patient_name = html.escape(display_patient)

        patient_id = html.escape(
            str(
                bed.get("patient_id")
                or "N/A"
            )
        )

        status = html.escape(str(status_value))
        data_source = str(bed.get("data_source") or "LOCAL").upper()
        fhir_sync_status = str(bed.get("fhir_sync_status") or "").upper()
        fhir_enc_id = bed.get("fhir_encounter_id") or ""
        sync_label = (
            "SYNC FAILED" if fhir_sync_status == "FAILED"
            else "SYNC PENDING" if fhir_sync_status in ("PENDING", "RETRYING")
            else "SYNCED" if fhir_sync_status == "SYNCED"
            else ""
        )
        source_line = (
            f"\nSource: {data_source}" + (f" ({sync_label})" if sync_label else "") + (f"\nFHIR Encounter: {fhir_enc_id}" if fhir_enc_id else "")
            if status_value == "Occupied" and bed.get("admission_id")
            else ""
        )

        tooltip = html.escape(
            f"Bed: {bed_number}\n"
            f"Department: {department}\n"
            f"Status: {status_value}\n"
            f"Patient: {display_patient}\n"
            f"Patient ID: {bed.get('patient_id') or 'N/A'}{source_line}",
            quote=True
        )

        source_badge = ""
        if status_value == "Occupied" and bed.get("admission_id"):
            if data_source == "FHIR":
                source_badge = (
                    "<div style=\"font-size:9px;font-weight:700;color:#0F766E;background:#CCFBF1;"
                    "padding:1px 5px;border-radius:4px;width:fit-content;\">🔗 FHIR"
                    + (f" · {sync_label}" if sync_label else "")
                    + "</div>"
                )
            elif fhir_sync_status in ("FAILED", "PENDING", "RETRYING", "SYNCED"):
                fg, bg = ("#991B1B", "#FEE2E2") if fhir_sync_status == "FAILED" else (("#92400E", "#FEF3C7") if fhir_sync_status in ("PENDING", "RETRYING") else ("#334155", "#E2E8F0"))
                source_badge = (
                    f"<div style=\"font-size:9px;font-weight:700;color:{fg};background:{bg};"
                    f"padding:1px 5px;border-radius:4px;width:fit-content;\">LOCAL · {sync_label}</div>"
                )

        if is_surge_held:
            card_border = "2px solid #9333EA"
            freeing_badge = (
                "<div style=\"font-size:9px;font-weight:700;color:#7E22CE;background:#F3E8FF;"
                "padding:1px 5px;border-radius:4px;width:fit-content;\">🚨 Surge Hold</div>"
            )
        elif is_freeing_soon:
            card_border = "2px dashed #D97706"
            freeing_badge = (
                "<div style=\"font-size:9px;font-weight:700;color:#B45309;background:#FEF3C7;"
                "padding:1px 5px;border-radius:4px;width:fit-content;\">⏱ Freeing ≤6h</div>"
            )
        else:
            card_border = f"1px solid {style['border']}"
            freeing_badge = ""

        bed_cards.append(f"""
            <div
                title="{tooltip}"
                style="
                    background:{style['background']};
                    border:{card_border};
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
                {freeing_badge}
                {source_badge}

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

def _render_bed_legend(last_read=None):
    legend_items = []

    for status, style in STATUS_STYLES.items():
        if status == "Blocked":
            continue

        label = "Maintenance / Blocked" if status == "Maintenance" else status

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

                {html.escape(label)}
            </div>
        """)

    last_read_html = ""
    if last_read:
        last_read_html = f"""
            <div style="
                margin-left:auto;
                font-size:11px;
                color:#64748B;
                white-space:nowrap;
            ">
                Last data read: {html.escape(str(last_read))}
            </div>
        """

    st.html(f"""
        <div style="
            display:flex;
            flex-wrap:wrap;
            gap:12px 18px;
            align-items:center;
            margin:10px 0 5px 0;
        ">
            {''.join(legend_items)}
            {last_read_html}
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

    discharge_forecast = get_six_hour_discharge_predictions()
    freeing_list = discharge_forecast.get("predicted_freeing_beds", [])
    freeing_bed_ids = {b["bed_number"] for b in freeing_list}
    freeing_summary = ", ".join(b["bed_number"] for b in freeing_list[:6]) or "None"
    st.html(f"""
        <div style="
            color:#0F172A;
            font-size:0.84rem;
            line-height:1.45;
            font-weight:500;
            margin:0 0 6px 0;
        ">
            Forecast-only: {html.escape(str(discharge_forecast['predicted_discharges']))}
            discharges predicted in the next 6 hours
            (Beds freeing soon: {html.escape(freeing_summary)}; does not change occupancy)
        </div>
    """)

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

    st.html("<hr style='margin: 0.45rem 0 0.65rem 0; border: none; border-top: 1px solid #E2E8F0;' />")
    # Show a limited number of beds in the dashboard.
    preview_limit = 18

    surge_beds = [b for b in beds if b.get("surge_restricted")]
    if surge_beds:
        surge_list = ", ".join(f"{b['bed_number']} ({b['department']})" for b in surge_beds[:6])
        st.warning(f"🚨 **Active Surge Bed Holds ({len(surge_beds)}):** {surge_list}")

    st.markdown("**Live Bed Status Overview**")

    # Ensure the compact 18-bed preview showcases surge holds plus red/yellow/gray/green/blue statuses
    featured = []
    seen_keys = set()
    for b in surge_beds:
        k = (b.get("department"), b.get("bed_number"))
        if k not in seen_keys:
            featured.append(b)
            seen_keys.add(k)
    for b in beds:
        if b.get("status") == "Occupied" and str(b.get("data_source") or "").upper() == "FHIR":
            k = (b.get("department"), b.get("bed_number"))
            if k not in seen_keys:
                featured.append(b)
                seen_keys.add(k)
    for target_status in ("EVS Cleaning", "Maintenance", "Blocked", "Unavailable"):
        matches = [b for b in beds if b.get("status") == target_status]
        for b in matches[:2]:
            k = (b.get("department"), b.get("bed_number"))
            if k not in seen_keys:
                featured.append(b)
                seen_keys.add(k)
    for b in beds:
        if len(featured) >= preview_limit:
            break
        k = (b.get("department"), b.get("bed_number"))
        if k not in seen_keys:
            featured.append(b)
            seen_keys.add(k)
    preview_beds = featured[:preview_limit]

    _render_bed_grid(
        preview_beds,
        columns_per_row=6,
        freeing_bed_ids=freeing_bed_ids
    )

    if total_beds > preview_limit:
        st.caption(
            f"Showing {len(preview_beds)} of {total_beds} beds. "
            "Expand to view the complete hospital bed board."
        )

    _render_bed_legend(last_read=get_bed_board_last_updated())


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

    # Department filter and refresh (synced directly with DB departments)
    db_departments = sorted({
        str(bed.get("department")).strip()
        for bed in beds
        if bed.get("department")
    })
    dept_filter_options = ["All Departments"] + db_departments

    filter_col, refresh_col = st.columns([4, 1])

    with filter_col:

        selected_group = st.selectbox(
            "Department",
            dept_filter_options,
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

    # Status metrics with matching colored circles
    status_badge_cards = []
    for status, count in counts.items():
        style = STATUS_STYLES.get(status, STATUS_STYLES["Unavailable"])
        status_badge_cards.append(f"""
            <div style="
                display:flex;
                flex-direction:column;
                align-items:center;
                justify-content:center;
                gap:7px;
                padding:4px 6px;
                min-width:86px;
                flex:1 1 86px;
            ">
                <div style="
                    width:52px;
                    height:52px;
                    border-radius:50%;
                    background:{style['background']};
                    border:2.5px solid {style['border']};
                    color:{style['text']};
                    font-size:17px;
                    font-weight:800;
                    display:flex;
                    align-items:center;
                    justify-content:center;
                    line-height:1;
                ">{html.escape(str(count))}</div>
                <div style="
                    font-size:11px;
                    font-weight:700;
                    color:{style['text']};
                    text-align:center;
                    white-space:nowrap;
                ">{html.escape(status)}</div>
            </div>
        """)

    status_badge_cards.append(f"""
        <div style="
            display:flex;
            flex-direction:column;
            align-items:center;
            justify-content:center;
            gap:7px;
            padding:4px 6px;
            min-width:86px;
            flex:1 1 86px;
        ">
            <div style="
                width:52px;
                height:52px;
                border-radius:50%;
                background:#EFF6FF;
                border:2.5px solid #3B82F6;
                color:#1E40AF;
                font-size:15px;
                font-weight:800;
                display:flex;
                align-items:center;
                justify-content:center;
                line-height:1;
            ">{html.escape(str(occupancy_rate))}%</div>
            <div style="
                font-size:11px;
                font-weight:700;
                color:#1E40AF;
                text-align:center;
                white-space:nowrap;
            ">Occupancy Rate</div>
        </div>
    """)

    st.html(f"""
        <div style="
            display:flex;
            flex-wrap:wrap;
            gap:10px;
            margin:4px 0 12px 0;
            align-items:stretch;
        ">
            {''.join(status_badge_cards)}
        </div>
    """)

    st.html("<hr style='margin: 0.45rem 0 0.65rem 0; border: none; border-top: 1px solid #E2E8F0;' />")

    # Complete hospital bed visualization
    st.markdown("#### Individual Bed Status")

    full_discharge_forecast = get_six_hour_discharge_predictions()
    full_freeing_list = full_discharge_forecast.get("predicted_freeing_beds", [])
    full_freeing_ids = {b["bed_number"] for b in full_freeing_list}
    if full_freeing_list:
        freeing_pills = ", ".join(f"{b['bed_number']} ({b['department']})" for b in full_freeing_list[:8])
        st.info(f"⏱️ **6-Hour Discharge Forecast (Planning-Only):** {len(full_freeing_list)} bed(s) predicted to free within 6h — {freeing_pills}")

    full_surge_beds = [b for b in filtered_beds if b.get("surge_restricted")]
    if full_surge_beds:
        full_surge_list = ", ".join(f"{b['bed_number']} ({b['department']})" for b in full_surge_beds[:8])
        st.warning(f"🚨 **Surge-Restricted Beds ({len(full_surge_beds)}):** {full_surge_list}")

    _render_bed_grid(
        filtered_beds,
        columns_per_row=6,
        freeing_bed_ids=full_freeing_ids
    )

    st.html("<hr style='margin: 0.45rem 0 0.65rem 0; border: none; border-top: 1px solid #E2E8F0;' />")

    _render_bed_legend(
        last_read=f"{get_bed_board_last_updated()} | Use Refresh to retrieve updated records."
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
