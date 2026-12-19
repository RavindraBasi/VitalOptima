"""
Regression tests for Phase 2 security, RBAC, HTML escaping, and data integrity hardening.
"""
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import config
import db.database as db_mod
import db.postgres as pg_mod
import services.admission_service as adm_mod
import services.auth_service as auth_mod
from ui.components import escape_html


def test_validate_read_only_sql_allows_select_and_with():
    assert pg_mod.validate_read_only_sql("SELECT * FROM department_resources;") == "SELECT * FROM department_resources"
    cte = "WITH cte AS (SELECT id FROM department_resources) SELECT * FROM cte"
    assert pg_mod.validate_read_only_sql(cte) == cte
    # Quoted literal containing -- or keyword must still pass
    lit = "SELECT * FROM system_alerts WHERE title = 'test -- delete'"
    assert pg_mod.validate_read_only_sql(lit) == lit


@pytest.mark.parametrize(
    "bad_sql",
    [
        "",
        "   ",
        "DELETE FROM users",
        "INSERT INTO users (username) VALUES ('evil')",
        "UPDATE users SET role = 'ADMIN'",
        "PRAGMA table_info(users)",
        "ATTACH DATABASE '/tmp/x.db' AS x",
        "SELECT * FROM department_resources; DROP TABLE users",
        "SELECT * FROM department_resources -- comment",
        "SELECT /* block */ * FROM department_resources",
    ],
)
def test_run_custom_query_blocks_non_readonly_and_injections(bad_sql):
    with pytest.raises(ValueError):
        pg_mod.run_custom_query(bad_sql)


def test_fetch_table_df_enforces_allowlist():
    with pytest.raises(ValueError):
        pg_mod.fetch_table_df("users; DROP TABLE users")
    with pytest.raises(ValueError):
        pg_mod.fetch_table_df("sqlite_master")
    df = pg_mod.fetch_table_df("department_resources", limit=5)
    assert not df.empty


def test_escape_html_sanitizes_xss_payloads():
    raw = '<script>alert("xss")</script>'
    escaped = escape_html(raw)
    assert "<script>" not in escaped
    assert "&lt;script&gt;" in escaped
    assert "&quot;xss&quot;" in escaped


def test_password_complexity_enforced_in_user_management(tmp_path, monkeypatch):
    temp_db = tmp_path / "test_phase2_pw.db"
    monkeypatch.setattr(config, "DB_PATH", temp_db)
    monkeypatch.setattr(db_mod, "DB_PATH", temp_db)
    monkeypatch.setattr(db_mod, "POSTGRES_AVAILABLE", False)
    db_mod.init_db()

    admin_actor = {"username": "admin", "role": auth_mod.ROLE_ADMIN}
    # 6+ chars but weak (no upper/digit/symbol) must be rejected
    with pytest.raises(ValueError):
        auth_mod.create_new_user(
            username="weakuser",
            password="weakpassword",
            role=auth_mod.ROLE_ADMISSION_OFFICER,
            full_name="Weak User",
            actor_user=admin_actor,
        )

    # Strong password succeeds, then weak password update is rejected
    created = auth_mod.create_new_user(
        username="stronguser",
        password="StrongPass@2026",
        role=auth_mod.ROLE_ADMISSION_OFFICER,
        full_name="Strong User",
        actor_user=admin_actor,
    )
    assert created["username"] == "stronguser"

    with pytest.raises(ValueError):
        auth_mod.update_user_password("stronguser", "simple12", actor_user=admin_actor)


def test_audit_chain_detects_genesis_head_tampering(tmp_path, monkeypatch):
    temp_db = tmp_path / "test_phase2_audit.db"
    monkeypatch.setattr(config, "DB_PATH", temp_db)
    monkeypatch.setattr(db_mod, "DB_PATH", temp_db)
    monkeypatch.setattr(db_mod, "POSTGRES_AVAILABLE", False)
    db_mod.init_db()

    auth_mod.log_audit_event("admin", "ADMIN", "phase2.test.1", status="SUCCESS", details="First")
    auth_mod.log_audit_event("admin", "ADMIN", "phase2.test.2", status="SUCCESS", details="Second")
    assert auth_mod.verify_audit_log_chain()["valid"] is True

    # Delete the first chained record (GENESIS head)
    conn = auth_mod.get_sqlite_conn()
    conn.execute("DELETE FROM audit_logs WHERE action = 'phase2.test.1'")
    conn.commit()
    conn.close()

    res = auth_mod.verify_audit_log_chain()
    assert res["valid"] is False
    assert "Broken chain link" in res["details"]


def test_inventory_permission_and_resource_outbox(tmp_path, monkeypatch):
    assert auth_mod.has_permission(auth_mod.ROLE_ADMIN, "inventory.view") is True
    assert auth_mod.has_permission(auth_mod.ROLE_ADMISSION_OFFICER, "inventory.view") is False

    temp_db = tmp_path / "test_phase2_outbox.db"
    monkeypatch.setattr(config, "DB_PATH", temp_db)
    monkeypatch.setattr(db_mod, "DB_PATH", temp_db)
    monkeypatch.setattr(adm_mod, "DB_PATH", temp_db)
    monkeypatch.setattr(db_mod, "POSTGRES_AVAILABLE", False)
    db_mod.init_db()

    admin_actor = {"username": "admin", "role": auth_mod.ROLE_ADMIN}
    res = adm_mod.create_patient_admission(
        patient_id="PAT-P2-001",
        patient_name="Phase2 Patient",
        department="Medicine",
        admission_type="Emergency",
        bed_number="MED-B99",
        actor_user=admin_actor,
    )
    adm_id = res["admission_id"]
    pending = db_mod.get_pending_outbox_events()
    entity_types = {e["entity_type"] for e in pending if e["entity_id"].startswith(adm_id)}
    assert entity_types == {"admissions", "resources"}
