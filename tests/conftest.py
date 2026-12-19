"""
Pytest test-isolation fixtures for VitalOptima.

Prevents cross-test pollution across shared SQLite/process state without
altering production thresholds, RBAC checks, or security invariants:
1. Restores sys.modules['__main__'].__file__ if Streamlit AppTest.from_function
   rewrites it to a temporary script (which otherwise breaks Windows
   multiprocessing.spawn tests).
2. Clears transient global-fallback / admin / admit_officer throttle rows and
   rate-limit buckets around each test so intentional negative-login tests in
   one module do not starve unrelated tests in later modules.
"""
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def _reset_transient_test_throttles() -> None:
    try:
        from services.auth_service import (
            clear_failed_login_attempts,
            clear_global_fallback_lockout,
            clear_rate_limit_events,
        )

        clear_global_fallback_lockout()
        clear_failed_login_attempts("admin", clear_global=True)
        clear_failed_login_attempts("admit_officer", clear_global=True)
        clear_rate_limit_events("admin")
        clear_rate_limit_events("admit_officer")
    except Exception:
        pass


@pytest.fixture(autouse=True)
def _isolate_shared_test_runtime():
    orig_main_mod = sys.modules.get("__main__")
    orig_main_file = getattr(orig_main_mod, "__file__", None) if orig_main_mod is not None else None

    _reset_transient_test_throttles()
    try:
        yield
    finally:
        if orig_main_mod is not None:
            sys.modules["__main__"] = orig_main_mod
            if orig_main_file is not None and getattr(orig_main_mod, "__file__", None) != orig_main_file:
                orig_main_mod.__file__ = orig_main_file
        _reset_transient_test_throttles()
