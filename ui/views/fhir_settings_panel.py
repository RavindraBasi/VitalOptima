"""
VitalOptima HL7 FHIR R4 Exchange & Sync Queue Settings Panel
Extracted modular UI panel for HAPI FHIR R4 server connectivity, sync triggering, and retry recovery.
"""
from __future__ import annotations

from datetime import datetime, timezone
import pandas as pd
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


def render_fhir_settings_tab(user: dict) -> None:
    """Render the HL7 FHIR R4 Exchange & Sync Queue tab inside Settings."""
    try:
        require_permission("settings.view", user)
    except PermissionError as exc:
        st.error(str(exc))
        return
    st.markdown(f"""
    <div style="margin-bottom: 0.75rem;">
        <h4 style="margin: 0; color: #0F172A; font-weight: 700; font-size: 1.15rem;">{t("fhir_header_title")}</h4>
        <p style="margin: 0; font-size: 0.8rem; color: #64748B;">
            Bidirectional Patient, Encounter, and Location synchronization with HAPI FHIR R4 (3 automatic retries + manual recovery).
        </p>
    </div>
    """, unsafe_allow_html=True)

    fc1, fc_test, fc2 = st.columns([2.2, 0.9, 1.3])
    now_ts = datetime.now(timezone.utc).timestamp()
    cached_fhir = st.session_state.get("_fhir_conn_cache")
    if (
        not isinstance(cached_fhir, dict)
        or (now_ts - float(cached_fhir.get("checked_at", 0.0))) > 30.0
    ):
        status_res = FhirClient(timeout_seconds=0.8).check_connectivity()
        st.session_state["_fhir_conn_cache"] = {"checked_at": now_ts, "status": status_res}
    conn_status = st.session_state["_fhir_conn_cache"]["status"]

    with fc_test:
        if st.button(t("fhir_test_conn_btn"), key="settings_fhir_test_conn", width="stretch"):
            status_res = FhirClient(timeout_seconds=1.5).check_connectivity()
            st.session_state["_fhir_conn_cache"] = {
                "checked_at": datetime.now(timezone.utc).timestamp(),
                "status": status_res,
            }
            conn_status = status_res

    with fc1:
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
        if st.button(t("fhir_sync_now_btn"), key="settings_fhir_sync_now", type="primary", width="stretch"):
            st.session_state.pop("_fhir_conn_cache", None)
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
