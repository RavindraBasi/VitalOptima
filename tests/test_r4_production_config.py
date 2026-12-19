"""
VitalOptima Requirement R4 — Priority 4 Tests:
Production-Safe Configuration, Demo Credentials Guardrails & Session Signing Secrets.
"""
import io
import os
import secrets
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import pytest
from streamlit.testing.v1 import AppTest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import config  # noqa: E402
import db.database as db_mod  # noqa: E402
import db.postgres as pg_mod  # noqa: E402
import services.auth_service as auth_mod  # noqa: E402


def _setup_isolated_db(tmp_path: Path, monkeypatch, filename: str = "r4_p4.db") -> Path:
    temp_db = tmp_path / filename
    monkeypatch.setattr(config, "DB_PATH", temp_db)
    monkeypatch.setattr(db_mod, "DB_PATH", temp_db)
    monkeypatch.setattr(db_mod, "POSTGRES_AVAILABLE", False)
    return temp_db


def test_01_production_without_session_signing_key_fails_securely(monkeypatch):
    """Production mode without SESSION_SIGNING_KEY must fail rather than use an ephemeral secret."""
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("SEED_DEMO_USERS", "false")
    monkeypatch.delenv("SESSION_SIGNING_KEY", raising=False)

    with pytest.raises(config.SecurityConfigurationError) as exc_cfg:
        config.validate_security_configuration()
    assert "SESSION_SIGNING_KEY" in str(exc_cfg.value)

    with pytest.raises(config.SecurityConfigurationError):
        auth_mod.get_session_signing_key()

    with pytest.raises(config.SecurityConfigurationError):
        auth_mod._compute_session_binding("tok-123", "admin", auth_mod.ROLE_ADMIN)


def test_02_weak_or_misconfigured_production_settings_rejected_without_leaking_secrets(monkeypatch):
    """Weak keys, template placeholders, and conflicting demo flags in production are rejected safely."""
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("SEED_DEMO_USERS", "false")

    weak_candidates = [
        "short-secret",
        "replace_with_64_char_random_hex_secret",
        "changeme_" + ("x" * 30),
        "a" * 64,
        "abcd" * 16,
        "0123456789abcdef" * 4,
    ]
    for weak_key in weak_candidates:
        monkeypatch.setenv("SESSION_SIGNING_KEY", weak_key)
        buf = io.StringIO()
        with redirect_stdout(buf), redirect_stderr(buf):
            with pytest.raises(config.SecurityConfigurationError) as exc:
                config.validate_security_configuration()
        err_text = str(exc.value)
        assert weak_key not in err_text
        assert weak_key not in buf.getvalue()

    # Enabling demo seeding in production must also be rejected
    monkeypatch.setenv("SESSION_SIGNING_KEY", secrets.token_hex(32))
    monkeypatch.setenv("SEED_DEMO_USERS", "true")
    with pytest.raises(config.SecurityConfigurationError) as exc_seed:
        config.validate_security_configuration()
    assert "SEED_DEMO_USERS" in str(exc_seed.value)

    # Unsupported APP_ENV value fails closed
    monkeypatch.setenv("APP_ENV", "prod_typo")
    monkeypatch.setenv("SEED_DEMO_USERS", "false")
    assert config.should_seed_demo_users() is False
    assert config.is_demo_mode_enabled() is False
    with pytest.raises(config.SecurityConfigurationError):
        config.validate_security_configuration()


def test_03_production_with_valid_signing_key_allows_auth_and_session_validation(
    tmp_path, monkeypatch
):
    """Production with a valid SESSION_SIGNING_KEY authenticates users and binds sessions reliably."""
    valid_key = secrets.token_hex(32)
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("SEED_DEMO_USERS", "true")
    _setup_isolated_db(tmp_path, monkeypatch, "r4_p4_valid_prod.db")
    db_mod.init_db()
    auth_mod.clear_failed_login_attempts("admin", clear_global=True)

    # Switch into strict production mode with a strong key
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("SEED_DEMO_USERS", "false")
    monkeypatch.setenv("SESSION_SIGNING_KEY", valid_key)

    summary = config.validate_security_configuration()
    assert summary["production_mode"] is True
    assert summary["demo_mode_enabled"] is False
    assert summary["session_signing_key_configured"] is True
    assert valid_key not in str(summary)

    user = auth_mod.authenticate_user("admin", "Admin@Vital2026!")
    assert user is not None
    assert user["role"] == auth_mod.ROLE_ADMIN
    validated = auth_mod.validate_server_session(user["session_token"])
    assert validated is not None
    assert validated["_session_sig"] == user["_session_sig"]

    # Signing key change invalidates prior HMAC binding (proving configured key is actually used)
    monkeypatch.setenv("SESSION_SIGNING_KEY", secrets.token_hex(32))
    assert auth_mod._compute_session_binding(
        user["session_token"], user["username"], user["role"]
    ) != user["_session_sig"]
    auth_mod.revoke_server_session(user["session_token"])


def test_04_demo_users_not_seeded_in_production_and_existing_accounts_preserved(
    tmp_path, monkeypatch
):
    """Demo accounts must never be seeded in production, and dev seeding never overwrites existing passwords."""
    prod_db = _setup_isolated_db(tmp_path, monkeypatch, "r4_p4_prod_noseed.db")

    for prod_env in ("production", "prod", " PRODUCTION "):
        for seed_flag in ("false", "true"):
            monkeypatch.setenv("APP_ENV", prod_env)
            monkeypatch.setenv("SEED_DEMO_USERS", seed_flag)
            assert config.should_seed_demo_users() is False
            db_mod.init_db()

            conn = db_mod.get_sqlite_connection()
            count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            conn.close()
            assert count == 0
    assert prod_db.exists()

    # In explicit development mode, demo accounts are seeded and custom passwords are preserved across re-init
    _setup_isolated_db(tmp_path, monkeypatch, "r4_p4_dev_seed.db")
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.setenv("SEED_DEMO_USERS", "true")
    assert config.should_seed_demo_users() is True
    db_mod.init_db()

    conn = db_mod.get_sqlite_connection()
    rows = conn.execute("SELECT username, role FROM users ORDER BY username").fetchall()
    conn.close()
    assert {(r["username"], r["role"]) for r in rows} == {
        ("admin", "ADMIN"),
        ("admit_officer", "ADMISSION_OFFICER"),
    }

    # Rotate admin password, re-run init_db(), and ensure existing password hash is NOT overwritten
    admin_session = auth_mod.authenticate_user("admin", "Admin@Vital2026!")
    assert admin_session is not None
    rotated_pw = "RotatedProd#2026!"
    auth_mod.update_user_password("admin", rotated_pw, actor_user=admin_session)
    db_mod.init_db()

    assert auth_mod.authenticate_user("admin", "Admin@Vital2026!") is None
    rotated_login = auth_mod.authenticate_user("admin", rotated_pw)
    assert rotated_login is not None
    auth_mod.revoke_server_session(rotated_login["session_token"])


def test_05_app_startup_halts_safely_without_key_and_hides_demo_creds_in_production(monkeypatch):
    """app.py halts safely without SESSION_SIGNING_KEY in production and hides demo creds when valid."""
    app_path = str(PROJECT_ROOT / "app.py")
    secret_candidate = "weak-placeholder-value-do-not-leak-123"

    # 1. Missing/weak signing key halts app.py cleanly before login UI renders
    with patch.dict(
        os.environ,
        {
            "APP_ENV": "production",
            "SEED_DEMO_USERS": "false",
            "SESSION_SIGNING_KEY": secret_candidate,
        },
        clear=False,
    ):
        at_bad = AppTest.from_file(app_path, default_timeout=20)
        at_bad.run()
        assert not at_bad.exception
        errors = "\n".join(e.value for e in at_bad.error)
        assert "Application Startup Halted" in errors
        assert secret_candidate not in errors
        assert len(at_bad.text_input) == 0

    # 2. Valid signing key in production starts app.py cleanly and hides demo credentials
    strong_key = secrets.token_hex(32)
    with patch.dict(
        os.environ,
        {
            "APP_ENV": "production",
            "SEED_DEMO_USERS": "false",
            "SESSION_SIGNING_KEY": strong_key,
        },
        clear=False,
    ):
        at_ok = AppTest.from_file(app_path, default_timeout=20)
        at_ok.run()
        assert not at_ok.exception
        at_ok.button(key="btn_get_started").click().run()
        assert not at_ok.exception

        btn_keys = [b.key for b in at_ok.button]
        assert "quick_admin_btn" not in btn_keys
        assert "quick_admit_btn" not in btn_keys

        rendered_md = "\n".join(m.value for m in at_ok.markdown)
        assert "Admin@Vital2026!" not in rendered_md
        assert "Admit@Vital2026!" not in rendered_md
        assert strong_key not in rendered_md
        assert "Clinical Security Gateway" in rendered_md


def test_06_development_mode_preserves_demo_flow_and_ephemeral_fallback(monkeypatch):
    """Development mode allows local testing without SESSION_SIGNING_KEY and toggles demo UI via SEED_DEMO_USERS."""
    monkeypatch.setenv("APP_ENV", "development")
    monkeypatch.delenv("SESSION_SIGNING_KEY", raising=False)
    monkeypatch.setenv("SEED_DEMO_USERS", "true")

    summary = config.validate_security_configuration()
    assert summary["production_mode"] is False
    assert summary["demo_mode_enabled"] is True

    key_a = auth_mod.get_session_signing_key()
    key_b = auth_mod.get_session_signing_key()
    assert len(key_a) >= 32
    assert key_a == key_b

    monkeypatch.setenv("SEED_DEMO_USERS", "false")
    assert config.is_demo_mode_enabled() is False


def test_07_secrets_not_exposed_in_gitignore_pg_errors_or_ui_inputs(monkeypatch):
    """Verify .env* secrets stay gitignored, DB URI credentials are redacted, and API keys are not pre-filled in UI."""
    for ignored_name in (".env", ".env.production", ".streamlit/secrets.toml", "server.pem", "signing.key"):
        res = subprocess.run(
            ["git", "check-ignore", ignored_name],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        assert res.returncode == 0, f"Expected '{ignored_name}' to be ignored by Git"

    # .env.example template must remain tracked/allowed
    res_example = subprocess.run(
        ["git", "check-ignore", ".env.example"],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_example.returncode != 0

    # PostgreSQL test_connection error must redact embedded password credentials
    secret_pg_pw = "UltraSecretPgPass999"
    monkeypatch.setattr(pg_mod, "get_database_url", lambda: f"postgresql+psycopg2://dbadmin:{secret_pg_pw}@example.invalid:5432/neondb")
    monkeypatch.setattr(
        pg_mod,
        "get_engine",
        lambda: (_ for _ in ()).throw(
            RuntimeError(f"FATAL: connection to postgresql+psycopg2://dbadmin:{secret_pg_pw}@example.invalid:5432/neondb failed")
        ),
    )
    ok, info = pg_mod.test_connection()
    assert ok is False
    assert secret_pg_pw not in str(info.get("error", ""))

    # UI views must not pre-fill environment API secrets into rendered password inputs
    explorer_src = (PROJECT_ROOT / "ui" / "views" / "postgres_explorer.py").read_text(encoding="utf-8")
    simulator_src = (PROJECT_ROOT / "ui" / "views" / "simulator.py").read_text(encoding="utf-8")
    assert "value=active_llm_key" not in explorer_src
    assert "value=active_gemini_key" not in simulator_src
