"""
Aspect 3 regression tests: Code Quality, Modularity, SQLite Session Safety & Type Hygiene.
"""
import ast
import sqlite3
from pathlib import Path

import pytest
from sqlalchemy.orm import DeclarativeBase

import db.database as db_mod
from db.schema import Base
from models.optimizer import ResourceOptimizer
from services import auth_service, auth_session
from ui import styles, styles_sidebar


PROJECT_ROOT = Path(__file__).resolve().parent.parent


def test_sqlite_session_commits_closes_and_rolls_back(tmp_path, monkeypatch):
    db_file = tmp_path / "session_test.db"
    monkeypatch.setattr(db_mod, "DB_PATH", db_file)

    with db_mod.sqlite_session(commit=True) as conn:
        conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, val TEXT)")
        conn.execute("INSERT INTO items (val) VALUES (?)", ("committed",))

    # Closed connection should reject further operations
    with pytest.raises(sqlite3.ProgrammingError):
        conn.execute("SELECT 1")

    # Failed transaction rolls back automatically and still closes the connection
    with pytest.raises(RuntimeError, match="boom"):
        with db_mod.sqlite_session(commit=True) as bad_conn:
            bad_conn.execute("INSERT INTO items (val) VALUES (?)", ("rolled_back",))
            raise RuntimeError("boom")

    with pytest.raises(sqlite3.ProgrammingError):
        bad_conn.execute("SELECT 1")

    with db_mod.sqlite_session() as read_conn:
        rows = [r["val"] for r in read_conn.execute("SELECT val FROM items").fetchall()]
    assert rows == ["committed"]


def test_sqlalchemy_base_uses_declarative_base_2():
    assert issubclass(Base, DeclarativeBase)
    assert "department_resources" in Base.metadata.tables
    assert "active_sessions" in Base.metadata.tables


def test_auth_session_extracted_and_reexported():
    exported = [
        "record_login_attempt",
        "is_account_locked",
        "is_ip_locked",
        "clear_failed_login_attempts",
        "create_server_session",
        "validate_server_session",
        "revoke_server_session",
        "revoke_all_user_sessions",
        "_FAILED_LOGINS",
        "_FAILED_LOGIN_LOCK",
    ]
    for name in exported:
        assert getattr(auth_service, name) is getattr(auth_session, name)


def test_styles_sidebar_composed_without_unresolved_tokens():
    for theme in ("Light Mode", "Dark Mode"):
        css = styles.get_custom_css(theme)
        for token in (
            "VAR_SIDEBAR_AND_TOPNAV_CSS",
            "VAR_SIDEBAR_ICON_CSS",
            "VAR_BODY_BG",
            "VAR_PANEL_BG",
            "VAR_BORDER_COLOR",
            "VAR_CARD_SUB_BG",
        ):
            assert token not in css
        assert "nav_btn_dashboard" in css
    assert "stSidebar" in styles_sidebar.get_sidebar_and_topnav_css()


def _is_main_guard(node: ast.If) -> bool:
    return (
        isinstance(node.test, ast.Compare)
        and isinstance(node.test.left, ast.Name)
        and node.test.left.id == "__name__"
        and any(isinstance(c, ast.Constant) and c.value == "__main__" for c in node.test.comparators)
    )


def _find_non_cli_prints(py_path: Path) -> list[int]:
    tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
    main_spans: list[tuple[int, int]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.If) and _is_main_guard(node):
            main_spans.append((node.lineno, node.end_lineno or node.lineno))

    hits: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "print":
            if any(start <= node.lineno <= end for start, end in main_spans):
                continue
            hits.append(node.lineno)
    return hits


def test_core_runtime_modules_use_logging_instead_of_print():
    checked_modules = [
        "db/postgres.py",
        "models/simulator_nlp.py",
        "models/forecaster.py",
        "models/simulator.py",
        "services/surge_service.py",
        "services/admission_service.py",
        "services/auth_session.py",
        "services/auth_audit.py",
    ]
    for rel_path in checked_modules:
        prints = _find_non_cli_prints(PROJECT_ROOT / rel_path)
        assert prints == [], f"Unexpected print() calls in {rel_path} lines {prints}"


def test_optimize_time_indexed_priority_fallback_signature(monkeypatch):
    import models.optimizer as opt_mod

    monkeypatch.setattr(opt_mod, "ORTOOLS_AVAILABLE", False)
    opt = ResourceOptimizer()
    res = opt.optimize_time_indexed(
        demands_per_period=[{"General_Medical": 8, "ICU_Critical": 2}],
        capacities_per_period=[{"Internal Medicine": 10, "ICU": 2}],
        allow_float_pool=True,
        stay_retention_rate=0.25,
    )
    assert res["status"] == "Feasible"
    assert res["is_verified"] is True
    assert res["total_horizon_allocated"] == 10
