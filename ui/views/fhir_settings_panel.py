"""
VitalOptima HL7 FHIR R4 Exchange & Sync Queue Settings Panel
Extracted modular UI panel for HAPI FHIR R4 server connectivity, real telemetry, sync triggering, and retry recovery.
"""
from __future__ import annotations

from datetime import datetime, timezone
import html
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from localization import t
from services.auth_service import require_permission
from services.fhir_client import FhirClient
from services.fhir_sync_service import (
    get_fhir_mappings,
    get_fhir_sync_queue,
    manual_retry_fhir_event,
    process_fhir_sync_queue,
    sync_incoming_encounters,
)


def _render_sync_health_ring(health_pct: float | None, synced_count: int, total_count: int) -> str:
    """Return a clean SVG circular progress visualization using actual queue counts."""
    radius = 40
    circumference = 2 * 3.14159265 * radius
    if health_pct is None:
        dash_offset = circumference
        ring_color = "#CBD5E1"
        pct_text = "--"
        sub_text = "No queued events"
    else:
        clamped = max(0.0, min(100.0, float(health_pct)))
        dash_offset = circumference * (1.0 - clamped / 100.0)
        ring_color = "#10B981" if clamped >= 85 else ("#F59E0B" if clamped >= 50 else "#EF4444")
        pct_text = f"{round(clamped)}%"
        sub_text = f"{synced_count}/{total_count} synced"

    return (
        f'<div class="vo-fhir-ring-card">'
        f'  <svg width="100" height="100" viewBox="0 0 102 102" aria-label="Synchronization Health">'
        f'    <circle cx="51" cy="51" r="{radius}" fill="none" stroke="#E2E8F0" stroke-width="8"/>'
        f'    <circle cx="51" cy="51" r="{radius}" fill="none" stroke="{ring_color}" stroke-width="8" '
        f'      stroke-linecap="round" stroke-dasharray="{circumference:.2f}" stroke-dashoffset="{dash_offset:.2f}" '
        f'      transform="rotate(-90 51 51)"/>'
        f'    <text x="51" y="55" text-anchor="middle" font-size="18" font-weight="800" fill="#10234B">{pct_text}</text>'
        f'  </svg>'
        f'  <div style="font-size:0.75rem; font-weight:700; color:#10234B; margin-top:0.2rem;">Sync Health</div>'
        f'  <div style="font-size:0.70rem; color:#64748B;">{html.escape(sub_text)}</div>'
        f'</div>'
    )


def _extract_last_sync_timestamp(queue_rows: list[dict], mappings: list[dict]) -> str:
    """Extract the latest real synchronization timestamp from database records."""
    candidates: list[str] = []
    for m in mappings:
        ts = m.get("last_synced_at")
        if ts:
            candidates.append(str(ts))
    for q in queue_rows:
        if q.get("status") not in ("FAILED", "PENDING", "RETRYING"):
            ts = q.get("updated_at") or q.get("last_attempt_at") or q.get("created_at")
            if ts:
                candidates.append(str(ts))
    return max(candidates) if candidates else "No sync recorded"


def render_fhir_settings_tab(user: dict) -> None:
    """Render the HL7 FHIR R4 Exchange & Sync Queue tab inside Settings."""
    try:
        require_permission("settings.view", user)
    except PermissionError as exc:
        st.error(str(exc))
        return

    now_ts = datetime.now(timezone.utc).timestamp()
    cached_fhir = st.session_state.get("_fhir_conn_cache")
    if (
        not isinstance(cached_fhir, dict)
        or (now_ts - float(cached_fhir.get("checked_at", 0.0))) > 30.0
    ):
        status_res = FhirClient(timeout_seconds=0.8).check_connectivity()
        st.session_state["_fhir_conn_cache"] = {"checked_at": now_ts, "status": status_res}
    conn_status = st.session_state["_fhir_conn_cache"]["status"]

    queue_rows = get_fhir_sync_queue(limit=50)
    mappings = get_fhir_mappings(limit=50)

    if flash_msg := st.session_state.pop("_fhir_sync_flash", None):
        st.info(flash_msg)
    if err_msg := st.session_state.pop("_fhir_sync_error", None):
        st.error(err_msg)

    total_q = len(queue_rows)
    pending_q = sum(1 for q in queue_rows if q.get("status") in ("PENDING", "RETRYING", "FAILED"))
    synced_q = total_q - pending_q
    health_pct = (synced_q / total_q * 100.0) if total_q > 0 else None
    last_sync_str = _extract_last_sync_timestamp(queue_rows, mappings)

    with st.container(border=False, key="panel_settings_fhir_conn"):
        st.markdown(f"""
        <div class="vo-set-section-head">
            <div>
                <div class="vo-set-section-title">{html.escape(str(t("fhir_header_title")))}</div>
                <div class="vo-set-section-desc">Bidirectional Patient, Encounter, and Location synchronization with HAPI FHIR R4 (3 automatic retries + manual recovery).</div>
            </div>
            <span class="vo-set-section-badge blue">HL7 FHIR R4</span>
        </div>
        """, unsafe_allow_html=True)

        fc_test, fc_sync, _ = st.columns([1.2, 1.4, 2.2])
        with fc_test:
            if st.button(t("fhir_test_conn_btn"), key="settings_fhir_test_conn", width="stretch"):
                status_res = FhirClient(timeout_seconds=1.5).check_connectivity()
                st.session_state["_fhir_conn_cache"] = {
                    "checked_at": datetime.now(timezone.utc).timestamp(),
                    "status": status_res,
                }
                conn_status = status_res

        with fc_sync:
            force_retry = st.checkbox(
                "Force retry backoff",
                value=False,
                key="settings_fhir_force_retry",
                help="Bypass scheduled retry backoff delays only when manually recovering from an outage.",
            )
            if st.button(t("fhir_sync_now_btn"), key="settings_fhir_sync_now", type="primary", width="stretch"):
                st.session_state.pop("_fhir_conn_cache", None)
                in_res = sync_incoming_encounters(actor_user=user)
                out_res = process_fhir_sync_queue(
                    ignore_backoff=bool(force_retry),
                    include_untracked_local=True,
                )
                st.session_state["_fhir_sync_flash"] = (
                    f"Inbound: {in_res.get('imported', 0)} admitted, {in_res.get('discharged', 0)} discharged | "
                    f"Outbound: {out_res.get('synced', 0)} synced, {out_res.get('retrying', 0)} retrying, {out_res.get('failed', 0)} failed"
                )
                if in_res.get("errors"):
                    st.session_state["_fhir_sync_error"] = " | ".join(in_res["errors"])
                else:
                    st.session_state.pop("_fhir_sync_error", None)
                st.rerun()

        is_conn = bool(conn_status.get("connected"))
        base_url = html.escape(str(conn_status.get("base_url") or "Not configured"))
        if is_conn:
            srv_name = html.escape(str(conn_status.get("server_name") or "HAPI FHIR Server"))
            ver = html.escape(str(conn_status.get("fhir_version") or "R4"))
            lat = html.escape(str(conn_status.get("latency_ms") or "-"))
            status_card = (
                f'<div class="vo-fhir-status-card">'
                f'  <div>'
                f'    <div style="font-size:0.9rem;font-weight:700;color:#10234B;">{srv_name}</div>'
                f'    <div style="font-size:0.77rem;color:#475569;margin-top:0.15rem;">Endpoint: <code>{base_url}</code> &bull; Version: <b>{ver}</b></div>'
                f'  </div>'
                f'  <span class="vo-fhir-conn-badge online">Connected &bull; {lat} ms</span>'
                f'</div>'
            )
            integration_label = "Connected"
        else:
            err_txt = html.escape(str(conn_status.get("error") or "Offline / unreachable"))
            status_card = (
                f'<div class="vo-fhir-status-card">'
                f'  <div>'
                f'    <div style="font-size:0.9rem;font-weight:700;color:#10234B;">Local Fallback Mode Active</div>'
                f'    <div style="font-size:0.77rem;color:#475569;margin-top:0.15rem;">Endpoint: <code>{base_url}</code> &bull; {err_txt}</div>'
                f'  </div>'
                f'  <span class="vo-fhir-conn-badge offline">Server Unavailable</span>'
                f'</div>'
            )
            integration_label = "Fallback Mode"

        ring_html = _render_sync_health_ring(health_pct, synced_q, total_q)
        kpi_grid_html = f"""
        <div class="vo-fhir-kpi-grid">
            <div class="vo-fhir-kpi-box">
                <div class="vo-fhir-kpi-label">Integration Status</div>
                <div class="vo-fhir-kpi-val" style="font-size:1.05rem;color:{'#059669' if is_conn else '#B45309'};">{integration_label}</div>
            </div>
            <div class="vo-fhir-kpi-box">
                <div class="vo-fhir-kpi-label">Last Successful Sync</div>
                <div class="vo-fhir-kpi-val" style="font-size:0.84rem;word-break:break-word;">{html.escape(last_sync_str)}</div>
            </div>
            <div class="vo-fhir-kpi-box">
                <div class="vo-fhir-kpi-label">Pending Items</div>
                <div class="vo-fhir-kpi-val" style="color:{'#B45309' if pending_q else '#10234B'};">{pending_q}</div>
            </div>
            <div class="vo-fhir-kpi-box">
                <div class="vo-fhir-kpi-label">Total Processed Records</div>
                <div class="vo-fhir-kpi-val">{total_q + len(mappings)}</div>
            </div>
        </div>
        """
        st.markdown(
            f'<div class="vo-fhir-health-wrap">{ring_html}<div>{status_card}{kpi_grid_html}</div></div>',
            unsafe_allow_html=True,
        )

        # Render subtle line chart only if multi-point queue history exists in DB
        ts_counts: dict[str, int] = {}
        for row in queue_rows:
            raw_ts = row.get("created_at") or row.get("updated_at")
            if raw_ts:
                bucket = str(raw_ts)[:13]
                ts_counts[bucket] = ts_counts.get(bucket, 0) + 1
        if len(ts_counts) >= 2:
            ordered = sorted(ts_counts.items())
            fig = go.Figure(
                data=[
                    go.Scatter(
                        x=[k for k, _ in ordered],
                        y=[v for _, v in ordered],
                        mode="lines+markers",
                        line=dict(color="#1769FF", width=2.5),
                        marker=dict(size=6, color="#06B6D4"),
                        fill="tozeroy",
                        fillcolor="rgba(23, 105, 255, 0.08)",
                    )
                ]
            )
            fig.update_layout(
                height=165,
                margin=dict(l=10, r=10, t=22, b=12),
                title=dict(text="Recorded FHIR Queue Activity Over Time", font=dict(size=12, color="#10234B")),
                paper_bgcolor="rgba(0,0,0,0)",
                plot_bgcolor="rgba(0,0,0,0)",
                xaxis=dict(showgrid=False, tickfont=dict(size=10, color="#64748B")),
                yaxis=dict(gridcolor="rgba(16,35,75,0.06)", tickfont=dict(size=10, color="#64748B")),
            )
            st.plotly_chart(fig, width="stretch", config={"displayModeBar": False})

    with st.container(border=False, key="panel_settings_fhir_queue"):
        st.markdown("""
        <div class="vo-set-section-head">
            <div>
                <div class="vo-set-section-title">Synchronization Queue &amp; Retry Telemetry</div>
                <div class="vo-set-section-desc">Real-time outbound and inbound event dispatch queue with manual failure recovery.</div>
            </div>
            <span class="vo-set-section-badge teal">Queue Monitor</span>
        </div>
        """, unsafe_allow_html=True)

        if queue_rows:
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
                rt_c1, rt_c2 = st.columns([3.0, 1.3], vertical_alignment="bottom")
                with rt_c1:
                    sel_retry = st.selectbox(
                        "Select Failed/Retrying Operation for Manual Retry",
                        [f"{q['queue_id']} ({q['local_record_id']} — {q['status']})" for q in failed_items],
                        key="fhir_manual_retry_select",
                    )
                with rt_c2:
                    if st.button("Retry Selected Operation", key="fhir_manual_retry_btn", type="primary", width="stretch"):
                        target_qid = sel_retry.split(" ", 1)[0]
                        r_res = manual_retry_fhir_event(target_qid, actor_user=user)
                        st.success(f"Retry executed: {r_res}")
                        st.rerun()
        else:
            st.info("No FHIR synchronization queue entries recorded yet.")

    with st.container(border=False, key="panel_settings_fhir_mappings"):
        st.markdown("""
        <div class="vo-set-section-head">
            <div>
                <div class="vo-set-section-title">Persisted FHIR Resource Mappings</div>
                <div class="vo-set-section-desc">Cross-referenced local hospital records mapped to external HAPI FHIR resource identifiers.</div>
            </div>
            <span class="vo-set-section-badge">{count} Mapped</span>
        </div>
        """.replace("{count}", str(len(mappings))), unsafe_allow_html=True)

        if mappings:
            st.dataframe(pd.DataFrame([{
                "Resource": m["resource_type"],
                "FHIR ID": m["fhir_id"],
                "Local ID": m["local_id"],
                "Department": m.get("department") or "—",
                "Origin": m["last_origin"],
                "Status": m["sync_status"],
                "Last Synced": m.get("last_synced_at") or "—",
            } for m in mappings]), width="stretch", hide_index=True)
        else:
            st.info("No FHIR resource mappings persisted yet.")
