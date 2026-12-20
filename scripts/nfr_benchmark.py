"""
VitalOptima NFR Performance Benchmark (Pure Backend + Data-Layer).

Verifies two Non-Functional Requirements:
1. 200-Bed Optimization: ResourceOptimizer solves a 200-bed multi-department
   allocation problem in strictly < 10.0 seconds with OPTIMAL or FEASIBLE status.
2. Dashboard Data Refresh (Backend Data Layer): Fresh (cache-cleared) backend
   dashboard data loading completes in strictly < 3.0 seconds without modifying
   production patient records.

Usage:
    python scripts/nfr_benchmark.py
"""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, Tuple

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

# Ensure benchmark runs safely without requiring live cloud/external AI APIs
os.environ.setdefault("APP_ENV", "testing")

OPTIMIZATION_THRESHOLD_SECONDS = 10.0
DASHBOARD_REFRESH_THRESHOLD_SECONDS = 3.0
VALID_SOLVER_STATUSES = {"OPTIMAL", "FEASIBLE"}


def _clear_streamlit_caches() -> None:
    """Clear Streamlit caches so dashboard refresh measures fresh DB/service execution."""
    try:
        import streamlit as st

        st.cache_data.clear()
        st.cache_resource.clear()
    except Exception:
        pass

    try:
        from services.admission_service import invalidate_caches

        invalidate_caches()
    except Exception:
        pass


def run_200_bed_optimization_benchmark() -> Tuple[bool, str, float, str]:
    """
    Benchmark ResourceOptimizer on a 200-bed multi-department allocation scenario.

    Returns:
        (passed, solver_status_upper, elapsed_seconds, diagnostic_message)
    """
    from models.optimizer import ResourceOptimizer

    # 200 total licensed beds distributed across all 5 clinical departments
    available_capacities: Dict[str, int] = {
        "ICU": 30,
        "Surgery": 40,
        "Internal Medicine": 65,
        "Pediatrics": 25,
        "Emergency": 40,
    }
    assert sum(available_capacities.values()) == 200

    # Realistic multi-acuity patient demand across departments
    pending_demands: Dict[str, int] = {
        "ICU_Critical": 24,
        "Surgery_PostOp": 34,
        "General_Medical": 58,
        "Pediatric": 20,
        "Emergency_Trauma": 32,
    }

    optimizer = ResourceOptimizer()

    t0 = time.perf_counter()
    result = optimizer.optimize_bed_allocation(
        pending_demands=pending_demands,
        available_capacities=available_capacities,
        allow_float_pool=True,
    )
    elapsed = time.perf_counter() - t0

    if not isinstance(result, dict):
        return False, "INVALID_RESULT", elapsed, "Optimizer did not return a dictionary result."

    status_raw = str(result.get("status", "UNKNOWN")).strip()
    status_upper = status_raw.upper()
    is_verified = bool(result.get("is_verified", False))
    total_allocated = int(result.get("total_allocated", 0) or 0)

    if status_upper not in VALID_SOLVER_STATUSES:
        return (
            False,
            status_upper,
            elapsed,
            f"Solver returned non-passing status '{status_raw}' (expected OPTIMAL or FEASIBLE).",
        )
    if not is_verified:
        violations = result.get("verification_violations", [])
        return (
            False,
            status_upper,
            elapsed,
            f"Independent allocation verification failed: {violations}",
        )
    if total_allocated <= 0:
        return False, status_upper, elapsed, "Optimizer allocated 0 patients for non-zero demand."

    passed = elapsed < OPTIMIZATION_THRESHOLD_SECONDS
    diag = (
        f"Allocated {total_allocated}/{sum(pending_demands.values())} patients across "
        f"{sum(available_capacities.values())} beds."
        if passed
        else f"Execution time {elapsed:.3f}s exceeded {OPTIMIZATION_THRESHOLD_SECONDS:.1f}s limit."
    )
    return passed, status_upper, elapsed, diag


def run_dashboard_refresh_benchmark() -> Tuple[bool, float, str]:
    """
    Benchmark the backend dashboard data-refresh pipeline with cleared caches.

    Returns:
        (passed, elapsed_seconds, diagnostic_message)
    """
    from db.database import init_db
    from services.admission_service import (
        get_all_departments,
        get_live_bed_metrics,
        get_six_hour_discharge_predictions,
    )
    from services.alert_manager import AlertManager
    from services.auth_service import get_user_by_username
    from services.bed_board_service import get_bed_board_data
    from services.resource_service import (
        get_dashboard_optimization_snapshot,
        get_live_staffing_metrics,
        get_recent_forecasts_snapshot,
    )

    init_db()
    actor_user = get_user_by_username("admin") or {
        "username": "admin",
        "role": "ADMIN",
        "full_name": "Benchmark Admin",
    }
    user_role = str(actor_user.get("role", "ADMIN"))
    alert_manager = AlertManager()

    # Clear Streamlit and service caches before timing so fresh DB/service work is measured
    _clear_streamlit_caches()

    t0 = time.perf_counter()
    bed_board: Any = get_bed_board_data(actor_user=actor_user)
    departments: Any = get_all_departments()
    discharge_preds: Any = get_six_hour_discharge_predictions()
    bed_metrics: Any = get_live_bed_metrics()
    staff_metrics: Any = get_live_staffing_metrics()
    opt_snapshot: Any = get_dashboard_optimization_snapshot()
    forecast_snapshot: Any = get_recent_forecasts_snapshot()
    active_alerts: Any = alert_manager.get_active_alerts(user_role=user_role, limit=50)
    elapsed = time.perf_counter() - t0

    checks = [
        ("bed_board", isinstance(bed_board, list)),
        ("departments", isinstance(departments, list)),
        ("discharge_predictions", isinstance(discharge_preds, dict)),
        ("bed_metrics", isinstance(bed_metrics, dict)),
        ("staff_metrics", isinstance(staff_metrics, dict)),
        ("optimization_snapshot", isinstance(opt_snapshot, dict)),
        ("forecast_snapshot", isinstance(forecast_snapshot, dict)),
        ("active_alerts", isinstance(active_alerts, list)),
    ]
    failed_checks = [name for name, ok in checks if not ok]
    if failed_checks:
        return (
            False,
            elapsed,
            f"Invalid return type from dashboard loader(s): {', '.join(failed_checks)}",
        )

    passed = elapsed < DASHBOARD_REFRESH_THRESHOLD_SECONDS
    diag = (
        f"Loaded {len(departments)} departments, {len(active_alerts)} active alerts, "
        f"and live bed/staff/forecast/optimization snapshots."
        if passed
        else f"Execution time {elapsed:.3f}s exceeded {DASHBOARD_REFRESH_THRESHOLD_SECONDS:.1f}s limit."
    )
    return passed, elapsed, diag


def main() -> int:
    print("VITALOPTIMA NFR PERFORMANCE BENCHMARK")
    print()

    opt_passed = False
    opt_status = "ERROR"
    opt_elapsed = 0.0
    opt_diag = ""

    try:
        opt_passed, opt_status, opt_elapsed, opt_diag = run_200_bed_optimization_benchmark()
    except Exception as exc:
        opt_diag = f"Optimization benchmark raised {type(exc).__name__}: {exc}"

    print("[1/2] 200-Bed Optimization")
    print(f"Solver Status: {opt_status}")
    print(f"Execution Time: {opt_elapsed:.2f} seconds")
    print(f"Required: < {int(OPTIMIZATION_THRESHOLD_SECONDS)} seconds")
    print(f"Result: {'PASS' if opt_passed else 'FAIL'}")
    if opt_diag:
        print(f"Details: {opt_diag}")
    print()

    dash_passed = False
    dash_elapsed = 0.0
    dash_diag = ""

    try:
        dash_passed, dash_elapsed, dash_diag = run_dashboard_refresh_benchmark()
    except Exception as exc:
        dash_diag = f"Dashboard refresh benchmark raised {type(exc).__name__}: {exc}"

    print("[2/2] Dashboard Data Refresh (Backend Data Layer)")
    print(f"Execution Time: {dash_elapsed:.2f} seconds")
    print(f"Required: < {int(DASHBOARD_REFRESH_THRESHOLD_SECONDS)} seconds")
    print(f"Result: {'PASS' if dash_passed else 'FAIL'}")
    if dash_diag:
        print(f"Details: {dash_diag}")
    print()

    overall_passed = opt_passed and dash_passed
    print("----------------------------------")
    print(f"OVERALL PERFORMANCE STATUS: {'PASS' if overall_passed else 'FAIL'}")
    print("----------------------------------")

    return 0 if overall_passed else 1


if __name__ == "__main__":
    sys.exit(main())
