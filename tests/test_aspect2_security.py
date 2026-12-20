"""
Aspect 2 Security, RBAC & Auditability Hardening Tests (20/20):
1. Sensitive auth/session tables blocked in fetch_table_df() and run_custom_query().
2. Write RBAC ('resources.manage') and forced password-rotation gate enforcement.
3. Session IP/User-Agent context drift detection and automatic token revocation.
4. HMAC-SHA256 signed audit checkpoints detecting metadata forgery.
5. HTML escaping of user prompts in AI Insights and Historical Data Explorer UIs.
"""
import json
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import config
import db.database as db_mod
import db.postgres as pg_mod
import services.auth_audit as auth_audit
import services.auth_service as auth_svc
import services.resource_service as resource_svc


def _isolated_security_db(tmp_path: Path, monkeypatch) -> Path:
    temp_db = tmp_path / "aspect2_sec.db"
    monkeypatch.setattr(config, "DB_PATH", temp_db)
    monkeypatch.setattr(db_mod, "DB_PATH", temp_db)
    monkeypatch.setattr(db_mod, "POSTGRES_AVAILABLE", False)
    db_mod.init_db()
    return temp_db


@pytest.mark.parametrize(
    "bad_table",
    ["users", "active_sessions", "login_attempts", "sqlite_master"],
)
def test_restricted_auth_and_system_tables_blocked_in_fetch_and_sql(bad_table):
    with pytest.raises(ValueError):
        pg_mod.fetch_table_df(bad_table)
    with pytest.raises(ValueError):
        pg_mod.run_custom_query(f"SELECT * FROM {bad_table}")


def test_resource_mutations_require_write_rbac_and_rotated_password(tmp_path, monkeypatch):
    _isolated_security_db(tmp_path, monkeypatch)

    officer = {"username": "admit_officer", "role": auth_svc.ROLE_ADMISSION_OFFICER}
    with pytest.raises(PermissionError):
        resource_svc.upsert_department_resource(
            resource_id="SEC-1",
            resource_type="General Bed",
            department="Security Test Ward",
            total_capacity=10,
            actor_user=officer,
        )

    unrotated_admin = {
        "username": "admin",
        "role": auth_svc.ROLE_ADMIN,
        "must_change_password": True,
    }
    with pytest.raises(PermissionError, match="Password rotation"):
        resource_svc.upsert_staffing_roster_entry(
            schedule_date="2099-01-01",
            shift="Morning",
            department="Medicine",
            staff_role="Nurse",
            available_count=5,
            required_count=5,
            actor_user=unrotated_admin,
        )

    active_admin = {
        "username": "admin",
        "role": auth_svc.ROLE_ADMIN,
        "must_change_password": False,
    }
    res = resource_svc.upsert_department_resource(
        resource_id="SEC-1",
        resource_type="General Bed",
        department="Security Test Ward",
        total_capacity=10,
        actor_user=active_admin,
    )
    assert res["resource_id"] == "SEC-1"


def test_session_context_mismatch_revokes_session(tmp_path, monkeypatch):
    _isolated_security_db(tmp_path, monkeypatch)

    token = auth_svc.create_server_session(
        username="admin",
        ip_address="10.10.0.15",
        user_agent="VitalOptima-Browser/1.0",
    )
    valid = auth_svc.validate_server_session(
        token,
        client_ip="10.10.0.15",
        user_agent="VitalOptima-Browser/1.0",
    )
    assert valid is not None and valid["username"] == "admin"

    # Spoofed/drifted client IP must revoke the token immediately
    drifted = auth_svc.validate_server_session(token, client_ip="203.0.113.99")
    assert drifted is None
    assert auth_svc.validate_server_session(token) is None


def test_hmac_audit_checkpoint_detects_forgery(tmp_path, monkeypatch):
    _isolated_security_db(tmp_path, monkeypatch)
    monkeypatch.setenv("AUDIT_HMAC_SECRET", "unit-test-hmac-secret-key")

    auth_audit.log_audit_event("admin", "ADMIN", "sec.hmac.test", "OBJ-1", "test", "SUCCESS", "HMAC check")
    cp_path = tmp_path / "hmac_cp.json"
    auth_audit.export_audit_chain_checkpoint(cp_path)

    clean_res = auth_audit.verify_audit_checkpoint(cp_path)
    assert clean_res["valid"] is True

    data = json.loads(cp_path.read_text(encoding="utf-8"))
    assert data["signature_alg"] == "HMAC-SHA256"
    data["total_records"] = 0
    cp_path.write_text(json.dumps(data), encoding="utf-8")

    forged_res = auth_audit.verify_audit_checkpoint(cp_path)
    assert forged_res["valid"] is False
    assert "hmac" in forged_res["error"].lower()


@pytest.mark.slow
def test_xss_payloads_escaped_in_ai_insights_and_explorer(tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest

    _isolated_security_db(tmp_path, monkeypatch)
    xss_payload = "<script>alert('xss')</script>"

    conn = auth_svc.get_sqlite_conn()
    conn.execute("UPDATE users SET must_change_password = 0 WHERE LOWER(username) = 'admin'")
    conn.commit()
    conn.close()
    token = auth_svc.create_server_session("admin")
    auth_user = auth_svc.validate_server_session(token)
    assert auth_user is not None

    at_ai = AppTest.from_file(str(PROJECT_ROOT / "app.py"), default_timeout=25)
    at_ai.session_state["authenticated_user"] = auth_user
    at_ai.session_state["current_page"] = "AI Insights & Agent"
    at_ai.session_state["show_ai_summary_panel"] = True
    at_ai.session_state["ai_qa_history"] = [
        {"id": "1", "question": xss_payload, "answer": "Safe response", "timestamp": "12:00"},
    ]
    at_ai.run()
    assert not at_ai.exception
    rendered_html = " ".join(getattr(e, "body", "") or getattr(e, "value", "") for e in at_ai.get("html"))
    assert "<script>alert('xss')</script>" not in rendered_html
    assert "&lt;script&gt;" in rendered_html
    assert "<img src=x" not in rendered_html

    import pandas as pd

    at_exp = AppTest.from_file(str(PROJECT_ROOT / "app.py"), default_timeout=25)
    at_exp.session_state["authenticated_user"] = auth_user
    at_exp.session_state["current_page"] = "Historical Data & Records"
    at_exp.session_state["nlp_chat_history"] = [
        {
            "question": xss_payload,
            "result": {
                "success": True,
                "engine": "<img src=x onerror=alert(1)>",
                "answer_summary": "Safe",
                "df": pd.DataFrame(),
                "sql_query": "SELECT 1",
                "table_name": "hospital_census_daily",
            },
            "time": "12:00:00",
            "exec_ms": 1,
        }
    ]
    at_exp.run()
    assert not at_exp.exception
    exp_md = " ".join(getattr(e, "value", "") for e in at_exp.markdown)
    assert "<script>alert('xss')</script>" not in exp_md
    assert "&lt;script&gt;" in exp_md
    assert "<img src=x" not in exp_md
